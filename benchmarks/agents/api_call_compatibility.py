"""Compare complete Kernel selection with paging through analyzed file arguments."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.agents.api_case_scope import connect
from benchmarks.files.file_cli import case_passed, exercise
from benchmarks.files.histogram import FILENAMES, workload
from benchmarks.files.histogram_file_paths import ARCHIVE, fixture
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call


PAGE = dict(view="public_api", module="processing", include_file_paths=True)
CONTEXT = dict(parameters=["path", "path"], returns="i32", allowed_file_effects=[
    dict(effect="read", argument=0), dict(effect="write", argument=1),
])
DECISION = dict(view="public_api", module="processing", for_call=CONTEXT)


def seed(binary, project, size, state):
    original, _, _ = fixture(project)
    graph = json.loads(project.read_bytes())
    edit = GraphEdits(graph["revision"], graph["next_id"])
    candidates, roles, yes, unknown = [], {}, [], []
    for index in range(size):
        params = [edit.node("parameter", name=f"path{n}", ty="path") for n in range(2)]
        correct = state == "covered" or index == size - 1 or (state == "ambiguous" and index == 0)
        order = (0, 1) if correct else (1, 0)
        if state == "unknown" and index == 0:
            result = edit.node("hole", ty="i32")
        else:
            result = edit.node("call", function=original, args=[edit.read(params[n]) for n in order])
        candidate = edit.function(f"action_{index:04}", params, result)
        candidates.append(candidate)
        roles[candidate] = params
        if correct:
            yes.append(candidate)
        if state == "unknown" and index == 0:
            unknown.append(candidate)
    edit.node("module", name="processing", functions=candidates, exports=candidates)
    edit.commit(binary, project)
    return roles, yes, unknown


def scan(request, roles):
    seen, compatible, unknown = [], [], []
    cursor, pages, reply_bytes = None, 0, 0
    while True:
        args = dict(PAGE, after=cursor) if cursor is not None else PAGE
        page, size = request(args)
        pages += 1
        reply_bytes += size
        for row in page["functions"]:
            id = row["id"]
            seen.append(id)
            assert row["returns"] == "i32" and [p["type"] for p in row["parameters"]] == ["path", "path"]
            paths = row["file_paths"]
            assert all(paths[e]["count"] <= 1 for e in ("read", "write"))
            effects = row["file_effects"]
            if "pending" in effects or "external_call" in effects:
                unknown.append(id)
                continue
            correct = all(all(site.get("parameter") == roles[id][position] for site in paths[effect]["origins"])
                          for position, effect in enumerate(("read", "write")))
            if correct:
                compatible.append(id)
        cursor = page["next_after"]
        if cursor is None:
            break
    assert seen == list(roles)
    return compatible, unknown, pages, reply_bytes


def sample(request, roles, yes, pending, state):
    started = perf_counter_ns()
    matches, unknown, pages, page_bytes = scan(request, roles)
    paged_ms = (perf_counter_ns() - started) / 1_000_000
    started = perf_counter_ns()
    decided, decision_bytes = request(DECISION)
    decision_ms = (perf_counter_ns() - started) / 1_000_000
    assert (matches, unknown) == (yes, pending)
    assert decided["status"] == state, decided
    assert decided["coverage"] == dict(compatible=len(yes), incompatible_signature=0,
        forbidden_file_effect=len(roles) - len(yes) - len(pending), unknown_file_effect=len(pending))
    if state == "unique":
        assert decided["entry"]["id"] == yes[0]
    else:
        assert [row["id"] for row in decided["compatible"]] == yes
        assert [row["id"] for row in decided.get("unknown", [])] == pending
    return dict(pages=pages, paged_bytes=page_bytes, decision_bytes=decision_bytes,
                paged_milliseconds=paged_ms, decision_milliseconds=decision_ms)


def native_verify(binary, project, root, selected, rejected):
    graph = json.loads(project.read_bytes())
    original = graph["entry"]
    # Retarget the independent acceptance checks to the same function the client chose.
    requirements = [dict(op="replace", id=int(id), node=dict(node, targets=[selected]))
                    for id, node in graph["nodes"].items()
                    if node["kind"] == "requirement" and node["targets"] == [original]]
    edit = dict(op="set_entry", entry=selected)
    reply, result = call(binary, project, "apply",
                         dict(revision=graph["revision"], edits=[*requirements, edit], verify=True))
    assert not reply["isError"] and len(result["verified_requirements"]) == 9, result
    # Use the same stored policy in a later edit to independently check the rejected entry.
    params = graph["nodes"][str(rejected)]["params"]
    policy = dict(kind="requirement", statement="Only write through the output role", retained=True,
                  targets=[rejected], allowed_file_effects=[
                      dict(effect="read", parameter=params[0]),
                      dict(effect="write", parameter=params[1]),
                  ])
    before = project.read_bytes()
    reply, failure = call(binary, project, "apply", dict(revision=result["revision"],
                                                        edits=[dict(op="insert", node=policy)]))
    assert reply["isError"] and failure["diagnostics"][0]["code"] == "file_path_not_allowed", failure
    assert project.read_bytes() == before
    reply, compiled = call(binary, project, "build", {"output":"histogram"})
    assert not reply["isError"], compiled
    results = []
    for case, outcome in workload("repair"):
        with TemporaryDirectory(dir=root, prefix="client-") as directory:
            row, _ = exercise(root / "histogram", Path(directory), case, outcome, FILENAMES)
            results.append(row)
    assert all(case_passed(row) for row in results), results
    return dict(verified_saved=len(result["verified_requirements"]), independent=len(results),
                first_wrong_role_rejected_without_edit=True)


def measure(binary, root):
    rows = []
    native = None
    for size in (20, 200, 2000):
        for state in ("unique", "ambiguous", "unknown"):
            project = root / f"{size}-{state}" / "project.spg.json"
            roles, yes, unknown = seed(binary, project, size, state)
            before = project.read_bytes()
            with connect(binary, project) as request:
                sample(request, roles, yes, unknown, state)
                records = [sample(request, roles, yes, unknown, state) for _ in range(5)]
            assert project.read_bytes() == before
            rows.append(dict(candidates=size, state=state,
                             **{key: median(row[key] for row in records) for key in records[0]}))
            if size == 200 and state == "unique":
                native = native_verify(binary, project, project.parent, yes[0], next(iter(roles)))
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                base_fixture_sha256=sha256(ARCHIVE.read_bytes()).hexdigest(), measurements=rows, native=native)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-api-call-compatibility-") as temporary:
        print(json.dumps(measure(args.binary.resolve(), Path(temporary).resolve()), indent=2))


if __name__ == "__main__":
    main()
