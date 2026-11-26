"""Replay an approved QOI client migration over an independently developed branch."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import platform
from shlex import quote
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import unquote, urlparse

from benchmarks.agents.lsp_query import query
from benchmarks.migration.api_migration import GraphEdits, ROOT, submit
from benchmarks.qoi import qoi_parameter_migration as qoi
from benchmarks.recovery.history_recovery_trials import git


def graph_state(graph):
    return json.loads(graph.read_bytes())


def commit(project, message, *paths):
    git(project, "add", "--", *(str(path.relative_to(project)) for path in paths))
    git(project, "commit", "--quiet", "-m", message)


def initialize(project, paths):
    git(project, "init", "--quiet", "-b", "main")
    commit(project, "Shared legacy implementation and clients", *paths)
    git(project, "branch", "incoming")


def add_graph_consumers(binary, graph, module, legacy, cases):
    state = graph_state(graph)
    edits = GraphEdits(state["revision"], state["next_id"])
    clients = []
    for name, values in cases.items():
        position, = edits.parameters(("position",))
        arguments = [edits.read(position), *(edits.integer(value) for value in values)]
        invocation = edits.node("call", function=legacy, args=arguments)
        function = edits.function(name, [position], invocation)
        clients.append(function)
        edits.node("c_export", symbol=name, function=function, arity=1)
    previous = state["nodes"][str(module)]
    edits.requests.append(dict(op="replace", id=module, node=dict(
        previous, functions=[*previous["functions"], *clients], exports=[*previous["exports"], *clients])))
    edits.commit(binary, graph)


def run_graph(binary, project, initial, new, expected):
    project.mkdir()
    graph = project / "qoi.spg.json"
    binding = qoi.make_graph(binary, graph, initial, expected)
    qoi.command([binary, "track-ids", graph], project)
    attributes = project / ".gitattributes"
    attributes.write_text("*.spg.json merge=mizume\n")
    initialize(project, [graph, attributes])
    git(project, "config", "merge.mizume.driver", f"{quote(str(binary))} merge-driver %O %A %B %P")

    base = graph_state(graph)
    migration = dict(op="pack_parameters", function=binding["legacy"], variant="header_field_with_spec",
                     name="spec", pack=dict(record=binding["record"], start=1), caller_modules=[],
                     retain_delegation="Forward legacy arguments to the agreed ImageSpec fields",
                     inherit_examples=True)
    applied = qoi.checked_call(binary, graph, "apply", dict(revision=base["revision"], verify=True, edits=[migration]))
    rule, = applied["refactorings"]
    qoi.install_typed_client(binary, graph, binding, rule["variant"])
    state = graph_state(graph)
    exception, = state["nodes"][str(binding["module"])]["functions"]
    scope_id = state["next_id"]
    restriction = dict(kind="requirement", statement="Use ImageSpec in the selected module except in the legacy bridge",
                       retained=True, targets=[binding["legacy"]],
                       forbid_calls=dict(modules=[binding["module"]], except_callers=[exception]))
    qoi.checked_call(binary, graph, "apply", dict(
        revision=state["revision"], edits=[dict(op="insert", node=restriction)]))
    commit(project, "Approve the typed boundary and the scoped migration", graph)

    git(project, "checkout", "--quiet", "incoming")
    add_graph_consumers(binary, graph, binding["module"], binding["legacy"], new)
    commit(project, "Add more clients on the old API", graph)
    git(project, "checkout", "--quiet", "main")

    started = monotonic()
    output = git(project, "merge", "--no-ff", "--no-edit", "incoming").decode()
    merge_seconds = monotonic() - started
    trace, = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
    replay = trace["call_scope_replay"]
    if replay != dict(requirements=[scope_id], updated_calls=len(new), forwarding_requirements=[rule["requirement"]]):
        raise ValueError("the merge must apply the committed policy to exactly the new calls", replay)
    merged = graph_state(graph)["nodes"]
    for name, (site, _, _) in binding["callers"].items():
        if merged[str(site)] != base["nodes"][str(site)]:
            raise ValueError("the merge edited an approved exception or an unrelated caller", name)
    clients = {node["name"]: node for node in merged.values() if node["kind"] == "function"}
    for name, values in new.items():
        client = clients[name]
        call = merged[str(client["result"])]
        position, record = call["args"]
        fields = merged[str(record)]["fields"]
        actual = [(field["field"], merged[str(field["value"])]["value"]) for field in fields]
        if (call["function"] != rule["variant"] or merged[str(position)]["binding"] != client["params"][0]
                or actual != list(zip(binding["fields"], values, strict=True))):
            raise ValueError("the merge wired a new caller to the wrong parameter", name)
    return dict(replayed=replay["updated_calls"], merge_seconds=round(merge_seconds, 6),
                retained_examples=trace["verified_requirements"])


def add_source_scope(arm, codec, inputs):
    rust = arm == "rust"
    declaration = "pub fn header_field(" if rust else "inline int header_field("
    deprecated = '#[deprecated(note = "migrate to ImageSpec")]\n' if rust else '[[deprecated("migrate to ImageSpec")]] '
    codec.write_text(qoi.model_source(arm, "codec", typed=True).replace(declaration, deprecated + declaration, 1))
    allow = '#![allow(deprecated)]\n' if rust else '#pragma clang diagnostic ignored "-Wdeprecated-declarations"\n'
    for outer in (inputs[0], inputs[2]):
        outer.write_text(allow + outer.read_text())
    selected = inputs[1]
    include, bridge = selected.read_text().split("// Retained bridge\n")
    header, _, later = bridge.partition("// Additional clients\n")
    if later:
        raise ValueError("the migration parent should only contain the existing client")
    if rust:
        include = "#![deny(deprecated)]\n" + include
        fallback = "#[allow(deprecated)]\n" + header
    else:
        fallback = "#pragma clang diagnostic push\n" + allow + header + "#pragma clang diagnostic pop\n"
    selected.write_text(include + "// Retained bridge\n" + fallback + "// Additional clients\n")
    qoi.add_source_typed_client(arm, inputs[0])


def source_references(arm, server, project, codec, inputs, count, untouched, profile):
    text = codec.read_text()
    offset = text.index("header_field(")
    line = text.count("\n", 0, offset)
    character = offset - text.rfind("\n", 0, offset) - 1
    references = query(project, codec, server, "references", line, character,
                       minimum=count + untouched + 3, open_files=inputs, reference_profile=profile)
    selected = inputs[1]
    source = selected.read_text().splitlines()
    after_bridge = source.index("// Additional clients")
    locations = set()
    for reference in references:
        path = Path(unquote(urlparse(reference["uri"]).path))
        start = reference["range"]["start"]
        if path == selected and start["line"] > after_bridge:
            locations.add((start["line"], start["character"]))
    if len(locations) != count:
        raise ValueError(f"{arm} found {len(locations)} of {count} calls after the retained exception")
    return locations


def run_source(arm, server, project, fixture, initial, new, expected):
    codec, inputs = qoi.make_source_project(arm, project, initial)
    _, all_inputs = qoi.make_source_project(arm, fixture, initial | new)
    selected = inputs[1]
    original = selected.read_text()
    complete = all_inputs[1].read_text()
    if not complete.startswith(original):
        raise ValueError("the incoming branch is not an independent addition")
    header, content = original.split("\n", 1)
    original = header + "\n// Retained bridge\n" + content + "// Additional clients\n"
    selected.write_text(original)
    tracked = [codec, *inputs]
    if arm == "rust":
        tracked.append(project / "Cargo.toml")
    initialize(project, tracked)
    add_source_scope(arm, codec, inputs)
    commit(project, "Approve the typed boundary and scope compiled against it", *tracked)
    git(project, "checkout", "--quiet", "incoming")
    selected.write_text(original + complete[len(header) + 1 + len(content):])
    commit(project, "Add more clients on the old API", selected)
    git(project, "checkout", "--quiet", "main")

    started = monotonic()
    git(project, "merge", "--no-ff", "--no-edit", "incoming")
    merge_seconds = monotonic() - started
    try:
        qoi.source_binary(arm, project, inputs, "unmigrated")
    except RuntimeError as error:
        if "deprecated" not in str(error) or "header_field" not in str(error):
            raise
    else:
        raise ValueError("the existing compiler gate must reject clients left on the old API")

    untouched = sum(qoi.kind_of(name) == "untouched" for name in initial)
    profile = {}
    positions = source_references(arm, server, project, codec, inputs, len(new), untouched, profile)
    started = monotonic()
    unchanged = {path: path.read_bytes() for path in inputs if path != selected}
    exception = selected.read_text().partition("// Additional clients\n")[0]
    qoi.apply_references(arm, selected, positions)
    edit_seconds = monotonic() - started
    if (not selected.read_text().startswith(exception)
            or any(path.read_bytes() != content for path, content in unchanged.items())):
        raise ValueError("the source replay changed the exception or an unrelated file")
    grade = qoi.compare_image(qoi.source_binary(arm, project, inputs, "merged"), initial | new, expected, typed=True)
    return dict(replayed=len(new), native=grade, merge_seconds=round(merge_seconds, 6),
                index_and_query_seconds=round(profile["start_and_index_seconds"], 6),
                warm_query_seconds=[round(value, 6) for value in profile["warm_query_seconds"]],
                source_rewrite_seconds=round(edit_seconds, 6),
                rejected_without_replay=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path, help="QOI repository containing the pinned commit")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--rust-analyzer", required=True)
    parser.add_argument("--clangd", required=True)
    parser.add_argument("--sizes", type=int, nargs="+", default=[2, 200])
    args = parser.parse_args()
    if min(args.sizes) < 1:
        parser.error("each cohort needs at least one caller from the incoming branch")

    binary = args.binary.resolve()
    evidence = dict(qoi_commit=qoi.QOI_COMMIT, system=platform.system(), machine=platform.machine(),
                    processor_sha256=sha256(binary.read_bytes()).hexdigest(),
                    rust_analyzer=qoi.command([args.rust_analyzer, "--version"], ROOT).decode().splitlines()[0],
                    clangd=qoi.command([args.clangd, "--version"], ROOT).decode().splitlines()[0],
                    cohorts=[])
    with TemporaryDirectory(prefix="mizume-qoi-branch-") as directory:
        root = Path(directory).resolve()
        for size in args.sizes:
            cohort = root / str(size)
            cohort.mkdir()
            cases = qoi.work_items(size + 1, 3)
            new = {name: values for name, values in cases.items()
                   if qoi.kind_of(name) == "selected" and name != "selected_0000"}
            initial = {name: values for name, values in cases.items() if name not in new}
            expected = qoi.reference_headers(args.repository.resolve(), cohort, cases)
            project = cohort / "mizume"
            graph = run_graph(binary, project, initial, new, expected)
            image = project / "merged.dylib"
            submit(binary, project / "qoi.spg.json", [dict(op="compile", artifact="dylib", output=str(image))])
            graph["native"] = qoi.compare_image(image, cases, expected, typed=True)
            result = dict(stale_calls=size, retained_exceptions=1, mizume=graph)
            for arm, server in (("rust", args.rust_analyzer), ("cpp", args.clangd)):
                result[arm] = run_source(arm, server, cohort / arm, cohort / f"{arm}-fixture", initial, new, expected)
            for arm in ("mizume", "rust", "cpp"):
                native = result[arm]["native"]
                if native["mismatched"] or native["typed_mismatches"] or native["checks_per_entry"] != len(cases) * 14:
                    raise ValueError("the merged artifact must agree with the independent upstream", arm, native)
            evidence["cohorts"].append(result)
    print(json.dumps(evidence, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
