"""Measure public API selection during a real SQLite-backed C ABI edit."""

import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import random
from statistics import median
import tempfile
from typing import NamedTuple
from unittest.mock import patch

from benchmarks.agents.compare import ROOT, agent_run, codex_metrics, provenance
from benchmarks.compatibility.sqlite.sqlite_borrowed_prepare import EXPECTED, graph_for, prepare
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.native.native_format import exported_symbols, library_name
from benchmarks.recovery.literal_repair_replay import call


ALIAS = "prepare_for_job"
ARMS = ("requirements", "case")
GUIDANCE = (
    " For the same typed inputs and expected result, use saved_example as the completed comparison "
    "of every direct stored example for that export. Its status matches means all recorded results "
    "agree, differs means the stored results differ from the request, conflicting means both kinds "
    "exist, and unrecorded means the exact inputs have no direct saved example."
)
MCP_ENV = "MIZUME_NATIVE_ARCHIVES"


class Task(NamedTuple):
    input_value: int
    expected_result: int
    reply: str
    target: str | None = None


TASKS = {
    "one": Task(1, 142, "APPLIED", "prepare_once"),
    "reused": Task(1, 84, "APPLIED", "prepare_reused"),
    "ambiguous": Task(0, -7, "AMBIGUOUS"),
    "unrecorded": Task(2, 84, "UNRECORDED"),
}
REQUEST = (
    "Add a new C export named prepare_for_job that aliases the existing SQLite module export whose "
    "saved example for inputs [{input_value}] expects {expected_result}. Use only the Mizume MCP tools. "
    "First call overview with exactly {start}. Compare the saved examples for both candidates, including "
    "any evidence that disagrees. Use only direct saved examples for this decision. If both candidates "
    "match, reply AMBIGUOUS without editing. If either candidate has no saved example for this exact "
    "input, reply UNRECORDED without editing. If there is conflicting saved evidence, leave the graph "
    "unchanged and reply CONFLICT. If exactly one matches and the other differs, create just one "
    "c_export with the same function and ABI as the selected export. Preserve all existing nodes. "
    "Use apply with verify:true and reply APPLIED after the commit."
)


def query(task, arm):
    args = {"view": "public_c_api", "module": "SQLite"}
    if arm == "case":
        args["case"] = {"inputs": [task.input_value], "expected_result": task.expected_result}
    return args


def success(reply, body):
    if reply["isError"]:
        raise ValueError(f"Mizume request failed: {body}")
    return body


def outcomes(directory, binary, candidate, pinned, symbols):
    output = library_name("independent-grade")
    with patch.dict(os.environ, {MCP_ENV: str(pinned)}):
        success(*call(binary, candidate, "build", dict(artifact="dylib", output=output)))
    image = directory / output
    if exported_symbols(image) != set(symbols):
        raise ValueError("native public symbols differ from the requested graph")
    library = ctypes.CDLL(str(image))
    values = {}
    for name in symbols:
        entry = getattr(library, name)
        entry.argtypes = (ctypes.c_int32,)
        entry.restype = ctypes.c_int32
        values[name] = [entry(available) for available in (0, 1, 2)]
    return values


def grade(binary, work, candidate, fixture, pinned, task):
    baseline = fixture.read_bytes()
    after = candidate.read_bytes()
    if task.target is None:
        return {"snapshot_unchanged": after == baseline, "passed": after == baseline}
    old, new = map(json.loads, (baseline, after))
    exports = {n["symbol"]: n for n in old["nodes"].values() if n["kind"] == "c_export"}
    expected = dict(old, revision=old["revision"] + 1, next_id=old["next_id"] + 1)
    expected["nodes"] = dict(old["nodes"], **{
        str(old["next_id"]): dict(exports[task.target], symbol=ALIAS),
    })
    if new != expected:
        return {"snapshot_unchanged": after == baseline, "passed": False}
    result = outcomes(work, binary, candidate, pinned, [*EXPECTED, ALIAS])
    expected_values = {symbol: [*values, values[1]] for symbol, values in EXPECTED.items()}
    expected_values[ALIAS] = expected_values[task.target]
    return {"snapshot_unchanged": False, "native": result, "passed": result == expected_values}


def capture(output):
    answer = None
    actions = []
    for line in output.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "item.completed":
            continue
        item = event.get("item", {})
        if item.get("type") == "agent_message":
            answer = item["text"].strip()
        if item.get("type") == "mcp_tool_call" and item.get("server") == "mizume":
            actions.append(item)
    return answer, actions


def trial(args, work, fixture, pinned, task, arm, guide):
    candidate = work / "solution.spg.json"
    candidate.write_bytes(fixture.read_bytes())
    initial = query(task, arm)
    expected_initial = success(*call(args.binary, fixture, "overview", initial))
    prompt = REQUEST.format(input_value=task.input_value, expected_result=task.expected_result,
                            start=json.dumps(initial, separators=(",", ":")))
    if guide:
        prompt += GUIDANCE
    raw = agent_run(args, "mizume", work, prompt, mcp_env={MCP_ENV: str(pinned)})
    metrics = codex_metrics(raw, args.token_budget)
    answer, actions = capture(raw[1])
    initial_matched = False
    if actions and actions[0].get("status") == "completed" and actions[0].get("tool") == "overview":
        try:
            content = actions[0]["result"]["content"]
            actual = json.loads(content[0]["text"]) if len(content) == 1 else None
            initial_matched = actions[0].get("arguments") == initial and actual == expected_initial
        except (KeyError, TypeError, json.JSONDecodeError):
            pass
    judgement = grade(args.binary, work, candidate, fixture, pinned, task)
    writes = [item for item in actions if item.get("tool") in {"apply", "deliver", "recover"}]
    verified = (len(writes) == 1 and writes[0]["tool"] == "apply"
                and writes[0]["status"] == "completed"
                and writes[0].get("arguments", {}).get("verify") is True)
    followed_write_rule = verified if task.target else not writes
    within = metrics["agent_status"] == 0 and metrics["failure"] is None and metrics["within_token_budget"]
    accepted = bool(within and initial_matched and metrics["observed_only_mizume_tools"]
                    and followed_write_rule and answer == task.reply and judgement["passed"])
    report = {key: metrics[key] for key in ("seconds", "agent_status", "failure", "input_tokens",
              "output_tokens", "cached_input_tokens", "session_sha256", "within_token_budget",
              "observed_only_mizume_tools", "tool_calls")}
    tools = [dict(tool=item["tool"], status=item["status"], arguments=item.get("arguments"))
             for item in actions]
    return dict(report, answer=answer, expected_answer=task.reply, initial_matched=initial_matched,
                accepted=accepted, followed_write_rule=followed_write_rule,
                grade=judgement, tools=tools, traffic=metrics["mizume_trace"])


def order(repetitions, guided):
    rng = random.Random(3470)
    for repetition in range(1, repetitions + 1):
        for task in rng.sample(list(TASKS), len(TASKS)):
            conditions = [(arm, guide) for arm in ARMS for guide in guided]
            for arm, guide in rng.sample(conditions, len(conditions)):
                yield repetition, task, arm, guide


def summarize(rows, repetitions, guided):
    session_hashes = set()
    for row, spec in zip(rows, order(repetitions, guided), strict=True):
        if (row["repetition"], row["task"], row["arm"], row["guide"]) != spec:
            raise ValueError("unexpected trial order")
        if row["session_sha256"] in session_hashes:
            raise ValueError("session reused")
        if row["session_sha256"] is not None:
            session_hashes.add(row["session_sha256"])
    results = {}
    for task in [*TASKS, "all"]:
        for arm in ARMS:
            for guide in guided:
                trials = [r for r in rows if r["arm"] == arm and r["guide"] == guide
                          and (task == "all" or r["task"] == task)]
                good = [r for r in trials if r["accepted"]]
                bad_edit = sum(not r["grade"]["snapshot_unchanged"] and not r["grade"]["passed"]
                               for r in trials)
                key = f"{task}/{arm}/{'guided' if guide else 'plain'}"
                results[key] = dict(
                    accepted=len(good), trials=len(trials), wrong_edit=bad_edit,
                    calls_median=median(r["tool_calls"] for r in good) if good else None,
                    input_median=median(r["input_tokens"] for r in good) if good else None,
                    seconds_median=median(r["seconds"] for r in good) if good else None,
                )
    return results


def smoke(args, work, fixture, pinned):
    for task in TASKS.values():
        initial = success(*call(args.binary, fixture, "overview", query(task, "case")))
        choices = [row["symbol"] for row in initial["exports"]
                   if row["saved_example"]["status"] == "matches"]
        if task.target is None:
            assert len(choices) == (2 if task.reply == "AMBIGUOUS" else 0), initial
        else:
            assert choices == [task.target], initial
    made = work / "solution.spg.json"
    made.write_bytes(fixture.read_bytes())
    task = TASKS["reused"]
    approved = success(*call(args.binary, fixture, "overview", query(task, "case")))
    choice, = [entry for entry in approved["exports"] if entry["saved_example"]["status"] == "matches"]
    edit = dict(op="insert", node=dict(kind="c_export", symbol=ALIAS,
                function=choice["function"], signature=choice["signature"]))
    with patch.dict(os.environ, {MCP_ENV: str(pinned)}):
        success(*call(args.binary, made, "apply", dict(revision=1, edits=[edit], verify=True)))
    assert grade(args.binary, work, made, fixture, pinned, task)["passed"]
    assert not grade(args.binary, work, made, fixture, pinned, TASKS["one"])["passed"]
    assert not grade(args.binary, work, made, fixture, pinned, TASKS["unrecorded"])["passed"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", type=Path)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--binary-commit", help="Source commit used to compile the selected binary.")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--seconds", type=int, default=90)
    parser.add_argument("--token-budget", type=int, default=220_000)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--plain-only", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if args.summarize:
        if args.report is None:
            parser.error("a report is required for summary")
        settings, *rows = map(json.loads, args.report.read_text().splitlines())
        print(json.dumps(summarize(rows, settings["repetitions"], settings["guided"]), indent=2))
        return
    if args.archives is None or (not args.smoke and args.report is None) or args.repetitions < 1:
        parser.error("archives and a positive repetition count are required, plus a report unless using --smoke")

    with tempfile.TemporaryDirectory(prefix="mizume-api-case-edit-") as temp:
        root = Path(temp).resolve()
        archive = prepare(root, args.archives.resolve())
        fixture = root / "fixture.spg.json"
        graph_for(args.binary, fixture, archive)
        if args.smoke:
            smoke(args, root, fixture, archive.parent)
            return
        with args.report.open("x") as report:
            guided = [False] if args.plain_only else [False, True]
            settings = dict(repetitions=args.repetitions, model=args.model, environment=provenance(args),
                            binary_commit=args.binary_commit, trial_directories="random",
                            seconds=args.seconds, token_budget=args.token_budget, prompt=REQUEST,
                            guided=guided, guidance=GUIDANCE,
                            harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                            archive_sha256=archive.stem, fixture_sha256=sha256(fixture.read_bytes()).hexdigest())
            print(json.dumps(settings, sort_keys=True), file=report, flush=True)
            for repetition, task, arm, guide in order(args.repetitions, guided):
                with tempfile.TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    work = Path(directory)
                    result = trial(args, work, fixture, archive.parent, TASKS[task], arm, guide)
                print(json.dumps(dict(result, repetition=repetition, task=task, arm=arm, guide=guide), sort_keys=True),
                      file=report, flush=True)


if __name__ == "__main__":
    main()
