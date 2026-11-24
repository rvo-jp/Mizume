"""Find explicit context routes using rustc and distinguish the observable scope of a bat setting."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import itertools
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import tempfile

from bat_diagnostic_replay import KEY, cargo, check_config_file, example, repair
from maintenance_ci import MEASUREMENTS
from maintenance_traces import missing_tool_calls, projected_cost
from native_source import extract, patch

LATER = "sharkdp__bat-2260"
OWNERS = ("process", "assets", "mapping")


def replace(project, name, old, new):
    path = project / name
    text = path.read_text()
    if text.count(old) != 1:
        raise ValueError(f"seed edit is not unique in {name}")
    path.write_text(text.replace(old, new))


def seed(project, owner):
    leaf = "src/assets/ignored_suffixes.rs"
    replace(project, leaf, "func: F)", "func: F, extra: &[String])")
    replace(project, leaf, "for suffix in &IGNORED_SUFFIXES {",
            "for suffix in IGNORED_SUFFIXES.iter().copied().chain(extra.iter().map(String::as_str))"
            ".filter(|s| !s.is_empty()) {")
    setter = "pub fn add_scope_suffix(&mut self, value: &str) { self.scope_suffixes.push(value.to_owned()); }"
    if owner == "mapping":
        replace(project, "src/syntax_mapping.rs", "pub struct SyntaxMapping<'a> {",
                "pub struct SyntaxMapping<'a> {\n    pub(crate) scope_suffixes: Vec<String>,")
        anchor = "impl<'a> SyntaxMapping<'a> {"
        replace(project, "src/syntax_mapping.rs", anchor, anchor + "\n    " + setter)
    elif owner == "assets":
        replace(project, "src/assets.rs", "pub struct HighlightingAssets {",
                "pub struct HighlightingAssets {\n    scope_suffixes: Vec<String>,")
        replace(project, "src/assets.rs", "fallback_theme: None,", "fallback_theme: None,\n            scope_suffixes: vec![],")
        anchor = "impl HighlightingAssets {"
        replace(project, "src/assets.rs", anchor, anchor + "\n    " + setter)
    else:
        raise ValueError(owner)


def append_arg(data, begin, end, arg):
    if data[begin:begin + 1] != b"(" or data[end - 1:end] != b")":
        raise ValueError("unsupported arguments span")
    before = data[begin + 1:end - 1].rstrip()
    separator = b", " if before else b""
    if before.endswith(b","):
        separator = b" "
    return end - 1, separator + arg


def route_round(project, owner, errors, widened):
    # The pinned example has ordinary inherent methods and no nested function items.
    # Type diagnostics locate calls; the small source matcher reads their enclosing signatures.
    additions = defaultdict(dict)
    sites = []
    new_params = set()
    for error in errors:
        if error["code"]["code"] != "E0061":
            raise ValueError(error["message"])
        primary, = [s for s in error["spans"] if s["is_primary"]]
        argspan, = [s for s in error["spans"] if "is missing" in (s["label"] or "")
                    and "&[std::string::String]" in s["label"]]
        if primary["file_name"] != "src/assets.rs" or argspan["file_name"] != primary["file_name"]:
            raise ValueError("unsupported caller")
        path = project / primary["file_name"]
        data = path.read_bytes()
        loc = primary["byte_start"]
        callee = data[loc:primary["byte_end"]].decode()
        if callee not in widened:
            raise ValueError("missing parameter outside this change: " + callee)
        # A top-level closing brace would end this inherent impl.
        bounds = list(re.finditer(rb"^(?:impl HighlightingAssets \{|\})", data[:loc], re.M))
        if not bounds or bounds[-1][0] == b"}":
            raise ValueError("caller outside the supported impl")
        headers = list(re.finditer(rb"^    (pub(?:\(\w+\))? )?fn (\w+)(\([^()]*?\))\s*->", data[:loc], re.M))
        header = headers[-1]
        params = header[3]
        sources = []
        if owner == "assets" and b"&self" in params:
            sources.append(b"&self.scope_suffixes")
        if owner == "mapping":
            sources += [b"&" + name + b".scope_suffixes" for name in re.findall(rb"(\w+): &SyntaxMapping\b", params)]
        if b"scope_arg: &[String]" in params:
            sources.append(b"scope_arg")
        if len(sources) > 1:
            raise ValueError("ambiguous context")
        edits = additions[path]
        if not sources:
            if header[1]:
                raise ValueError("requires a public compatibility decision")
            pos, value = append_arg(data, *header.span(3), b"scope_arg: &[String]")
            edits[pos] = value
            new_params.add(header[2].decode())
            sources.append(b"scope_arg")
        arg, = sources
        pos, value = append_arg(data, argspan["byte_start"], argspan["byte_end"], arg)
        if pos in edits:
            raise ValueError("overlapping calls")
        edits[pos] = value
        sites.append(dict(caller=header[2].decode(), callee=callee, argument=arg.decode()))
    for path, edits in additions.items():
        data = path.read_bytes()
        for pos, value in sorted(edits.items(), reverse=True):
            data = data[:pos] + value + data[pos:]
        path.write_bytes(data)
    return sites, new_params


def wire(project, owner):
    rounds = []
    widened = {"try_with_stripped_suffix"}
    for _ in range(8):
        result = cargo(project, "check", "--lib", "--message-format=json")
        if result.returncode == 0:
            return rounds
        messages = (json.loads(line).get("message") for line in result.stdout.splitlines())
        errors = [m for m in messages if m and m["level"] == "error"]
        if not errors:
            raise RuntimeError(result.stderr[-1000:])
        sites, params = route_round(project, owner, errors, widened)
        rounds.append(sites)
        widened.update(params)
    raise ValueError("routing did not converge")


# One registration and four crossed lookups. Restarting the binary resets the global alternative.
CLIENT = r'''
use bat::{assets::HighlightingAssets, MappingTarget, SyntaxMapping};
fn main() {
    let mut a0 = HighlightingAssets::from_binary();
    let a1 = HighlightingAssets::from_binary();
    let mut m0 = SyntaxMapping::empty();
    let mut m1 = SyntaxMapping::empty();
    for map in [&mut m0, &mut m1] {
        map.insert("*.ctdemo", MappingTarget::MapTo("JSON")).unwrap();
    }
    for file in ["probe.json.ctscope", "probe.ctdemo.ctscope"] {
        assert!(matches!(a0.get_syntax_for_path(file, &m0), Err(bat::error::Error::UndetectedSyntax(_))));
    }
    REGISTER
    for assets in [&a0, &a1] {
        for map in [&m0, &m1] {
            for file in ["probe.json.ctscope", "probe.ctdemo.ctscope", "probe.ctdemo", "probe.json", "probe.json.bak", "probe.scope_unknown"] {
                match assets.get_syntax_for_path(file, map) {
                    Ok(s) => println!("{}", s.syntax.name),
                    Err(bat::error::Error::UndetectedSyntax(_)) => println!("undetected"),
                    Err(e) => panic!("{}", e),
                }
            }
        }
    }
}
'''


def observe(project, register):
    code = CLIENT.replace("REGISTER", register)
    labels = example(project, "crossed_scope", code)
    if len(labels) != 24:
        raise ValueError("incomplete lookup observations")
    output = {"extension": {}, "explicit_mapping": {}}
    for (a, m), start in zip(itertools.product(range(2), repeat=2), range(0, 24, 6)):
        ext, mapped, *controls = labels[start:start + 6]
        if controls != ["JSON", "JSON", "JSON", "undetected"] or not {ext, mapped} <= {"JSON", "undetected"}:
            raise ValueError("positive/negative controls failed")
        output["extension"][f"a{a}m{m}"] = ext == "JSON"
        output["explicit_mapping"][f"a{a}m{m}"] = mapped == "JSON"
    return output


def minimal_tests(rows):
    keys = sorted(next(iter(rows.values())))
    for size in range(len(keys) + 1):
        solutions = []
        for subset in itertools.combinations(keys, size):
            signatures = {tuple(row[k] for k in subset) for row in rows.values()}
            if len(signatures) == len(rows):
                solutions.append(subset)
        if solutions:
            return solutions
    return []


def cli_binding(project, owner):
    # Explicit fixture adapters for bat's existing command-line parser and configuration.
    anchor = 'Arg::with_name("map-syntax")'
    replace(project, "src/bin/bat/clap_app.rs", anchor,
            'Arg::with_name("ignored-suffix").long("ignored-suffix").multiple(true)'
            '.takes_value(true).number_of_values(1))\n        .arg(' + anchor)
    values = 'self.matches.values_of("ignored-suffix").into_iter().flatten()'
    if owner == "mapping":
        anchor = "let mut syntax_mapping = SyntaxMapping::builtin();"
        replace(project, "src/bin/bat/app.rs", anchor,
                anchor + "\n        for s in " + values + " { syntax_mapping.add_scope_suffix(s); }")
    else:
        anchor = "pub syntax_mapping: SyntaxMapping<'a>,"
        replace(project, "src/config.rs", anchor, anchor + "\n    pub scope_suffixes: Vec<String>,")
        replace(project, "src/bin/bat/app.rs", "            syntax_mapping,",
                "            scope_suffixes: " + values + ".map(str::to_owned).collect(),\n            syntax_mapping,")
        main = project / "src/bin/bat/main.rs"
        pattern = r"let assets = assets_from_cache_or_binary\((\w+)\.use_custom_assets\)\?;"
        text, count = re.subn(pattern,
                              r"let mut assets = assets_from_cache_or_binary(\1.use_custom_assets)?;"
                              r"\n    for s in &\1.scope_suffixes { assets.add_scope_suffix(s); }",
                              main.read_text())
        if count != 3:
            raise ValueError("unknown CLI asset initialization")
        main.write_text(text)


def trial(root, task, version, trace_hash, fetch):
    key = task["instance_id"]
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp).resolve() / "bat"
        extract(root, task["base_commit"], project, "bat")
        if fetch:
            subprocess.run(["cargo", "fetch", "--locked"], cwd=project, check=True)
        result = {}
        if version.startswith("generated_"):
            owner = version.removeprefix("generated_")
            seed(project, owner)
            result["routing_rounds"] = wire(project, owner)
            cli_binding(project, owner)
            receiver = "a0" if owner == "assets" else "m0"
            register = f'{receiver}.add_scope_suffix(".ctscope");'
        else:
            if version == "submission":
                blob = (root / (key + ".traj.json")).read_bytes()
                if hashlib.sha256(blob).hexdigest() != trace_hash:
                    raise ValueError("public trace hash differs")
                patch(project, json.loads(blob)["info"]["submission"])
            else:
                patch(project, task["patch"])
            if key == KEY and version == "submission":
                repair(project)
                register = 'bat::assets::set_custom_ignored_suffixes([".ctscope"]);'
            else:
                register = 'm0.insert_ignored_suffix(".ctscope");'
        result.update(observe(project, register))
        patch(project, task["test_patch"])
        # The three suffix scenarios for #1892 and mapping/suffix behavior for #2260.
        for name in task["FAIL_TO_PASS"]:
            test = cargo(project, "test", "--test", "integration_tests", name, "--", "--exact")
            if f"test {name} ... ok" not in test.stdout or test.returncode:
                raise RuntimeError(f"{key} {version} {name}: {test.stderr[-1000:]} {test.stdout[-1500:]}")
        if key == KEY:
            result.update(check_config_file(project))
        result["integration_tests_passed"] = task["FAIL_TO_PASS"]
        return result


def cost_screen(root, routes):
    index = json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())["cases"]
    symbols = {"HighlightingAssets", "SyntaxMapping"}
    for phase in routes:
        for site in phase:
            symbols.update((site["caller"], site["callee"]))
    routing_files = {"src/assets.rs", "src/syntax_mapping.rs", "src/assets/ignored_suffixes.rs",
                     "src/syntax_mapping/ignored_suffixes.rs"}
    cli_files = {"src/bin/bat/app.rs", "src/bin/bat/clap_app.rs", "src/bin/bat/main.rs", "src/config.rs"}
    variants = {"files": routing_files, "files_and_names": routing_files | symbols,
                "including_cli_files": routing_files | symbols | cli_files}
    cases = {}
    for key in (KEY, LATER):
        row = next(r for r in index if r["id"] == key)
        messages = json.loads((root / (key + ".traj.json")).read_bytes())["messages"]
        turns = [m for m in messages if m.get("usage")]
        prompts = [m["usage"]["input_tokens"] for m in turns]
        commands = [[a["command"] for a in t["extra"]["actions"]] for t in turns]
        common = set(missing_tool_calls(turns, messages))
        common.update(range(len(turns) - row["export_calls"], len(turns)))
        if projected_cost(prompts, common) != row["shared_control"]:
            raise ValueError("shared cost differs")
        n = row["inspection_calls"]
        cases[key] = {}
        for label, terms in variants.items():
            matches = re.compile(r"(?<![\w/])(?:" + "|".join(re.escape(t) for t in sorted(terms)) + r")(?![\w/])")
            removed = {i for i, group in enumerate(commands[:n]) if group and all(matches.search(c) for c in group)}
            cases[key][label] = dict(removed_calls=sorted(i+1 for i in removed),
                                     control=projected_cost(prompts, common | removed),
                                     free_tail=projected_cost(prompts[:n], common | removed))
    totals = {}
    for label in variants:
        control = sum(case[label]["control"] for case in cases.values())
        prefix = sum(case[label]["free_tail"] for case in cases.values())
        totals[label] = dict(control=control, free_tail=prefix, remaining_budget=(3*control)//10-prefix)
    bat = [r for r in index if r["id"].startswith("sharkdp__bat-")]
    cohort = dict(n=len(bat), control=median(r["shared_control"] for r in bat),
                  both_changes_free=median(0 if r["id"] in cases else r["shared_control"] for r in bat))
    return dict(cases=cases, totals=totals, cohort=cohort)


def run(root, fetch):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    hashes = {item["id"]: item["sha256"] for item in
              json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())["cases"]}
    jobs = [(KEY, "generated_" + owner) for owner in ("assets", "mapping")]
    jobs += [(case, version) for case in (KEY, LATER) for version in ("submission", "upstream")]
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = {f"{case}/{version}": pool.submit(trial, root, tasks[case], version, hashes[case], fetch)
                   for case, version in jobs}
        cases = {key: job.result() for key, job in pending.items()}
    rows = {owner: cases[KEY + "/" + version]["extension"]
            for owner, version in zip(OWNERS, ("submission", "generated_assets", "generated_mapping"))}
    return dict(states=cases, minimum_distinguishing_lookups=minimal_tests(rows),
                cost_screen=cost_screen(root, cases[KEY + "/generated_mapping"]["routing_rounds"]))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--fetch", action="store_true")
    options = cli.parse_args()
    print(json.dumps(run(options.root, options.fetch), indent=2, sort_keys=True))
