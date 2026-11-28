"""Compare per-byte and bulk expansion for the reference program or a captured agent handoff."""

import argparse
import hashlib
import json
from pathlib import Path
import statistics
import tempfile

from benchmarks.files import file_cli
from benchmarks.files import rle_decode
from benchmarks.agents.compare import ARTIFACTS, MATCH_EXIT, edit_size, launch, provenance
from benchmarks.support import BuildError, ROOT, submit
from benchmarks.files.file_backend import timed_executables
from benchmarks.files.tsv_compare import build, repair_policy_probe


PROMPT = (
    "Optimize this working run-length decoder using the append_repeated_byte operation "
    "to replace byte-at-a-time expansion. Preserve the entry, all existing requirements, "
    "the public policy and its use, valid and invalid input behavior and failure atomicity. "
    "Verify the updated program."
)


def reference(binary, before, after):
    operations = map(json.loads, (ROOT / "examples/rle.jsonl").read_text().splitlines())
    submit(binary, before, [op for op in operations if op["op"] not in {"compile", "verify"}])
    after.write_bytes(before.read_bytes())
    graph = json.loads(before.read_bytes())
    # ID 49 was the repetition loop. Reuse its value and count reads.
    edits = [{"op": "replace", "id": 49, "node": {
        "kind": "append_repeated_byte", "buffer": 9, "value": 39, "count": 41}},
        *({"op": "remove", "id": i} for i in [40, 42, 43, 44, 45, 46, 47, 48])]
    submit(binary, after, [{"op": "begin", "revision": graph["revision"]}, *edits, {"op": "commit"}])


def measure(binary, folder, sources):
    results, executables = {}, {}
    old_requirements = None
    initial_entry = None
    workload = rle_decode.workload("repair")
    for arm, path in sources.items():
        grading = folder / arm
        grading.mkdir()
        graph, verification = submit(binary, path, [{"op": "inspect"}, {"op": "verify"}])
        exe = build("mizume", path, binary, grading)
        executables[arm] = exe
        grade = file_cli.grade(exe, grading, workload, rle_decode.FILENAMES, 0)
        policy = repair_policy_probe(rle_decode, "mizume", path, binary, exe, grading)
        requirements = {k: n for k, n in graph["nodes"].items() if n["kind"] == "requirement"}
        if arm == "baseline":
            old_requirements, initial_entry = requirements, graph["entry"]
        repeated = sum(n["kind"] == "append_repeated_byte" for n in graph["nodes"].values())
        failures = file_cli.requirement_failures(graph, verification, rle_decode.required_checks("repair"))
        passed = (grade["passed"] and not failures and file_cli.policy_passed(rle_decode, policy, MATCH_EXIT)
                  and graph["entry"] == initial_entry and (repeated > 0) == (arm == "candidate")
                  and all(requirements.get(k) == n for k, n in old_requirements.items()))
        results[arm] = dict(passed=passed, spg_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                            node_count=len(graph["nodes"]), repeat_operations=repeated,
                            native=grade, policy_probe=policy, stored_checks=verification["checks"],
                            requirement_failures=failures)
    result = {"programs": results, "edit_size": edit_size("mizume", *(p.read_bytes() for p in sources.values())),
              "meets_threshold": False}
    if all(arm["passed"] for arm in results.values()):
        times = timed_executables(folder, executables, rle_decode.FILENAMES, workload)
        for arm, samples in times.items():
            results[arm].update(run_ms=samples, median_run_ms=statistics.median(samples))
        result["meets_threshold"] = results["candidate"]["median_run_ms"] <= 0.8 * results["baseline"]["median_run_ms"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--initial-spg", type=Path)
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--updated-spg", type=Path, help="replay a saved edit")
    options.add_argument("--capture-edit", type=Path, help="have Codex edit a copy and preserve the result")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if bool(args.initial_spg) != bool(args.updated_spg or args.capture_edit):
        parser.error("an initial SPG needs one of --updated-spg or --capture-edit")
    if args.capture_edit and (not args.model or args.capture_edit.exists() or not args.capture_edit.parent.is_dir()):
        parser.error("capture requires a model and an unused path in an existing directory")
    args.seconds, args.token_budget = 180, 350_000
    report = {"environment": provenance(args)}
    with tempfile.TemporaryDirectory(prefix="mizume-rle-bulk-") as tmp:
        folder = Path(tmp)
        workspace = folder / "workspace"
        workspace.mkdir()
        after = workspace / ARTIFACTS["mizume"]
        before = folder / "initial.spg.json"
        if args.initial_spg:
            before.write_bytes(args.initial_spg.read_bytes())
            if args.updated_spg:
                after.write_bytes(args.updated_spg.read_bytes())
            else:
                after.write_bytes(before.read_bytes())
                row = launch(args, "mizume", workspace, PROMPT, file_cli=True)
                report.update(agent=row, model=args.model, seconds_limit=args.seconds, token_budget=args.token_budget)
                if (row["failure"] or not row["within_token_budget"] or not row["observed_only_mizume_tools"]
                        or not any("committed_revision" in step for step in row["mizume_trace"])):
                    report["meets_threshold"] = False
                    print(json.dumps(report, indent=2))
                    return 1
                with args.capture_edit.open("xb") as output:
                    output.write(after.read_bytes())
        else:
            reference(args.binary, before, after)
        sources = {"baseline": before, "candidate": after}
        try:
            report.update(measure(args.binary, folder, sources))
        except ValueError as error:
            report.update(meets_threshold=False, evaluation_error=str(error),
                          spg_sha256={arm: hashlib.sha256(p.read_bytes()).hexdigest() for arm, p in sources.items()})
            if isinstance(error, BuildError):
                report["diagnostics"] = error.codes
    print(json.dumps(report, indent=2))
    return 0 if report["meets_threshold"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
