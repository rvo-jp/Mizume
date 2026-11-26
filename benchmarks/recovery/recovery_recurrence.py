"""Reintroduce the same public regression into all 30 published recovery submissions."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, inspect_solution, run, submit
from benchmarks.agents.compare import BuildError
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.migration.public_migration import InjectionUnavailable, function, inject_in_copy, verify_fault
from benchmarks.recovery.recovery_examples import SOURCE_DIR, examples, fixture_path, observe
from benchmarks.recovery.recovery_trials import EXAMPLE_TRIALS, reassess, summarize

GRADES = EXAMPLE_TRIALS.with_name(EXAMPLE_TRIALS.stem + "-contract-regrade.jsonl")


def test_counts(arm, root, binary):
    if arm == "mizume":
        report, = submit(binary, root / ARTIFACTS[arm], [{"op":"verify"}])
        checks = report.get("function_checks", []) + report["checks"]
        return {"executed":len(checks), "failed":sum(not c["passed"] for c in checks)}
    if arm == "rust":
        code, stdout, _, _ = run(["cargo","test","--offline","--no-fail-fast","--","--test-threads=1"], root, 90)
        counts = re.findall(r"^test result: (?:ok|FAILED)\. (\d+) passed; (\d+) failed;", stdout, re.MULTILINE)
        failed = sum(int(n) for _, n in counts)
        if not counts or code != (101 if failed else 0):
            raise ValueError("incomplete native Rust test execution")
        return {"executed":sum(int(n) for n, _ in counts) + failed, "failed":failed}
    if not (root / fixture_path(arm)).is_file():
        return {"executed":0, "failed":0}
    cases = examples(200, 200)
    actual = observe(arm, root, binary, cases, None)
    return {"executed":len(actual), "failed":sum(x != c[-1] for x,c in zip(actual,cases,strict=True))}


def release_guard(project, binary):
    """In a disposable control, remove only the wrapper's delegation obligation."""
    path = project / ARTIFACTS["mizume"]
    graph, names = inspect_solution(binary, path)
    wrapper, variant = (function(names, "rates", n) for n in ("fee", "fee_with_delta"))
    nodes = graph["nodes"].copy()
    edits, ids = [], []
    for key, node in graph["nodes"].items():
        if wrapper not in node.get("targets", []) or node.get("delegation") != {"function":variant,"default":3}:
            continue
        id_ = int(key)
        ids.append(id_)
        if node.get("retained"):
            edits.append({"op":"set_requirement_retained","id":id_,"retained":False})
        if node["targets"] != [wrapper]:
            raise ValueError("cannot isolate a single-wrapper obligation in this control")
        # Preserve the same target, executable examples, retention flag and requirement ID.
        nodes[key] = dict(node)
        nodes[key].pop("delegation")
        edits.append({"op":"replace","id":id_,"node":nodes[key]})
    if not ids:
        raise ValueError("no matching submitted contract")
    submit(binary, path, [{"op":"begin","revision":graph["revision"]}, *edits, {"op":"commit"}])
    final = json.loads(path.read_bytes())
    if final != {**graph,"nodes":nodes,"revision":graph["revision"]+1}:
        raise ValueError("control removed more than the selected forwarding obligation")
    return ids


def exercise(arm, key, binary):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        project = root / "project"
        restore(SOURCE_DIR, key, project)
        baseline = root / "baseline"
        restore(SOURCE_DIR, key, baseline)
        before = test_counts(arm, baseline, binary)
        if before["failed"]:
            raise ValueError("submitted tests already fail before fault injection")
        result = {"original_tests":before}
        try:
            inject_in_copy(arm, project, binary)
        except InjectionUnavailable:
            if digest(sources(project, arm)) != key:
                raise ValueError("unavailable injection changed the submission")
            return {**result, "outcome":"injection_unavailable", "unchanged_sha256":key}
        except BuildError as error:
            if arm != "mizume" or error.codes != ["delegation_mismatch"] or digest(sources(project, arm)) != key:
                raise
            control = root / "control"
            restore(SOURCE_DIR, key, control)
            guards = release_guard(control, binary)
            inject_in_copy(arm, control, binary)
            result.update(outcome="prevented", diagnostics=error.codes, unchanged_sha256=key, contract_ids=guards,
                          counterfactual_fault=verify_fault(arm, control, binary, 200, 200),
                          counterfactual_tests=test_counts(arm, control, binary))
            return result
        fault = verify_fault(arm, project, binary, 200, 200)
        faulty_hash = digest(sources(project, arm))
        after = test_counts(arm, project, binary)
        if after["executed"] != before["executed"] or faulty_hash == key:
            raise ValueError("fault changed test coverage or left the source unchanged")
        return {**result, "outcome":"detected_by_tests" if after["failed"] else "undetected_by_tests",
                "faulty_sha256":faulty_hash, "external_fault":fault, "tests_after_fault":after}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    binary = parser.parse_args().binary.resolve()
    raw, replay = EXAMPLE_TRIALS.read_bytes(), GRADES.read_bytes()
    config, *rows = map(json.loads, raw.splitlines())
    binary_hash = hashlib.sha256(binary.read_bytes()).hexdigest()
    if config["config"]["environment"]["mizume_sha256"] != binary_hash:
        raise ValueError("use the executable from the original recovery comparison")
    summarize(EXAMPLE_TRIALS, GRADES)
    print(json.dumps({"report_sha256":hashlib.sha256(raw).hexdigest(), "regrade_sha256":hashlib.sha256(replay).hexdigest(),
                      "binary_sha256":binary_hash}), flush=True)
    for row, grade in zip(rows, map(json.loads, replay.splitlines()), strict=True):
        if not reassess(row, grade)["passed"]:
            raise ValueError("expected every contract-aware replay to pass")
        observation = exercise(row["arm"], row["output_sha256"], binary)
        print(json.dumps({**{k:row[k] for k in ("arm","repetition","supplied","output_sha256")}, **observation}), flush=True)


if __name__ == "__main__":
    main()
