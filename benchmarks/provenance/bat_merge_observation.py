"""Find where two bat invocations first become indistinguishable using native observations."""
import argparse
from collections import Counter
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from time import monotonic

from tree_sitter import Language, Parser
import tree_sitter_rust

from bat_layout_history import prepare
from bat_observer_source import cargo
from bat_paging import build
from bat_source_precedence import SOURCE_MERGE, tab_case, tab_outputs, tabs_official

PARENT = "5652038f017d94766e282b6af31f0c4a446c1191"
ARGV_TYPE = "std::vec::Vec<std::ffi::OsString>"


@dataclass(frozen=True)
class Site:
    path: str
    function: str
    line: int
    end: int
    local: str
    declaration: int
    mutable: bool


def nodes(root):
    yield root
    for child in root.named_children:
        yield from nodes(child)


def compiler_locals(project):
    rows = cargo(project, "rustc", "--offline", "--locked", "--bin", "bat", "-j3",
                 "--target-dir", project / "target", "--message-format=json", "--", "--emit=mir")
    executable, = [Path(row["executable"]) for line in rows.splitlines()
                   if (row := json.loads(line)).get("executable") and row["target"]["name"] == "bat"]
    mir, = (executable.parent / "deps").glob("bat-*.mir")
    for signature, body in re.findall(r"(?ms)^fn ([^\n]+)\n(.*?)(?=^fn |\Z)", mir.read_text()):
        impl = re.search(r"<impl at ([^:]+):(\d+):\d+: [^>]+>::(\w+)\(", signature)
        if not impl:
            continue
        declarations = re.findall(r"\blet (mut )?(_\d+): " + re.escape(ARGV_TYPE) + r";", body)
        # Different source bindings in one method can share a name.
        debug = re.findall(r"\bdebug (\w+) => (_\d+);", body)
        typed = {local: bool(mutable) for mutable, local in declarations}
        bindings = [(name, typed[index]) for name, index in debug if index in typed]
        if bindings:
            yield impl[1], int(impl[2]), impl[3], bindings


def collect_sites(project):
    parser = Parser(Language(tree_sitter_rust.language()))
    for relative, impl_line, function, bindings in compiler_locals(project):
        path = (project / relative).resolve()
        if not path.is_relative_to(project.resolve()):
            raise ValueError("compiler source outside checkout")
        source = path.read_bytes()
        root = parser.parse(source).root_node
        if root.has_error:
            raise ValueError("unparsed Rust source")
        impl, = (node for node in nodes(root)
                 if node.type == "impl_item" and node.start_point.row + 1 == impl_line)
        method, = (node for node in impl.child_by_field_name("body").named_children
                   if node.type == "function_item" and node.child_by_field_name("name").text.decode() == function)
        body = method.child_by_field_name("body")
        matching = Counter()
        counts = Counter(bindings)
        for binding in nodes(body):
            if binding.type != "let_declaration" or binding.parent.type != "block":
                continue
            pattern = binding.child_by_field_name("pattern")
            if pattern is None or pattern.type != "identifier":
                continue
            name = pattern.text.decode()
            mutable = any(child.type == "mutable_specifier" for child in binding.named_children)
            if (name, mutable) not in counts:
                continue
            matching[name, mutable] += 1
            if counts[name, mutable] != 1 or matching[name, mutable] != 1:
                raise ValueError(("ambiguous MIR/source local mapping", relative, function, name))
            statement = binding
            while statement is not None:
                if statement.type in ("let_declaration", "expression_statement"):
                    yield Site(relative, function, statement.end_point.row + 1, statement.end_byte,
                               name, binding.start_byte, mutable)
                elif statement.type not in ("line_comment", "block_comment"):
                    break  # Never place a probe after the block's tail expression.
                statement = statement.next_named_sibling


def edits(source, changes):
    for end, statement in sorted(changes, reverse=True):
        source = source[:end] + statement.encode() + source[end:]
    return source


def capture_statement(index, local):
    return f"""
            if let Some(directory) = std::env::var_os("MIZUME_TRACE") {{
                use std::io::Write;
                use std::os::unix::ffi::OsStrExt;
                let mut bytes = Vec::new();
                for value in &{local} {{
                    bytes.extend_from_slice(value.as_os_str().as_bytes());
                    bytes.push(0);
                }}
                std::fs::OpenOptions::new().write(true).create_new(true)
                    .open(std::path::Path::new(&directory).join("{index}")).unwrap()
                    .write_all(&bytes).unwrap();
            }}
"""


def compare(project, binary, trace=None):
    results = []
    for source, config, cli in (("config", "--tabs=2\n", []), ("cli", "", ["--tabs=2"])):
        env = {}
        if trace is not None:
            directory = trace / source
            directory.mkdir(parents=True)
            env["MIZUME_TRACE"] = str(directory)
        result = tab_case(project, binary, config, None, "4", cli, **env)
        result.check_returncode()
        results.append(result.stdout)
    return results


def discover(project, work):
    start = monotonic()
    binary = build(project)
    baseline = compare(project, binary)
    if baseline[0] != baseline[1]:
        raise ValueError("old pair does not collide")
    sites = list(collect_sites(project))
    if not sites or len({(s.path, s.end) for s in sites}) != len(sites):
        raise ValueError("no sites or shared source offsets")
    sources = {path: (project / path).read_bytes() for path in {site.path for site in sites}}
    trace = work / "trace"
    try:
        for path, source in sources.items():
            changes = [(site.end, capture_statement(i, site.local))
                       for i, site in enumerate(sites) if site.path == path]
            (project / path).write_bytes(edits(source, changes))
        if compare(project, build(project), trace) != baseline:
            raise ValueError("trace changed stdout")
    finally:
        for path, source in sources.items():
            (project / path).write_bytes(source)

    def observed(case, index):
        record = trace / case / str(index)
        if not record.exists():
            return None
        words = record.read_bytes().split(b"\x00")
        if words[-1]:
            raise ValueError("truncated trace")
        return ["<exe>" if word == os.fsencode(binary) else os.fsdecode(word) for word in words[:-1]]

    rows = [dict(site=asdict(site), config=observed("config", i), cli=observed("cli", i))
            for i, site in enumerate(sites)]
    transitions = []
    for i, (before, after) in enumerate(zip(rows, rows[1:])):
        a, b = before["site"], after["site"]
        if (a["path"], a["declaration"]) != (b["path"], b["declaration"]):
            continue
        if (before["config"] is not None and before["cli"] is not None
                and before["config"] != before["cli"] and after["cli"] == after["config"]
                and after["cli"] is not None):
            transitions.append((i, i+1))
    duration = monotonic() - start
    return sources, sites, rows, transitions, baseline, duration


def bypass_edits(source, site):
    # Split a disjunction without repeating or reordering its predicate evaluations.
    root = Parser(Language(tree_sitter_rust.language())).parse(source).root_node
    binding, = (node for node in nodes(root)
                if node.type == "let_declaration" and node.start_byte == site.declaration)
    route = binding.parent.parent
    if route.type != "else_clause":
        return
    branch = route.parent
    condition = branch.child_by_field_name("condition")
    if condition.type != "binary_expression" or condition.child_by_field_name("operator").type != "||":
        return
    left, right = (condition.child_by_field_name(side).text for side in ("left", "right"))
    consequence = branch.child_by_field_name("consequence")
    tail = consequence.named_children[-1]
    if tail.type != "call_expression":
        return
    original = consequence.text
    offset = tail.start_byte - consequence.start_byte
    updated = original[:offset] + b"""
        let mut observed: Vec<std::ffi::OsString> = """ + tail.text + b""";
        if let Ok(value) = std::env::var("BAT_TABS") {
            observed.insert(1, format!("--tabs={}", value).into());
        }
        observed
    }"""
    start, end = condition.start_byte, consequence.end_byte
    yield "both", start, end, condition.text + b" " + updated
    yield "left", start, end, left + b" " + updated + b" else if " + right + b" " + original
    yield "right", start, end, left + b" " + original + b" else if " + right + b" " + updated


def experiment(project, work, repository):
    sources, sites, rows, transitions, baseline, discovery_seconds = discover(project, work)
    start = monotonic()
    # The requested option and its environment source are supplied by the requirement.
    # Only the append operation is considered; no source site or statement is supplied.
    insertion = '''
            if let Ok(value) = std::env::var("BAT_TABS") {
                LOCAL.push(format!("--tabs={}", value).into());
            }
'''
    initial = tab_outputs(project)
    variants = []
    branches = {}
    selected = {}
    if len(transitions) == 1:
        prior, _ = transitions[0]
        discovery = sites[prior]
        indices = [i for i, site in enumerate(sites) if (site.path, site.declaration) == (discovery.path, discovery.declaration) and site.mutable]
        for i in reversed(indices):
            site = sites[i]
            path = project / site.path
            try:
                candidate = edits(sources[site.path], [(site.end, insertion.replace("LOCAL", site.local))])
                path.write_bytes(candidate)
                result = tab_outputs(project)
            finally:
                path.write_bytes(sources[site.path])
            witnesses = result["config_env"] == initial["env_only"] and result["env_cli"] == initial["cli_only"]
            variants.append(dict(site=i, witnesses=witnesses, outputs=result))
            if witnesses and not selected:
                selected = dict(site=i, bypass="unchanged", outputs=result, patch=candidate)

        if selected:
            site = sites[selected["site"]]
            path = project / site.path
            branches["unchanged"] = selected["outputs"]
            choices = []
            for name, begin, end, update in bypass_edits(sources[site.path], site):
                if end >= site.end:
                    raise ValueError("branch rewrite would overwrite the normal-path edit")
                patched = selected["patch"][:begin] + update + selected["patch"][end:]
                try:
                    path.write_bytes(patched)
                    branch = tab_outputs(project)
                finally:
                    path.write_bytes(sources[site.path])
                branches[name] = branch
                if (branch["config_env"] == initial["env_only"]
                        and branch["env_cli"] == initial["cli_only"]
                        and branch["no_config"] == initial["env_only"]
                        and branch["no_config_bad_env"]["status"] != 0
                        and branch["cache_bad_env"] == initial["cache_bad_env"]):
                    choices.append(dict(site=selected["site"], bypass=name, outputs=branch, patch=patched))
            selected = choices[0] if len(choices) == 1 else {}
    variant_seconds = monotonic()-start

    # No merged source or new test may inform the selections above.
    upstream = prepare(repository, work, SOURCE_MERGE, False)
    merged = tab_outputs(upstream)
    if selected:
        path = project / sites[selected["site"]].path
        try:
            path.write_bytes(selected.pop("patch"))
            selected["official"] = tabs_official(project, upstream)
        finally:
            path.write_bytes(sources[str(path.relative_to(project))])
        selected["matches_upstream"] = selected.pop("outputs") == merged
    return dict(revision=PARENT, baseline=[value.decode() for value in baseline], sites=rows, transitions=transitions,
                original_outputs=initial, variants=variants, bypass=branches, selected=selected, upstream=merged,
                discovery_seconds=round(discovery_seconds, 3), variant_seconds=round(variant_seconds, 3))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mizume-bat-merge-") as temp:
        work = Path(temp)
        repository = args.repository.resolve()
        project = prepare(repository, work, PARENT, False)
        print(json.dumps(experiment(project, work, repository), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
