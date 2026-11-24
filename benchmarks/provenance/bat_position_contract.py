"""Compare what the two native argument parsers mean by a position before porting a decision."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import combinations, product
import json
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from bat_observer_source import argument_ids, cargo
from bat_paging import KEYS, build, official_tests, observe, probe_environment, scenarios
from bat_paging_controls import FLASH, HASHES
from bat_paging_history import additional_cases, output_record
from bat_paging_saved_checks import command
from native_source import extract, patch

PRO = next(name for name in HASHES if name.endswith("_gemini-3-pro"))
CLI = "src/bin/bat/clap_app.rs"
APP = "src/bin/bat/app.rs"
FLAGS = ("-p", "-pp", "-P", "--paging=always", "--paging=auto", "--paging=never")
POSITION = re.compile(r'self\.matches\.indices_of\("([\w-]+)"\)\.and_then\(\|indices\| indices\.max\(\)\)')


def trace_data(root, run, stage):
    raw = (root / f"{run}-{KEYS[stage]}.traj.json").read_bytes()
    if sha256(raw).hexdigest() != HASHES[run][stage]:
        raise ValueError("unrecognized trajectory")
    trace = json.loads(raw)
    messages = trace["messages"]
    turns = [m for m in messages if m.get("extra", {}).get("response")]
    replies = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    return turns, trace["info"]["submission"], replies


def literal_draft(turn, source):
    program, opt, body = shlex.split(command(turn))
    if (program, opt) != ("python3", "-c"):
        raise ValueError("unexpected recorded editor")
    literals = {t.id: ast.literal_eval(n.value) for n in ast.parse(body).body
                if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name)
                and t.id in {"target", "replacement"}}
    if source.count(literals["target"]) != 1:
        raise ValueError("ambiguous recorded replacement")
    return source.replace(literals["target"], literals["replacement"])


def getter(source, key):
    # Restrict the guard to value reads already used by the product.
    pattern = r'self\.matches\.(get_flag|get_count|get_one::<String>|is_present|occurrences_of|value_of)\("' + re.escape(key) + r'"\)'
    reads = {m.group(0): m[1] for m in re.finditer(pattern, source)}
    if len(reads) != 1:
        raise ValueError(("missing or ambiguous reader", key, reads))
    (call, method), = reads.items()
    if method in ("get_count", "occurrences_of"):
        return call + " > 0"
    if method in ("get_one::<String>", "value_of"):
        return call + ".is_some()"
    return call


def bindings(project, original, keys, env, work):
    # Insert the same probe at entry to the decision on both checked versions.
    anchor = "        let style_components = self.style_components()?;"
    if original.count(anchor) != 1:
        raise ValueError("unknown entry")
    readers = [getter(original, k) for k in keys]
    # The recorded integer is zero for absence and one plus the native index otherwise.
    expressions = [f'(self.matches.indices_of("{k}").and_then(|it| it.max()), {expr})'
                   for k, expr in zip(keys, readers, strict=True)]
    code = ("        let pos = [" + ", ".join(expressions) + "];\n"
            '        std::fs::write(std::env::var_os("COCTRA_POS").unwrap(),\n'
            '          pos.iter().map(|(i,v)| format!("{}:{}", i.map_or(0, |n| n+1), u8::from(*v)))\n'
            '             .collect::<Vec<_>>().join(",")).unwrap();\n')
    path = project / APP
    path.write_text(original.replace(anchor, code + anchor))
    try:
        binary = build(project)
        records = {}
        side = work / "position"
        for size in range(3):
            for word in product(FLAGS, repeat=size):
                side.unlink(missing_ok=True)
                observe(binary, dict(env, COCTRA_POS=str(side)), work, (word, 0, False))
                row = [list(map(int, pair.split(":"))) for pair in side.read_text().split(",")]
                if len(row) != len(keys):
                    raise ValueError("missing native measurement")
                records[word] = row
        return readers, records
    finally:
        path.write_text(original)


def signature(row, mask):
    # Indices can be renumbered between versions. The consumer uses presence and order.
    positions = [pos if value or i not in mask else 0 for i, (pos, value) in enumerate(row)]
    return ([bool(pos) for pos in positions],
            [(a > b) - (a < b) for a, b in combinations(positions, 2)])


def fit(old, new, keys):
    scores = []
    for size in range(len(keys)+1):
        for mask in combinations(range(len(keys)), size):
            failed = [list(w) for w in old if signature(old[w], ()) != signature(new[w], mask)]
            scores.append(dict(guard=[keys[i] for i in mask], differences=len(failed), first=next(iter(failed), None)))
    return scores


def render(source, guard, base):
    return POSITION.sub(lambda m: (f'(if {getter(base, m[1])} {{ {m[0]} }} else {{ None }})'
                                   if m[1] in guard else m[0]), source)


def enum_reader(project):
    # A deliberately bounded Rust API search: one shared &str argument, returning
    # Option of a public fieldless enum in the locked package owning ArgMatches.
    meta = json.loads(cargo(project, "metadata", "--offline", "--locked", "--format-version=1"))
    found = []
    for pkg in meta["packages"]:
        src = Path(pkg["manifest_path"]).parent / "src"
        for file in src.glob("**/arg_matches.rs"):
            body = file.read_text()
            if "pub struct ArgMatches" not in body:
                continue
            for method, typ in re.findall(r"pub fn (\w+)\(&self, \w+: &str\) -> Option<(\w+)>", body):
                if not typ[0].isupper():
                    continue
                for impl in file.parent.glob("*.rs"):
                    enum = re.search(r"pub enum " + typ + r" \{(.*?)^\}", impl.read_text(), re.M | re.S)
                    if enum:
                        labels = re.findall(r"^    (\w+),$", enum[1], re.M)
                        if labels:
                            found.append((method, typ, labels, pkg["name"] + "@" + pkg["version"]))
    reader, = found
    return reader


def learn_explicit(project, base, keys, env):
    method, typ, labels, package = enum_reader(project)
    marker = "        let style_components = self.style_components()?;"
    if base.count(marker) != 1:
        raise ValueError("ambiguous decision input")
    fields = [f'self.matches.{method}("{k}")' for k in keys]
    side = project / "origin"
    probe = ('        std::fs::write(std::env::var_os("COCTRA_ORIGIN").unwrap(), format!("'
             + ",".join(["{:?}"]*len(keys)) + '", ' + ", ".join(fields) + ')).unwrap();\n')
    path = project / APP
    path.write_text(base.replace(marker, probe + marker))
    try:
        binary = build(project)
        records = []
        for word in [(), *((flag,) for flag in FLAGS)]:
            side.unlink(missing_ok=True)
            observe(binary, dict(env, COCTRA_ORIGIN=str(side)), project, (word, 0, False))
            explicit = argument_ids(project, word) if word else []
            values = side.read_text().split(",")
            if len(values) != len(keys):
                raise ValueError("incomplete enum observation")
            records.append(dict(word=list(word), explicit=explicit, observed=values))
        selected, = [label for label in labels if all(
            (value == f"Some({label})") == (k in row["explicit"])
            for row in records for k, value in zip(keys, row["observed"], strict=True))]
        # This public re-export namespace is supplied to the generator and
        # checked by compiling the complete product with the generated calls.
        predicates = {k: f'{field} == Some(clap::parser::{typ}::{selected})'
                      for k, field in zip(keys, fields, strict=True)}
        return dict(method=method, type=typ, package=package, labels=labels, selected=selected,
                    calibration=records), predicates
    finally:
        path.write_text(base)


def costs(root):
    # The first clean complete product edits and partial option declaration changes.
    points = {PRO: ((20, 26), (19, 40)), FLASH: ((21, 47), (34, 48))}
    result = {}
    for run, checkpoints in points.items():
        stages = []
        for stage, (decl, complete) in enumerate(checkpoints):
            turns, delta, replies = trace_data(root, run, stage)
            published = delta[delta.index("diff --git "):].rstrip()
            if not any(published in replies.get(call["id"], "")
                       for turn in turns[complete:] for call in turn.get("tool_calls", [])):
                raise ValueError("no subsequent observation of the complete submitted diff")
            inputs = [m["extra"]["response"]["usage"]["prompt_tokens"] for m in turns]
            if CLI not in command(turns[decl-1]) or APP not in command(turns[complete-1]):
                raise ValueError("unexpected edit checkpoint")
            stages.append(dict(declaration_call=decl, declaration_input=sum(inputs[:decl]), complete_call=complete,
                               complete_input=sum(inputs[:complete]), total=sum(inputs)))
        result[run] = stages
    return result


def run(root, work):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root/"bat-tasks.json").read_text())["rows"]}
    projects = []
    for stage, key in enumerate(KEYS):
        task = tasks[key]
        project = work / key
        extract(root, task["base_commit"], project, "bat")
        turns, delta, _ = trace_data(root, FLASH, stage)
        # Only the producer edit; the consumer and its typed reads stay original.
        subprocess.run(["git", "apply", "--include=" + CLI, "-"], input=delta, text=True, cwd=project, check=True)
        baseline = (project/APP).read_text()
        projects.append((project, baseline, probe_environment(project)))
        if stage == 1:
            draft = literal_draft(turns[38], baseline)
            draft_input = sum(t["extra"]["response"]["usage"]["prompt_tokens"] for t in turns[:39])
            keys = sorted(m[1] for m in POSITION.finditer(draft))
            if len(keys) != len(set(keys)) or not keys:
                raise ValueError("ambiguous position reads")
    with ThreadPoolExecutor(max_workers=2) as pool:
        native = list(pool.map(lambda item: bindings(item[0], item[1], keys, item[2], item[0]), projects))
    (old_readers, old), (new_readers, new) = native
    fits = fit(old, new, keys)
    fit_guards = [r["guard"] for r in fits if not r["differences"]]
    if not fit_guards:
        raise ValueError("no predicate preserves observed positions")
    minimal, = [g for g in fit_guards if len(g) == min(map(len, fit_guards))]
    project, base, env = projects[1]
    task = tasks[KEYS[1]]
    inputs = scenarios() + additional_cases()
    variants = {"declarations": base, "draft": draft, "inferred": render(draft, minimal, base)}
    # Price a weaker stopping rule too: only fix the one regression in the author's test log.
    for key in keys:
        variants["only_" + key] = render(draft, [key], base)
    learned, predicates = learn_explicit(project, base, keys, env)
    variants["explicit_origin"] = POSITION.sub(
        lambda m: f'(if {predicates[m[1]]} {{ {m[0]} }} else {{ None }})', draft)
    # Score against the actual complete submission only after learning the predicates.
    subprocess.run(["git", "apply", "--include=" + APP, "-"], input=delta, text=True, cwd=project, check=True)
    variants["submitted"] = (project / APP).read_text()
    patch(project, task["test_patch"])
    states = {}
    seen = {}
    for label, text in variants.items():
        digest = sha256(text.encode()).hexdigest()
        if digest not in seen:
            (project / APP).write_text(text)
            output = output_record(build(project), env, project, inputs)
            seen[digest] = dict(source_sha256=digest, output=output, official=official_tests(project, task))
        states[label] = seen[digest]
    witnesses = {k:dict(old=old[w], new=new[w]) for k,w in (("empty", ()), ("explicit", ("--paging=always","-pp")))}
    return dict(keys=keys, readers=[old_readers, new_readers], probes=len(old), witnesses=witnesses, guards=fits,
                minimal=minimal, enum=learned, states=states, costs=costs(root),
                draft_input=draft_input)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(args.root.resolve(), Path(tmp)), indent=2, sort_keys=True))
