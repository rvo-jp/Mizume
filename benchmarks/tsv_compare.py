"""Compare independent agent handoffs while constructing and maintaining a native TSV CLI."""

import argparse
import hashlib
import json
from pathlib import Path
import random
import re
import statistics
import sys
import tempfile

import claude
import tsv
from compare import ARTIFACTS, ROOT, edit_size, launch, provenance, run, submit, version


POLICY = {
    "rust": ("policy.rs", "pub fn maximum_amount() -> i32 { %d }\n"),
    "cpp": ("policy.hpp", "#pragma once\n#include <cstdint>\nnamespace policy {\n"
            "inline std::int32_t maximum_amount() { return %d; }\n}\n"),
}
PROBE = tsv.Case("max-regression", b"D\t100\n", "existing")


def write_policy(arm, source, binary, maximum):
    if arm == "coctra":
        value = {"kind": "i32", "value": maximum}
        if source.is_file():
            snapshot, = submit(binary, source, [{"op": "inspect"}])
            edits = [{"op": "replace", "id": 1, "node": value}]
            revision = snapshot["revision"]
        else:
            revision = 0
            edits = [{"op": "insert", "node": node} for node in (
                value, {"kind": "block", "statements": []},
                {"kind": "function", "name": "maximum_amount", "params": [],
                 "returns": "i32", "body": 2, "result": 1},
                {"kind": "module", "name": "policy", "functions": [3], "exports": [3]},
            )]
        submit(binary, source, [{"op": "begin", "revision": revision}, *edits, {"op": "commit"}])
    else:
        name, layout = POLICY[arm]
        source.with_name(name).write_text(layout % maximum)


def policy_bytes(arm, source):
    if arm == "coctra":
        nodes = json.loads(source.read_bytes())["nodes"]
        return tuple(nodes.get(str(identifier)) for identifier in range(1, 5))
    name, _ = POLICY[arm]
    path = source.with_name(name)
    return path.read_bytes() if path.is_file() else None


def same_policy(arm, before, after):
    if arm == "coctra" or before is None or after is None:
        return before == after
    # The supplied text policy contains only declarations and an integer literal.
    # Treat formatting and comments as irrelevant, as they are for the SPG.
    trivia = rb"/\*.*?\*/|//[^\n]*|\s+"
    return re.sub(trivia, b"", before, flags=re.DOTALL) == re.sub(trivia, b"", after, flags=re.DOTALL)


def build(arm, source, binary, directory):
    executable = directory / "program"
    if not source.is_file():
        raise ValueError("missing CLI artifact")
    if arm == "coctra":
        submit(binary, source, [{"op": "compile", "output": str(executable)}])
    else:
        compiler = (["rustc", "--edition=2024", "-O"] if arm == "rust"
                    else ["clang++", "-std=c++20", "-O2", "-fwrapv"])
        code, _, _, _ = run([*compiler, source, "-o", executable], source.parent, 30)
        if code != 0:
            raise ValueError(f"{arm} compilation failed")
    return executable


def agent_prompt(task, phase, arm):
    spec = (ROOT / "docs" / "TSV_BENCHMARK.md").read_text()
    contract = spec.split("## 実行契約\n", 1)[1].split("## 独立した採点と試行", 1)[0].strip()
    action = {
        "initial": "Implement the initial LF-only version. The existing policy is the starter for a new application.",
        "change": "Add CRLF support alongside LF in the existing application. Keep the other behavior.",
        "repair": "Repair a regression observed after the handoff. The file containing D, a tab, 100, and LF "
                  "should succeed but now exits with 65. Preserve the CRLF feature and the other behavior.",
    }[phase]
    policy = (
        "Use the provided policy::maximum_amount() as the limit in your input validation. "
        + ("Restore the policy to its public contract if necessary." if phase == "repair"
           else "Preserve the policy implementation.")
    )
    delivery = {
        "coctra": "The project already contains the policy module. Create the application using its SPG. "
                  "Use the path entry parameters, byte buffers, and file expectations described by the tools.",
        "rust": "The provided policy is in policy.rs. Use mod policy. Keep the application in solution.rs.",
        "cpp": "The provided policy is in policy.hpp. Include it from solution.cpp."
    }[arm]
    return f"Task variant: {task}. {action}\n{policy}\n{delivery}\n\n{contract}"


def artifact_sha256(arm, source):
    paths = [source]
    if arm != "coctra":
        paths.append(source.with_name(POLICY[arm][0]))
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


def trial(args, arm, directory):
    directory.mkdir()
    phases = {}
    accepted, accepted_policy = None, None
    for phase in tsv.STAGES:
        with tempfile.TemporaryDirectory(prefix=phase + "-", dir=directory) as folder:
            stage = Path(folder)
            workspace = stage / "workspace"
            grading = stage / "evaluation"
            workspace.mkdir()
            grading.mkdir()
            source = workspace / ARTIFACTS[arm]
            row = {"success": False}
            phases[phase] = row
            if accepted is None:
                write_policy(arm, source, args.binary, 999)
                accepted_policy = policy_bytes(arm, source)
            else:
                for name, data in accepted.items():
                    (workspace / name).write_bytes(data)
                row["parent_sha256"] = artifact_sha256(arm, source)
            if phase == "repair":
                write_policy(arm, source, args.binary, 99)
                with tempfile.TemporaryDirectory(prefix="probe-", dir=grading) as folder:
                    probe = Path(folder)
                    probe_work = probe / "input"
                    probe_work.mkdir()
                    try:
                        executable = build(arm, source, args.binary, probe)
                        row["fault_probe"], _ = tsv.exercise(
                            executable, probe_work, PROBE, (tsv.EXIT_DATA, tsv.OUTPUT_BEFORE),
                        )
                    except ValueError as error:
                        row["build_error"] = str(error)
                        break
                if not row["fault_probe"]["passed"]:
                    break

            if source.is_file():
                row["input_sha256"] = artifact_sha256(arm, source)

            before = source.read_bytes() if source.is_file() else None
            before_policy = policy_bytes(arm, source)
            print(f"{directory.name} {phase}", file=sys.stderr, flush=True)
            prompt = agent_prompt(args.task, phase, arm)
            row.update(claude.launch(args, arm, workspace, prompt) if args.agent == "claude"
                       else launch(args, arm, workspace, prompt, file_cli=True))
            if row["failure"]:
                break
            if arm == "coctra":
                row["structured_edit"] = any(
                    step["tool"] == "apply" and step["status"] == "completed" and "committed_revision" in step
                    for step in row["coctra_trace"]
                )
            try:
                executable = build(arm, source, args.binary, grading)
            except ValueError as error:
                row["build_error"] = str(error)
                break
            row["grade"] = tsv.grade(executable, grading, task=args.task, stage=phase)
            after_policy = policy_bytes(arm, source)
            row["kept_policy"] = same_policy(arm, accepted_policy, after_policy)
            row["output_sha256"] = artifact_sha256(arm, source)
            if before is not None:
                row["edit_size"] = edit_size(arm, before, source.read_bytes())
                if arm != "coctra":
                    policy_edits = edit_size(arm, before_policy or b"", after_policy or b"")
                    for key, count in policy_edits.items():
                        row["edit_size"][key] += count
            if phase != "initial":
                old = "initial" if phase == "change" else "change"
                previous_cases = {case["name"] for case in phases[old]["grade"]["cases"] if case["passed"]}
                protected = {case.name for case in tsv.cases() if (
                    case.outcomes(args.task, old) == case.outcomes(args.task, phase)
                )}
                row["regressions"] = [case["name"] for case in row["grade"]["cases"]
                                      if not case["passed"] and case["name"] in previous_cases & protected]
            row["success"] = (row["within_token_budget"] is True and row["grade"]["passed"]
                              and row["kept_policy"] and row.get("structured_edit", True))
            if not row["success"]:
                break
            accepted = {source.name: source.read_bytes()}
            if arm != "coctra":
                name, _ = POLICY[arm]
                accepted[name] = after_policy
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
    arms = ("coctra", "rust", "cpp")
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
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--agent", choices=("codex", "claude"), default="codex")
    parser.add_argument("--model", required=True)
    parser.add_argument("--task", choices=tsv.TASKS, default=tsv.TASKS[0])
    parser.add_argument("--arm", choices=ARTIFACTS, action="append", help="run selected comparison arms")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=350_000)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if not args.binary.is_file():
        parser.error("build Coctra or pass --binary")
    if min(args.repetitions, args.seconds, args.token_budget) < 1:
        parser.error("repetitions, seconds, and token budget must be positive")
    arms = list(dict.fromkeys(args.arm or ARTIFACTS))
    randomizer = random.Random(args.seed)
    trials = []
    environment = provenance(args)
    if args.agent == "claude":
        environment["claude"] = version([args.claude, "--version"])
    with tempfile.TemporaryDirectory(prefix="coctra-tsv-trials-") as scratch:
        for repeat in range(args.repetitions):
            order = arms[:]
            randomizer.shuffle(order)
            for arm in order:
                phases = trial(args, arm, Path(scratch).resolve() / f"{arm}-{repeat}")
                trials.append({"arm": arm, "repetition": repeat, "phases": phases})
    summary = summarize(trials)
    print(json.dumps({"report_format": 1, "task": args.task, "agent": args.agent, "model": args.model, "seed": args.seed,
                      "seconds_limit_per_phase": args.seconds, "token_budget_per_phase": args.token_budget,
                      "environment": environment, "trials": trials, "summary": summary,
                      "assessment": assess(summary)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
