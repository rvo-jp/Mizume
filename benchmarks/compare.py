#!/usr/bin/env python3
"""Paired Codex trials of the same native-program requirements in Coctra and Rust."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import signal
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
INPUTS = (-2**31, -5, 0, 1, 2, 5, 8, 9, 31, 2**31 - 1)
PERFORMANCE_INPUT = 2_000_001
MATCH_EXIT = 42
MISMATCH_EXIT = 13
INITIAL = (
    "Implement compute(n: i32) -> i32. For n <= 0 return zero. For positive n, "
    "return the sum of positive odd integers <= n, using wrapping signed 32-bit "
    "arithmetic. Accept the entire i32 input domain."
)
CHANGE = (
    INITIAL
    + " Change this implementation so that for n >= 9 the result is doubled "
      "with wrapping 32-bit arithmetic. Preserve all other behavior."
)
DELIVERY = {
    "coctra": (
        "Work only through the configured Coctra MCP tools. Commit your solution to the "
        "project graph with a function named compute having one i32 parameter and an i32 return. "
        "The evaluator supplies an entry point and invokes the function."
    ),
    "rust": (
        "Use the provided local file and command tools to write solution.rs with a public "
        "function compute(n: i32) -> i32. The evaluator supplies the entry point. "
        "Use Rust's standard library only."
    ),
}


def run(command, cwd, timeout, input_text=None):
    started = time.perf_counter()
    with subprocess.Popen(
        command, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, start_new_session=True,
    ) as proc:
        try:
            out, err = proc.communicate(input_text, timeout=timeout)
            return proc.returncode, out, err, time.perf_counter() - started
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            return None, "", "", time.perf_counter() - started


def submit(binary, graph, requests):
    data = "".join(json.dumps(request) + "\n" for request in requests)
    code, output, _, _ = run([binary, "session", graph], graph.parent, 30, data)
    replies = [json.loads(line) for line in output.splitlines()]
    if code != 0 or len(replies) != len(requests) or not all(r.get("ok") for r in replies):
        raise ValueError("Coctra rejected the evaluator operation")
    return [reply["result"] for reply in replies]


def inspect_solution(binary, source):
    if not source.is_file():
        raise ValueError("missing solution")
    snapshot, = submit(binary, source, [{"op": "inspect"}])
    functions = [
        (int(node_id), node) for node_id, node in snapshot["nodes"].items()
        if node["kind"] == "function" and node["name"] == "compute"
    ]
    if len(functions) != 1:
        raise ValueError("expected exactly one compute function")
    function, node = functions[0]
    if node["returns"] != "i32" or len(node["params"]) != 1:
        raise ValueError("expected compute(i32) -> i32")
    if snapshot["nodes"][str(node["params"][0])]["ty"] != "i32":
        raise ValueError("expected compute(i32) -> i32")
    return snapshot, function


def build_case(arm, source, value, wanted, directory, binary, solution):
    directory.mkdir()
    output = directory / "case"
    if arm == "rust":
        if not source.is_file():
            raise ValueError("missing solution")
        (directory / "solution.rs").write_bytes(source.read_bytes())
        wrapper = directory / "grader.rs"
        wrapper.write_text(
            "mod solution;\nfn main() {\n"
            f"  let ok = solution::compute({value}_i32) == {wanted}_i32;\n"
            f"  std::process::exit(if ok {{ {MATCH_EXIT} }} else {{ {MISMATCH_EXIT} }});\n}}\n"
        )
        code, _, _, _ = run(
            ["rustc", "--edition=2024", "-C", "opt-level=2", "-o", output, wrapper],
            directory, 30,
        )
        if code != 0:
            raise ValueError("Rust compilation failed")
    else:
        snapshot, function = solution
        first = snapshot["next_id"]
        graph = directory / "grade.spg.json"
        graph.write_bytes(source.read_bytes())
        def insert(kind, **fields):
            return {"op": "insert", "node": {"kind": kind, **fields}}

        submit(binary, graph, [
            {"op": "begin", "revision": snapshot["revision"]},
            insert("i32", value=value),
            insert("call", function=function, args=[first]),
            insert("i32", value=wanted),
            insert("binary", op="equal", left=first + 1, right=first + 2),
            insert("i32", value=MISMATCH_EXIT),
            insert("let", name="outcome", ty="i32", value=first + 4),
            insert("i32", value=MATCH_EXIT),
            insert("set", binding=first + 5, value=first + 6),
            insert("block", statements=[first + 7]),
            insert("block", statements=[]),
            insert("if", condition=first + 3, then_block=first + 8, else_block=first + 9),
            insert("block", statements=[first + 5, first + 10]),
            insert("read", binding=first + 5),
            insert("function", name="grader", params=[], body=first + 11, returns="i32", result=first + 12),
            {"op": "set_entry", "entry": first + 13},
            {"op": "commit"},
            {"op": "compile", "output": str(output)},
        ])
    return output


def expected(value, updated):
    odds = (max(value, 0) + 1) // 2
    result = odds ** 2 * (2 if updated and value >= 9 else 1)
    return (result + 2**31) % 2**32 - 2**31


def build_and_grade(arm, source, directory, binary, updated, cases=None):
    cases = cases or {value: expected(value, updated) for value in (*INPUTS, PERFORMANCE_INPUT)}
    try:
        solution = inspect_solution(binary, source) if arm == "coctra" else None
    except ValueError as error:
        return {"cases": [], "passed": False, "build_error": str(error), "native_median_seconds": None}

    results, timings = [], []
    for value, wanted in cases.items():
        row = {"input": value, "expected_i32": wanted, "exit": None, "passed": False}
        try:
            exe = build_case(arm, source, value, wanted, directory / f"case-{value}", binary, solution)
            code, _, _, _ = run([exe], exe.parent, 2)
            row.update(exit=code, passed=code == MATCH_EXIT)
            if value == PERFORMANCE_INPUT and row["passed"]:
                for _ in range(7):
                    code, _, _, elapsed = run([exe], exe.parent, 2)
                    if code != MATCH_EXIT:
                        timings.clear()
                        break
                    timings.append(elapsed)
        except ValueError as error:
            row["build_error"] = str(error)
        results.append(row)
    return {
        "cases": results, "passed": all(row["passed"] for row in results),
        "native_median_seconds": statistics.median(timings) if timings else None,
    }


def codex_metrics(result, token_budget):
    status, stdout, stderr, elapsed = result
    calls = set()
    coctra_calls = set()
    coctra_trace = []
    tool_result_bytes = 0
    usage = None
    failure = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "turn.completed":
            usage = event.get("usage")
        if event.get("type") == "turn.failed":
            message = event.get("error", {}).get("message", "").lower()
            if "model is not supported" in message:
                failure = "unsupported_model"
            elif "rate limit" in message or "usage limit" in message:
                failure = "quota_or_rate_limit"
            else:
                failure = "turn_failed"
        if event.get("type") != "item.completed":
            continue
        item = event.get("item", {})
        if item.get("type") in {"command_execution", "file_change", "mcp_tool_call", "web_search"}:
            calls.add(item.get("id"))
        if item.get("type") == "mcp_tool_call" and item.get("server") == "coctra":
            coctra_calls.add(item.get("id"))
            response = item.get("result")
            step = {"tool": item.get("tool"), "status": item.get("status"), "diagnostics": []}
            if isinstance(response, dict):
                tool_result_bytes += len(json.dumps(response, ensure_ascii=False).encode())
                for part in response.get("content", []):
                    if part.get("type") == "text":
                        try:
                            payload = json.loads(part["text"])
                        except (KeyError, json.JSONDecodeError):
                            continue
                        if isinstance(payload, dict):
                            step["diagnostics"].extend(
                                d["code"] for d in payload.get("diagnostics", []) if "code" in d
                            )
            if isinstance(item.get("error"), dict):
                step["tool_error"] = str(item["error"].get("message", ""))[:1024]
            coctra_trace.append(step)
    if status is None:
        failure = "timeout"
    elif status != 0 and failure is None:
        failure = "agent_launch_or_execution_failed"
        if "Operation not permitted" in stderr:
            failure = "agent_environment_permission_denied"
    input_tokens = usage.get("input_tokens") if usage else None
    output_tokens = usage.get("output_tokens") if usage else None
    if status == 0 and failure is None and (input_tokens is None or output_tokens is None):
        failure = "missing_token_usage"
    return {
        "agent_status": status, "failure": failure, "seconds": elapsed,
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "cached_input_tokens": usage.get("cached_input_tokens") if usage else None,
        "within_token_budget": input_tokens + output_tokens <= token_budget
            if input_tokens is not None and output_tokens is not None else None,
        "tool_calls": len(calls), "coctra_calls": len(coctra_calls),
        "coctra_tool_result_bytes": tool_result_bytes,
        "coctra_trace": coctra_trace,
    }


def launch(args, arm, workspace, prompt):
    command = [
        args.codex, "exec", "--ignore-user-config", "--ephemeral", "--json", "--skip-git-repo-check",
        "--sandbox", "workspace-write", "-C", workspace, "--model", args.model,
    ]
    if arm == "coctra":
        project = workspace / "solution.spg.json"
        command += [
            "-c", "mcp_servers.coctra.command=" + json.dumps(str(args.binary)),
            "-c", "mcp_servers.coctra.args=" + json.dumps(["mcp", str(project)]),
            "-c", "mcp_servers.coctra.required=true",
            "-c", 'mcp_servers.coctra.tools.apply.approval_mode="approve"',
        ]
    return codex_metrics(
        run(command + [prompt + "\n\n" + DELIVERY[arm]
                       + "\nKeep compute deterministic and free of I/O. Work inside this trial workspace."],
            workspace, args.seconds),
        args.token_budget,
    )


def trial(args, arm, workspace, grades):
    workspace.mkdir()
    filename = "solution.spg.json" if arm == "coctra" else "solution.rs"
    source = workspace / filename
    phases = {}
    for phase, prompt in (("initial", INITIAL), ("change", CHANGE)):
        print(f"{workspace.name} {phase}", file=sys.stderr, flush=True)
        metrics = launch(args, arm, workspace, prompt)
        phases[phase] = metrics
        if metrics["failure"] or metrics["agent_status"] != 0:
            break
        if arm == "coctra" and metrics["coctra_calls"] == 0:
            metrics["failure"] = "missing_coctra_tool_use"
            break
        if arm == "coctra" and not source.is_file() and any(
            "requires approval" in step.get("tool_error", "")
            for step in metrics["coctra_trace"]
        ):
            metrics["failure"] = "mcp_edit_approval_required"
            break
        grades_for_phase = grades / phase
        grades_for_phase.mkdir(parents=True)
        metrics["grade"] = build_and_grade(arm, source, grades_for_phase, args.binary, phase == "change")
        metrics["success"] = metrics["within_token_budget"] is True and metrics["grade"]["passed"]

    if all("grade" in phases.get(phase, {}) for phase in ("initial", "change")):
        previous = {row["input"] for row in phases["initial"]["grade"]["cases"] if row["passed"]}
        regressions = [
            row["input"] for row in phases["change"]["grade"]["cases"]
            if row["input"] < 9 and row["input"] in previous and not row["passed"]
        ]
        current = phases["change"]["grade"]
        if "build_error" in current:
            regressions = sorted(value for value in previous if value < 9)
        phases["change"]["regression_inputs"] = sorted(regressions)
    return phases


def summarize(trials):
    summary = {}
    for arm in ("coctra", "rust"):
        selected = [trial["phases"] for trial in trials if trial["arm"] == arm]
        summary[arm] = {}
        for phase in ("initial", "change"):
            phases = [trial[phase] for trial in selected if phase in trial]
            evaluated = [result for result in phases if "grade" in result]
            successful = [result for result in evaluated if result["success"]]
            summary[arm][phase] = {
                "attempted": len(phases),
                "evaluated": len(evaluated),
                "passed_within_budget": len(successful),
                "infrastructure_failures": sum(result["failure"] is not None for result in phases),
                "regressions": sum(len(result.get("regression_inputs", ())) for result in phases),
            }
            if evaluated:
                summary[arm][phase]["medians"] = {
                    metric: statistics.median(result[metric] for result in evaluated)
                    for metric in ("seconds", "input_tokens", "output_tokens", "tool_calls")
                }
        repairs = [
            trial for trial in selected
            if trial["initial"].get("success") and "grade" in trial.get("change", {})
        ]
        summary[arm]["repairs"] = {
            "evaluated_after_successful_initial": len(repairs),
            "passed_within_budget": sum(trial["change"]["success"] for trial in repairs),
        }
    return summary


def version(command):
    code, stdout, _, _ = run(command, ROOT, 10)
    return stdout.splitlines()[0] if code == 0 and stdout else None


def provenance(args):
    return {
        "commit": version(["git", "rev-parse", "HEAD"]),
        "coctra_sha256": hashlib.sha256(args.binary.read_bytes()).hexdigest(),
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "codex": version([args.codex, "--version"]),
        "rustc": version(["rustc", "--version"]),
        "clang": version(["clang", "--version"]),
    }


def smoke(binary, directory):
    source = directory / "smoke.spg.json"
    submit(binary, source, [
        {"op": "begin", "revision": 0},
        {"op": "insert", "node": {"kind": "parameter", "name": "n", "ty": "i32"}},
        {"op": "insert", "node": {"kind": "block", "statements": []}},
        {"op": "insert", "node": {"kind": "read", "binding": 1}},
        {"op": "insert", "node": {"kind": "function", "name": "compute", "params": [1],
                                  "body": 2, "returns": "i32", "result": 3}},
        {"op": "commit"},
    ])
    rust = directory / "solution.rs"
    rust.write_text("pub fn compute(n: i32) -> i32 { n }\n")
    valid = True
    for arm, program in (("coctra", source), ("rust", rust)):
        good = directory / (arm + "-pass")
        bad = directory / (arm + "-fail")
        good.mkdir()
        bad.mkdir()
        positive = build_and_grade(arm, program, good, binary, False, {-2**31: -2**31, -1: -1, 9: 9})
        negative = build_and_grade(arm, program, bad, binary, False, {9: 265})
        valid &= (
            positive["passed"] and not negative["passed"]
            and negative["cases"][0]["exit"] == MISMATCH_EXIT
        )
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model")
    parser.add_argument("--repetitions", type=int, default=1)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=250_000)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--smoke", action="store_true", help="test both graders without model calls")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if not args.binary.is_file():
        parser.error("build Coctra or pass --binary")
    if not args.smoke and not args.model:
        parser.error("pass one pinned model for both arms with --model")
    if min(args.repetitions, args.seconds, args.token_budget) < 1:
        parser.error("repetitions, seconds and token budget must be positive")

    with tempfile.TemporaryDirectory(prefix="coctra-bench-") as scratch:
        directory = Path(scratch).resolve()
        if args.smoke:
            ok = smoke(args.binary, directory)
            print(json.dumps({"grader_smoke_passed": ok}))
            return 0 if ok else 1
        randomizer = random.Random(args.seed)
        trials = []
        for repetition in range(args.repetitions):
            arms = ["coctra", "rust"]
            randomizer.shuffle(arms)
            for arm in arms:
                key = f"{arm}-{repetition}"
                phases = trial(args, arm, directory / key, directory / (key + "-hidden"))
                trials.append({"arm": arm, "repetition": repetition, "phases": phases})
        report = {
            "model": args.model, "seed": args.seed, "seconds_limit_per_phase": args.seconds,
            "token_budget_per_phase": args.token_budget, "trials": trials, "summary": summarize(trials),
            "environment": provenance(args),
        }
        print(json.dumps(report, indent=2))
        return 0 if all("grade" in trial["phases"].get("change", {}) for trial in trials) else 1


if __name__ == "__main__":
    sys.exit(main())
