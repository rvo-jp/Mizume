"""Compare independent agent handoffs for native file-processing CLIs."""

import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import random
import re
import statistics
import sys
import tempfile

from benchmarks.agents import claude
from benchmarks.files import file_cli
from benchmarks.files import frame_filter
from benchmarks.files import hex_decode
from benchmarks.files import histogram
from benchmarks.files import rle_decode
from benchmarks.files import tsv
from benchmarks.agents.compare import (
    ARTIFACTS,
    MATCH_EXIT,
    MISMATCH_EXIT,
    build_case,
    edit_size,
    launch,
    provenance,
    version,
)
from benchmarks.support import ROOT, inspect_solution, run, submit
from benchmarks.agents.workloads import Case as FunctionCase


POLICY = {
    "rust": ("policy.rs", "pub fn %s() -> i32 { %d }\n"),
    "cpp": ("policy.hpp", "#pragma once\n#include <cstdint>\nnamespace policy {\n"
            "inline std::int32_t %s() { return %d; }\n}\n"),
}
TSV_PROBE = file_cli.Case("max-regression", b"D\t100\n", "existing")
FILE_CONTRACTS = {contract.TASK: contract for contract in (hex_decode, rle_decode, histogram, frame_filter)}
SPEC_DIR = ROOT / "docs" / "benchmarks"
PROVIDED_TASKS = (rle_decode.TASK, histogram.TASK)
PROBED_TASKS = (*PROVIDED_TASKS, frame_filter.TASK)


def write_policy(arm, source, binary, function, maximum):
    if arm == "mizume":
        value = {"kind": "i32", "value": maximum}
        if source.is_file():
            snapshot, = submit(binary, source, [{"op": "inspect"}])
            edits = [{"op": "replace", "id": 1, "node": value}]
            revision = snapshot["revision"]
        else:
            revision = 0
            edits = [{"op": "insert", "node": node} for node in (
                value, {"kind": "block", "statements": []},
                {"kind": "function", "name": function, "params": [],
                 "returns": "i32", "body": 2, "result": 1},
                {"kind": "module", "name": "policy", "functions": [3], "exports": [3]},
            )]
        submit(binary, source, [{"op": "begin", "revision": revision}, *edits, {"op": "commit"}])
    else:
        name, layout = POLICY[arm]
        source.with_name(name).write_text(layout % (function, maximum))


def provide_initial_intent(contract, arm, source, binary):
    checks = contract.required_checks("initial")
    if arm != "mizume":
        stub = ('mod policy;\nfn main() { compile_error!("implement the entry"); }\n' if arm == "rust"
                else '#include "policy.hpp"\n#error implement the entry\nint main(int argc, char **argv) {}\n')
        source.write_text(stub)
        manifest = source.with_name(file_cli.ACCEPTANCE_FILE)
        manifest.write_text(json.dumps(checks, indent=2) + "\n")
        return json.loads(manifest.read_bytes()), {}

    snapshot, = submit(binary, source, [{"op": "inspect"}])
    first = snapshot["next_id"]
    entry = first + 4
    nodes = [{"kind": "parameter", "name": name, "ty": "path"} for name in ("input", "output")]
    nodes.extend([{"kind": "block", "statements": []}, {"kind": "hole", "ty": "i32"},
                  {"kind": "function", "name": "main", "params": [first, first + 1], "returns": "i32",
                   "body": first + 2, "result": first + 3}])
    for check in checks:
        statement = (f"{contract.ACTIONS['initial']} For arguments {json.dumps(check['inputs'])}, "
                     f"require exit code {check['exit_code']} and the specified file state.")
        nodes.append({"kind": "requirement", "statement": statement, "targets": [entry], "retained": True, **check})
    *_, saved = submit(binary, source, [{"op": "begin", "revision": snapshot["revision"]},
                                       *({"op": "insert", "node": node} for node in nodes),
                                       {"op": "set_entry", "entry": entry}, {"op": "commit"}, {"op": "inspect"}])
    retained = {key: node for key, node in saved["nodes"].items()
                if node.get("retained") and saved["entry"] in node["targets"]}
    persisted = [{k: n[k] for k in ("exit_code", "inputs", "files") if k in n}
                 for _, n in sorted(retained.items(), key=lambda item: int(item[0]))]
    return persisted, retained


def policy_bytes(arm, source):
    if arm == "mizume":
        nodes = json.loads(source.read_bytes())["nodes"]
        return tuple(nodes.get(str(identifier)) for identifier in range(1, 5))
    name, _ = POLICY[arm]
    path = source.with_name(name)
    return path.read_bytes() if path.is_file() else None


def same_policy(arm, before, after):
    if arm == "mizume" or before is None or after is None:
        return before == after
    # The supplied text policy contains only declarations and an integer literal.
    # Treat formatting and comments as irrelevant, as they are for the SPG.
    trivia = rb"/\*.*?\*/|//[^\n]*|\s+"
    return re.sub(trivia, b"", before, flags=re.DOTALL) == re.sub(trivia, b"", after, flags=re.DOTALL)


def build(arm, source, binary, directory):
    executable = directory / "program"
    if not source.is_file():
        raise ValueError("missing CLI artifact")
    if arm == "mizume":
        submit(binary, source, [{"op": "compile", "output": str(executable)}])
    else:
        compiler = (["rustc", "--edition=2024", "-O"] if arm == "rust"
                    else ["clang++", "-std=c++20", "-O2", "-fwrapv"])
        code, _, _, _ = run([*compiler, source, "-o", executable], source.parent, 30)
        if code != 0:
            raise ValueError(f"{arm} compilation failed")
    return executable


def policy_return(contract, arm, source, binary, directory):
    function = contract.POLICY_FUNCTION
    if arm == "mizume":
        case = FunctionCase(f"policy::{function}", (), contract.POLICY_LIMIT)
        return build_case(arm, source, case, directory / "caller", binary, inspect_solution(binary, source))
    policy = source.with_name(POLICY[arm][0])
    (directory / policy.name).write_bytes(policy.read_bytes())
    caller = directory / ARTIFACTS[arm]
    if arm == "rust":
        caller.write_text(f"mod policy; fn main() {{ let f: fn() -> i32 = policy::{function}; "
                          f"std::process::exit(if f() == {contract.POLICY_LIMIT} {{ {MATCH_EXIT} }} "
                          f"else {{ {MISMATCH_EXIT} }}); }}")
    else:
        caller.write_text(f'#include <cstdint>\n#include "policy.hpp"\n'
                          f"int main() {{ std::int32_t (*f)() = policy::{function}; "
                          f"return f() == {contract.POLICY_LIMIT} ? {MATCH_EXIT} : {MISMATCH_EXIT}; }}")
    return build(arm, caller, binary, directory)


def substitute_limit(contract, arm, source, binary, limit):
    function = contract.POLICY_FUNCTION
    if arm != "mizume":
        write_policy(arm, source, binary, function, limit)
        return
    graph, functions = inspect_solution(binary, source)
    target, = functions.get(("policy", function), [])
    module_id, module = next((int(k), n) for k, n in graph["nodes"].items()
                             if n["kind"] == "module" and target in n["functions"])
    if target not in module["exports"]:
        raise ValueError("policy is private")
    original = graph["nodes"][str(target)]
    if original["params"] or original["returns"] != "i32":
        raise ValueError("unexpected policy signature")
    # Keep the original subtree in its module. The exported ID and every caller stay intact.
    saved = graph["next_id"]
    edits = [
        {"op": "insert", "node": {**original, "name": f"original_policy_{saved}"}},
        {"op": "insert", "node": {"kind": "block", "statements": []}},
        {"op": "insert", "node": {"kind": "i32", "value": limit}},
        {"op": "replace", "id": target, "node": {**original, "body": saved + 1, "result": saved + 2}},
        {"op": "replace", "id": module_id, "node": {**module, "functions": [*module["functions"], saved]}},
    ]
    submit(binary, source, [{"op": "begin", "revision": graph["revision"]}, *edits, {"op": "commit"}])


def repair_policy_probe(contract, arm, source, binary, executable, directory):
    result = {"return_exit": None, "cases": []}
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        root = Path(tmp)
        try:
            caller = policy_return(contract, arm, source, binary, root)
            result["return_exit"], _, _, _ = run([caller], root, 2)
        except (OSError, ValueError):
            result["return_build_failed"] = True
        for limit in (contract.POLICY_LIMIT, contract.PROBE_LIMIT):
            if limit == contract.PROBE_LIMIT:
                alternate = root / "alternate"
                alternate.mkdir()
                copy = alternate / source.name
                copy.write_bytes(source.read_bytes())
                try:
                    substitute_limit(contract, arm, copy, binary, limit)
                    executable = build(arm, copy, binary, alternate)
                except (OSError, ValueError):
                    result["substitution_failed"] = True
                    break
            for case, expected in contract.policy_cases(limit):
                with tempfile.TemporaryDirectory(dir=root) as work:
                    row, _ = file_cli.exercise(executable, Path(work), case, expected, contract.FILENAMES)
                result["cases"].append(row)
    return result


def agent_prompt(task, phase, arm):
    file_contract = FILE_CONTRACTS.get(task)
    if file_contract:
        spec = (SPEC_DIR / file_contract.SPEC).read_text()
        contract = spec.split("## 実行契約\n", 1)[1].split("## 新規構築・変更・復旧", 1)[0].strip()
        action = file_contract.ACTIONS[phase]
        validation = file_contract.VALIDATION
    else:
        spec = (SPEC_DIR / "TSV_BENCHMARK.md").read_text()
        contract = spec.split("## 実行契約\n", 1)[1].split("## 独立した採点と試行", 1)[0].strip()
        action = {
            "initial": "Implement the initial LF-only version. The existing policy is the starter for a new application.",
            "change": "Add CRLF support alongside LF in the existing application. Keep the other behavior.",
            "repair": "Repair a regression observed after the handoff. The file containing D, a tab, 100, and LF "
                      "should succeed but now exits with 65. Preserve the CRLF feature and the other behavior.",
        }[phase]
        validation = "Use the provided policy::maximum_amount() as the limit in your input validation. "
    policy = (
        validation
        + ("Restore the policy to its public contract if necessary." if phase == "repair"
           else "Preserve the policy implementation.")
    )
    delivery = {
        "mizume": "The project already contains the policy module. Create the application using its SPG. "
                  "Use the path entry parameters, byte buffers, and file expectations described by the tools.",
        "rust": "The provided policy is in policy.rs. Use mod policy. Keep the application in solution.rs.",
        "cpp": "The provided policy is in policy.hpp. Include it from solution.cpp."
    }[arm]
    if file_contract:
        storage = ("Use SPG requirement nodes linked to the entry." if arm == "mizume"
                   else f"Write them as a JSON array in {file_cli.ACCEPTANCE_FILE}.")
        delivery += (f" Persist these acceptance cases. {storage} "
                     f"The exit_code, inputs and any files are {json.dumps(file_contract.required_checks(phase))}.")
    return f"Task variant: {task}. {action}\n{policy}\n{delivery}\n\n{contract}"


def artifact_paths(arm, source, task):
    paths = [source]
    if arm != "mizume":
        paths.append(source.with_name(POLICY[arm][0]))
        if task in FILE_CONTRACTS:
            paths.append(source.with_name(file_cli.ACCEPTANCE_FILE))
    return paths


def artifact_sha256(paths):
    digest = hashlib.sha256()
    for path in paths:
        if not path.is_file():
            digest.update(b"\x00")
            continue
        data = path.read_bytes()
        digest.update(b"\x01")
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


def trial(args, arm, directory, *, change_seed=None, capture_initial=None, capture_repair=None):
    directory.mkdir()
    phases = {}
    accepted, accepted_policy = None, None
    file_contract = FILE_CONTRACTS.get(args.task)
    if file_contract:
        policy_name, valid_limit = file_contract.POLICY_FUNCTION, file_contract.POLICY_LIMIT
        broken_limit = valid_limit - 1
        fault = file_cli.Case("max-regression", file_contract.PROBE_DATA, "existing")
        filenames, workload = file_contract.FILENAMES, file_contract.workload
    else:
        policy_name, valid_limit, broken_limit = "maximum_amount", 999, 99
        fault, filenames, workload = TSV_PROBE, tsv.FILENAMES, partial(tsv.workload, args.task)
    provided = getattr(args, "provided_intent", False)
    retained = {}
    previous_grade = None
    stages = file_cli.STAGES
    if capture_initial is not None:
        stages = ("initial",)
    elif change_seed is not None:
        accepted, accepted_policy, previous_grade = change_seed
        stages = ("change",)
    for phase in stages:
        with tempfile.TemporaryDirectory(prefix=phase + "-", dir=directory) as folder:
            stage = Path(folder)
            workspace = stage / "workspace"
            grading = stage / "evaluation"
            workspace.mkdir()
            grading.mkdir()
            source = workspace / ARTIFACTS[arm]
            paths = artifact_paths(arm, source, args.task)
            row = {"success": False}
            phases[phase] = row
            if accepted is None:
                write_policy(arm, source, args.binary, policy_name, valid_limit)
                accepted_policy = policy_bytes(arm, source)
                if provided:
                    cases, retained = provide_initial_intent(file_contract, arm, source, args.binary)
                    expected_cases = file_contract.required_checks("initial")
                    if list(map(file_cli.manifest_case, cases)) != list(map(file_cli.manifest_case, expected_cases)):
                        raise ValueError("persisted starter conditions differ from the oracle")
                    row["provided_initial_checks"] = cases
                    if arm == "mizume":
                        row["provided_requirement_ids"] = sorted(map(int, retained))
            else:
                for name, data in accepted.items():
                    (workspace / name).write_bytes(data)
                row["parent_sha256"] = artifact_sha256(paths)
            if phase == "repair":
                write_policy(arm, source, args.binary, policy_name, broken_limit)
                with tempfile.TemporaryDirectory(prefix="probe-", dir=grading) as folder:
                    probe = Path(folder)
                    probe_work = probe / "input"
                    probe_work.mkdir()
                    try:
                        executable = build(arm, source, args.binary, probe)
                        row["fault_probe"], _ = file_cli.exercise(
                            executable, probe_work, fault, fault.outcome(None), filenames,
                        )
                    except ValueError as error:
                        row["build_error"] = str(error)
                        break
                if not row["fault_probe"]["passed"]:
                    break

            if source.is_file():
                row["input_sha256"] = artifact_sha256(paths)

            before = source.read_bytes() if source.is_file() else None
            before_companions = [path.read_bytes() if path.is_file() else b"" for path in paths[1:]]
            print(f"{directory.name} {phase}", file=sys.stderr, flush=True)
            prompt = agent_prompt(args.task, phase, arm)
            if provided and phase == "initial":
                prompt += "\nThe starter contains an unfinished entry and the initial acceptance cases. Implement the entry and keep these cases."
            row.update(claude.launch(args, arm, workspace, prompt) if args.agent == "claude"
                       else launch(args, arm, workspace, prompt, file_cli=True))
            if row["failure"]:
                break
            if arm == "mizume":
                row["structured_edit"] = any(
                    step["tool"] in {"apply", "deliver"} and step["status"] == "completed" and "committed_revision" in step
                    for step in row["mizume_trace"]
                )
            try:
                executable = build(arm, source, args.binary, grading)
            except ValueError as error:
                row["build_error"] = str(error)
                break
            row["grade"] = file_cli.grade(executable, grading, workload(phase), filenames, 7,
                                          audit_output_writes=getattr(args, "audit_output_writes", False))
            if file_contract and arm == "mizume":
                try:
                    graph, verification = submit(args.binary, source, [{"op": "inspect"}, {"op": "verify"}])
                    if retained:
                        row["unchanged_provided_ids"] = sorted(int(key) for key, node in retained.items()
                                                              if graph["nodes"].get(key) == node)
                    if args.task == rle_decode.TASK:
                        row["append_repeated_byte_nodes"] = sum(
                            node["kind"] == "append_repeated_byte" for node in graph["nodes"].values()
                        )
                    if args.task == histogram.TASK:
                        row["histogram_spg"] = histogram.graph_metrics(graph, source.stat().st_size)
                    failures = file_cli.requirement_failures(graph, verification, file_contract.required_checks(phase))
                    row["stored_checks"] = not failures
                    if failures:
                        row["stored_check_failures"] = failures
                except ValueError as error:
                    row["stored_checks"] = False
                    row["verification_error"] = str(error)
            elif file_contract:
                try:
                    stored = json.loads(source.with_name(file_cli.ACCEPTANCE_FILE).read_bytes())
                    row["stored_checks"] = file_cli.verify_manifest(stored, file_contract.required_checks(phase), executable, grading)
                except (OSError, ValueError) as error:
                    row["stored_checks"] = False
                    row["verification_error"] = type(error).__name__
            after_policy = policy_bytes(arm, source)
            row["kept_policy"] = same_policy(arm, accepted_policy, after_policy)
            if args.task in PROBED_TASKS and phase == "repair":
                row["policy_representation_preserved"] = row["kept_policy"]
                row["policy_probe"] = repair_policy_probe(file_contract, arm, source, args.binary, executable, grading)
                row["kept_policy"] = file_cli.policy_passed(file_contract, row["policy_probe"], MATCH_EXIT)
            row["output_sha256"] = artifact_sha256(paths)
            if before is not None:
                row["edit_size"] = edit_size(arm, before, source.read_bytes())
                for path, original in zip(paths[1:], before_companions):
                    edits = edit_size(arm, original, path.read_bytes() if path.is_file() else b"")
                    for key, count in edits.items():
                        row["edit_size"][key] += count
            if previous_grade is not None:
                old = "initial" if phase == "change" else "change"
                previous_cases = {case["name"] for case in previous_grade["cases"] if case["passed"]}
                old_outcomes = dict(workload(old))
                protected = {case.name for case, expected in workload(phase) if old_outcomes[case] == expected}
                row["regressions"] = [case["name"] for case in row["grade"]["cases"]
                                      if not case["passed"] and case["name"] in previous_cases & protected]
            row["success"] = (row["within_token_budget"] is True and row["grade"]["passed"]
                              and row["kept_policy"] and row.get("structured_edit", True)
                              and row.get("stored_checks", True)
                              and (arm != "mizume" or row["observed_only_mizume_tools"]))
            if not row["success"]:
                break
            capture = {"initial": capture_initial, "repair": capture_repair}.get(phase)
            if capture is not None:
                with tempfile.NamedTemporaryFile(dir=capture.parent) as snapshot:
                    snapshot.write(source.read_bytes())
                    snapshot.flush()
                    os.link(snapshot.name, capture)
            previous_grade = row["grade"]
            accepted = {path.name: path.read_bytes() for path in paths}
    return phases


def summarize(trials):
    summary = {}
    for arm in dict.fromkeys(trial["arm"] for trial in trials):
        all_trials = [trial["phases"] for trial in trials if trial["arm"] == arm]
        completed = [phases for phases in all_trials if phases.get("repair", {}).get("success")]
        result = summary[arm] = {
            "attempted": len(all_trials), "completed": len(completed),
            "passed_by_stage": {phase: sum(trial.get(phase, {}).get("success", False) for trial in all_trials)
                                for phase in tsv.STAGES},
            "regressions": sum(len(row.get("regressions", [])) for trial in all_trials for row in trial.values()),
        }
        if completed:
            for metric in ("input_tokens", "output_tokens", "seconds", "tool_calls"):
                result[f"median_total_{metric}"] = statistics.median(
                    sum(trial[phase][metric] for phase in tsv.STAGES) for trial in completed
                )
            result["median_native_seconds"] = {
                phase: statistics.median(trial[phase]["grade"]["native_median_seconds"] for trial in completed)
                for phase in tsv.STAGES
            }
    return summary


def assess(summary):
    arms = ("mizume", "rust", "cpp")
    if any(summary.get(arm, {}).get("completed", 0) < 3 for arm in arms):
        return {"status": "insufficient_completed_trials", "minimum_completed_per_arm": 3}
    graph, *baselines = (summary[arm] for arm in arms)
    all_success = all(graph["completed"] * base["attempted"] >= base["completed"] * graph["attempted"]
                      for base in baselines)
    native = {
        phase: graph["median_native_seconds"][phase] <= min(
            0.100, 2 * min(base["median_native_seconds"][phase] for base in baselines)
        ) for phase in tsv.STAGES
    }
    input_key, time_key = "median_total_input_tokens", "median_total_seconds"
    cost = {
        cheaper: all(graph[cheaper] <= 0.8 * base[cheaper] and graph[other] <= 1.2 * base[other]
                     for base in baselines)
        for cheaper, other in ((input_key, time_key), (time_key, input_key))
    }
    return {
        "status": "evaluated", "completion_rate_at_least_each_baseline": all_success,
        "zero_regressions": graph["regressions"] == 0, "native_performance_within_limits": native,
        "development_cost_improved": cost,
        "meets_comparison_thresholds": (all_success and graph["regressions"] == 0
                                        and all(native.values()) and any(cost.values())),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--agent", choices=("codex", "claude"), default="codex")
    parser.add_argument("--model", required=True)
    parser.add_argument("--task", choices=(*tsv.TASKS, *FILE_CONTRACTS), default=tsv.TASKS[0])
    parser.add_argument("--arm", choices=ARTIFACTS, action="append", help="run selected comparison arms")
    parser.add_argument("--provided-intent", action="store_true",
                        help="give all arms the initial acceptance cases and an unfinished CLI entry for RLE or histogram")
    parser.add_argument("--audit-output-writes", action="store_true",
                        help="observe each graded program under a file size limit in addition to the registered score")
    parser.add_argument("--capture-repaired-spg", type=Path,
                        help="save the first repaired Mizume graph only if trial one succeeds")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=350_000)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if args.provided_intent and args.task not in PROVIDED_TASKS:
        parser.error("--provided-intent supports the RLE and histogram protocols")
    args.binary = args.binary.resolve()
    if not args.binary.is_file():
        parser.error("build Mizume or pass --binary")
    if min(args.repetitions, args.seconds, args.token_budget) < 1:
        parser.error("repetitions, seconds, and token budget must be positive")
    arms = list(dict.fromkeys(args.arm or ARTIFACTS))
    capture = args.capture_repaired_spg
    if capture and ("mizume" not in arms or capture.exists() or not capture.parent.is_dir()):
        parser.error("--capture-repaired-spg needs the Mizume arm and a new path in an existing directory")
    randomizer = random.Random(args.seed)
    trials = []
    environment = provenance(args)
    if args.agent == "claude":
        environment["claude"] = version([args.claude, "--version"])
    with tempfile.TemporaryDirectory(prefix="mizume-file-trials-") as scratch:
        for repeat in range(args.repetitions):
            order = arms[:]
            randomizer.shuffle(order)
            for arm in order:
                phases = trial(args, arm, Path(scratch).resolve() / f"{arm}-{repeat}",
                               capture_repair=capture if arm == "mizume" and repeat == 0 else None)
                trials.append({"arm": arm, "repetition": repeat, "phases": phases})
    summary = summarize(trials)
    protocol = {"report_format": 2 if args.task in PROBED_TASKS else 1}
    if args.provided_intent:
        protocol = {"report_format": 3, "initial_conditions": "provided"}
    if args.audit_output_writes:
        protocol["output_write_limit_bytes"] = file_cli.WRITE_PROBE_LIMIT
    print(json.dumps({**protocol,
                      "task": args.task, "agent": args.agent, "model": args.model, "seed": args.seed,
                      "seconds_limit_per_phase": args.seconds, "token_budget_per_phase": args.token_budget,
                      "environment": environment, "trials": trials, "summary": summary,
                      "assessment": assess(summary)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
