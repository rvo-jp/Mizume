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

from workloads import CHANGE, INITIAL, MODULES, RECOVERY, SIGNATURE, TASKS, Case, cases, signature_seed

ROOT = Path(__file__).resolve().parent.parent
MATCH_EXIT = 42
MISMATCH_EXIT = 13
DELIVERY = {
    "coctra": "Work only through the configured Coctra MCP tools. Commit your solution to the project graph.",
    "rust": "Use the local file and command tools. Put the solution in solution.rs using the Rust standard library.",
}


class BuildError(ValueError):
    def __init__(self, message, codes):
        super().__init__(message)
        self.codes = sorted(set(codes))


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
    if code != 0 or len(replies) != len(requests):
        raise ValueError("Coctra session did not complete the evaluator operations")
    rejected = [reply for reply in replies if not reply.get("ok")]
    if rejected:
        raise BuildError(
            "Coctra rejected the evaluator operation",
            (diagnostic["code"] for reply in rejected for diagnostic in reply["diagnostics"]),
        )
    return [reply["result"] for reply in replies]


def inspect_solution(binary, source):
    if not source.is_file():
        raise ValueError("missing solution")
    snapshot, = submit(binary, source, [{"op": "inspect"}])
    functions = {}
    for node_id, node in snapshot["nodes"].items():
        if node["kind"] == "function":
            functions.setdefault((None, node["name"]), []).append(int(node_id))
        elif node["kind"] == "module":
            for member in node["functions"]:
                function = snapshot["nodes"][str(member)]
                functions.setdefault((node["name"], function["name"]), []).append(member)
    return snapshot, functions


def build_case(arm, source, case, directory, binary, solution):
    directory.mkdir()
    output = directory / "case"
    name, values, wanted = case.function, case.args, case.expected
    if arm == "rust":
        if not source.is_file():
            raise ValueError("missing solution")
        (directory / "solution.rs").write_bytes(source.read_bytes())
        wrapper = directory / "grader.rs"
        literals = ", ".join(f"{value}_i32" for value in values)
        wrapper.write_text(
            "mod solution;\nfn main() {\n"
            f"  let ok = solution::{name}({literals}) == {wanted}_i32;\n"
            f"  std::process::exit(if ok {{ {MATCH_EXIT} }} else {{ {MISMATCH_EXIT} }});\n}}\n"
        )
        code, _, stderr, _ = run(
            ["rustc", "--edition=2024", "--error-format=json", "-C", "opt-level=2", "-o", output, wrapper],
            directory, 30,
        )
        if code != 0:
            codes = []
            for line in stderr.splitlines():
                try:
                    diagnostic = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if diagnostic.get("level") == "error" and diagnostic.get("code"):
                    codes.append(diagnostic["code"]["code"])
            raise BuildError("Rust compilation failed", codes)
    else:
        snapshot, functions = solution
        module, delimiter, function_name = name.partition("::")
        key = (module, function_name) if delimiter else (None, name)
        matches = functions.get(key, [])
        if len(matches) != 1:
            raise ValueError(f"expected exactly one {name} function")
        function, = matches
        signature = snapshot["nodes"][str(function)]
        types = [snapshot["nodes"][str(param)]["ty"] for param in signature["params"]]
        if types != ["i32"] * len(values) or signature["returns"] != "i32":
            raise ValueError(f"{name} has an unexpected signature")
        graph = directory / "grade.spg.json"
        graph.write_bytes(source.read_bytes())
        requests = [{"op": "begin", "revision": snapshot["revision"]}]

        def insert(kind, **fields):
            identifier = snapshot["next_id"] + len(requests) - 1
            requests.append({"op": "insert", "node": {"kind": kind, **fields}})
            return identifier

        args = [insert("i32", value=value) for value in values]
        actual = insert("call", function=function, args=args)
        expected = insert("i32", value=wanted)
        condition = insert("binary", op="equal", left=actual, right=expected)
        default = insert("i32", value=MISMATCH_EXIT)
        outcome = insert("let", name="outcome", ty="i32", value=default)
        matched = insert("i32", value=MATCH_EXIT)
        assignment = insert("set", binding=outcome, value=matched)
        yes = insert("block", statements=[assignment])
        no = insert("block", statements=[])
        check = insert("if", condition=condition, then_block=yes, else_block=no)
        body = insert("block", statements=[outcome, check])
        result = insert("read", binding=outcome)
        entry = insert("function", name="grader", params=[], body=body, returns="i32", result=result)
        submit(binary, graph, requests + [
            {"op": "set_entry", "entry": entry},
            {"op": "commit"},
            {"op": "compile", "output": str(output)},
        ])
    return output


def build_and_grade(arm, source, directory, binary, cases):
    try:
        solution = inspect_solution(binary, source) if arm == "coctra" else None
    except ValueError as error:
        return {"cases": [], "passed": False, "build_error": str(error), "native_median_seconds": None}

    results, timings = [], []
    for index, case in enumerate(cases):
        row = {"function": case.function, "args": case.args,
               "expected_i32": case.expected, "exit": None, "passed": False}
        try:
            exe = build_case(arm, source, case, directory / f"case-{index}", binary, solution)
            code, _, _, _ = run([exe], exe.parent, 2)
            row.update(exit=code, passed=code == MATCH_EXIT)
            if case.timed and row["passed"]:
                for _ in range(7):
                    code, _, _, elapsed = run([exe], exe.parent, 2)
                    if code != MATCH_EXIT:
                        timings.clear()
                        break
                    timings.append(elapsed)
        except ValueError as error:
            row["build_error"] = str(error)
            if isinstance(error, BuildError):
                row["diagnostics"] = error.codes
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
            arguments = item.get("arguments")
            if isinstance(arguments, dict):
                if step["tool"] == "overview":
                    step["filtered_by_name"] = bool(arguments.get("names"))
                    step["has_cursor"] = arguments.get("after") is not None
                elif step["tool"] == "nodes":
                    ids = arguments.get("ids", [])
                    step["id_count"] = len(ids) if isinstance(ids, list) else None
                    step["requested_subtree"] = arguments.get("subtree") is not None
                    roots = arguments.get("subtrees", [])
                    step["subtree_count"] = len(roots) if isinstance(roots, list) else None
                    step["requested_incoming"] = arguments.get("incoming_to") is not None
                    step["has_cursor"] = arguments.get("after") is not None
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
                       + (" Expose the requested functions as public functions." if arm == "rust" else "")
                       + "\nThe evaluator supplies an entry point. Keep functions deterministic and free of I/O. "
                         "Work inside this trial workspace."],
            workspace, args.seconds),
        args.token_budget,
    )


def write_seed(arm, source, binary, unrelated, changed=False, incomplete=False, modular=False):
    rust, requests = signature_seed(unrelated, changed, incomplete, modular)
    if arm == "coctra":
        submit(binary, source, requests)
    else:
        source.write_text(rust)


def probe_incomplete(arm, source, binary, directory):
    expected = ["unfilled_hole" if arm == "coctra" else "E0061"]
    try:
        solution = inspect_solution(binary, source) if arm == "coctra" else None
        build_case(arm, source, Case("secondary", (0,), -3), directory, binary, solution)
    except BuildError as error:
        reproduced = error.codes == expected and not (directory / "case").exists()
        return {"reproduced": reproduced, "diagnostics": error.codes}
    except ValueError as error:
        return {"reproduced": False, "error": str(error)}
    return {"reproduced": False, "error": "incomplete program compiled"}


def trial(args, arm, workspace, grades):
    workspace.mkdir()
    filename = "solution.spg.json" if arm == "coctra" else "solution.rs"
    source = workspace / filename
    phases = {}
    baseline = cases(args.task, "initial", args.unrelated)
    changed = cases(args.task, "change", args.unrelated)
    if args.task != "arithmetic":
        baseline_directory = grades / "baseline"
        baseline_directory.mkdir(parents=True)
        baseline_source = baseline_directory / filename if args.task == "recovery" else source
        write_seed(arm, baseline_source, args.binary, args.unrelated,
                   changed=args.task == "recovery", modular=args.task == "modules")
        grade = build_and_grade(arm, baseline_source, baseline_directory, args.binary, baseline)
        phases["baseline"] = {"grade": grade, "success": grade["passed"]}
        if not grade["passed"]:
            return phases
        if args.task == "recovery":
            write_seed(arm, source, args.binary, args.unrelated, incomplete=True)
            phases["incomplete"] = probe_incomplete(arm, source, args.binary, grades / "incomplete")
            if not phases["incomplete"]["reproduced"]:
                return phases
        prompt = {"signature": SIGNATURE, "recovery": RECOVERY, "modules": MODULES}[args.task]
        prompts = (("change", prompt, changed),)
    else:
        prompts = (("initial", INITIAL, baseline), ("change", CHANGE, changed))

    for phase, prompt, phase_cases in prompts:
        print(f"{workspace.name} {phase}", file=sys.stderr, flush=True)
        metrics = launch(args, arm, workspace, prompt)
        phases[phase] = metrics
        if metrics["failure"] or metrics["agent_status"] != 0:
            break
        if arm == "coctra" and metrics["coctra_calls"] == 0:
            metrics["failure"] = "missing_coctra_tool_use"
            break
        if arm == "coctra" and not any(
            step["tool"] == "apply" and step["status"] == "completed" for step in metrics["coctra_trace"]
        ) and any(
            "requires approval" in step.get("tool_error", "") for step in metrics["coctra_trace"]
        ):
            metrics["failure"] = "mcp_edit_approval_required"
            break
        grades_for_phase = grades / phase
        grades_for_phase.mkdir(parents=True)
        metrics["grade"] = build_and_grade(arm, source, grades_for_phase, args.binary, phase_cases)
        metrics["success"] = metrics["within_token_budget"] is True and metrics["grade"]["passed"]

    original = phases.get("baseline", phases.get("initial", {}))
    updated = phases.get("change", {})
    if "grade" in original and "grade" in updated:
        unchanged = {case.key: case.expected for case in changed if case.regression}
        passed_before = {
            (row["function"], row["args"]): row["expected_i32"]
            for row in original["grade"]["cases"] if row["passed"]
        }
        passed_after = {
            (row["function"], row["args"])
            for row in updated["grade"]["cases"] if row["passed"]
        }
        updated["regression_cases"] = [
            {"function": name, "args": values} for name, values in sorted(passed_before)
            if unchanged.get((name, values)) == passed_before[(name, values)]
            and (name, values) not in passed_after
        ]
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
                "regressions": sum(len(result.get("regression_cases", ())) for result in phases),
            }
            if evaluated:
                summary[arm][phase]["medians"] = {
                    metric: statistics.median(result[metric] for result in evaluated)
                    for metric in ("seconds", "input_tokens", "output_tokens", "tool_calls")
                }
        repairs = [
            trial for trial in selected
            if trial.get("baseline", trial.get("initial", {})).get("success") and "grade" in trial.get("change", {})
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
        positive = build_and_grade(arm, program, good, binary, [Case("compute", (n,), n) for n in (-2**31, -1, 9)])
        negative = build_and_grade(arm, program, bad, binary, [Case("compute", (9,), 265)])
        valid &= (
            positive["passed"] and not negative["passed"]
            and negative["cases"][0]["exit"] == MISMATCH_EXIT
        )
    for arm in ("coctra", "rust"):
        parent = directory / f"signature-{arm}"
        parent.mkdir()
        for phase in ("initial", "change"):
            workspace = parent / phase
            workspace.mkdir()
            source = workspace / ("solution.spg.json" if arm == "coctra" else "solution.rs")
            write_seed(arm, source, binary, 64, changed=phase == "change")
            grade = build_and_grade(arm, source, workspace, binary, cases("signature", phase))
            if not grade["passed"]:
                print(f"{arm} {phase} fixture: {grade}", file=sys.stderr)
            valid &= grade["passed"]
            if phase == "initial":
                negative = workspace / "negative"
                negative.mkdir()
                mismatch = build_and_grade(
                    arm, source, negative, binary,
                    [Case("adjust", (7, -5), 2), Case("compute", (0,), 5)]
                )
                valid &= [row["passed"] for row in mismatch["cases"]] == [False, True]
        incomplete = parent / "incomplete"
        incomplete.mkdir()
        source = incomplete / ("solution.spg.json" if arm == "coctra" else "solution.rs")
        write_seed(arm, source, binary, 0, incomplete=True)
        precondition = probe_incomplete(arm, source, binary, incomplete / "probe")
        if not precondition["reproduced"]:
            print(f"{arm} incomplete fixture: {precondition}", file=sys.stderr)
        valid &= precondition["reproduced"]
        modular = parent / "modular"
        modular.mkdir()
        source = modular / ("solution.spg.json" if arm == "coctra" else "solution.rs")
        write_seed(arm, source, binary, 2, changed=True, modular=True)
        grade = build_and_grade(arm, source, modular, binary, cases("modules", "change", 2))
        if not grade["passed"]:
            print(f"{arm} modular fixture: {grade}", file=sys.stderr)
        valid &= grade["passed"]
    return valid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model")
    parser.add_argument("--task", choices=TASKS, default="arithmetic")
    parser.add_argument("--unrelated", type=int, default=64, help="unrelated functions in seeded fixtures")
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

    if args.unrelated < 0:
        parser.error("unrelated must be nonnegative")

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
            "report_format": 2, "task": args.task,
            "unrelated_functions": args.unrelated if args.task != "arithmetic" else None,
            "model": args.model, "seed": args.seed, "seconds_limit_per_phase": args.seconds,
            "token_budget_per_phase": args.token_budget, "trials": trials, "summary": summarize(trials),
            "environment": provenance(args),
        }
        print(json.dumps(report, indent=2))
        return 0 if all("grade" in trial["phases"].get("change", {}) for trial in trials) else 1


if __name__ == "__main__":
    sys.exit(main())
