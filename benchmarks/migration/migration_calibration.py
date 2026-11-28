"""Measure matched short Codex sessions with and without a Mizume tool connection."""

import argparse
import json
from pathlib import Path
import random
import shlex
import statistics
import tempfile

from benchmarks.migration.api_migration import COMPARISON_MODEL, write_project
from benchmarks.support import ROOT
from benchmarks.agents.compare import MCP_SERVER, agent_run, codex_metrics, provenance

CONDITIONS = [(profile, reads) for profile in ("standard", "mizume") for reads in (0, 1)]


def observation(profile, reads, events, workspace):
    items = [event["item"] for event in events if event.get("type") == "item.completed"]
    answers = [i.get("text", "").strip() for i in items if i.get("type") == "agent_message"]
    actions = [i for i in items if i.get("type") not in {"agent_message", "reasoning", "plan", "todo_list"}]
    correct = len(actions) == reads
    if correct and reads:
        item = actions[0]
        if profile == "standard":
            parts = shlex.split(item.get("command", ""))
            exact = parts == ["pwd"] or (len(parts) == 3 and Path(parts[0]).name in ("zsh", "bash", "sh")
                                       and parts[1] in ("-lc", "-c") and parts[2] == "pwd")
            output = item.get("aggregated_output", "").strip()
            correct = (item.get("type") == "command_execution" and item.get("exit_code") == 0 and exact
                       and bool(output) and Path(output).is_absolute() and Path(output).resolve() == workspace)
        else:
            correct = (item.get("type") == "mcp_tool_call" and item.get("server") == MCP_SERVER
                       and item.get("tool") == "overview" and item.get("status") == "completed"
                       and item.get("arguments") == {"names":["fee"]})
            if correct:
                content = (item.get("result") or {}).get("content", [])
                try:
                    payloads = [json.loads(part["text"]) for part in content if part.get("type") == "text"]
                except (KeyError, ValueError):
                    payloads = []
                correct = (len(payloads) == 1 and isinstance(payloads[0], dict)
                           and [r.get("name") for r in payloads[0].get("roots", [])] == ["fee"])
    return {"action_count":len(actions), "matched_read_instruction":correct, "answered_ok":answers[-1:] == ["OK"]}


def measure(args, profile, reads, workspace):
    instruction = "Make no tool calls." if reads == 0 else (
        'Make exactly one Mizume overview call with arguments {"names":["fee"]}.'
        if profile == "mizume" else "Make exactly one shell tool call running pwd in the current working directory.")
    prompt = f"{instruction} Finish with the single word OK. Work inside this trial workspace."
    arm = "mizume" if profile == "mizume" else "rust"
    result = agent_run(args, arm, workspace, prompt)
    metrics = codex_metrics(result, args.token_budget)
    events = []
    for line in result[1].splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    row = {key:metrics[key] for key in ("agent_status","failure","seconds","session_sha256","input_tokens","output_tokens",
                                        "cached_input_tokens","within_token_budget","tool_calls","mizume_tool_result_bytes")}
    row.update(observation(profile, reads, events, workspace))
    row["adherent"] = bool(row["failure"] is None and row["session_sha256"] and row["within_token_budget"]
                           and row["tool_calls"] == reads and row["matched_read_instruction"] and row["answered_ok"])
    return row


def summarize(config, rows):
    if (config["model"], config["repetitions"], config["seed"], config["callers"], config["unrelated"],
            config["seconds_limit"], config["token_limit"]) != (COMPARISON_MODEL, 5, 0, 200, 200, 180, 350_000):
        raise ValueError("unexpected calibration configuration")
    rng = random.Random(0)
    expected = []
    for n in range(1, 6):
        order = CONDITIONS.copy()
        rng.shuffle(order)
        expected.extend((profile, reads, n) for profile, reads in order)
    if [(r["profile"], r["reads"], r["repetition"]) for r in rows] != expected:
        raise ValueError("incomplete or out-of-order calibration")
    sessions = [r["session_sha256"] for r in rows if r["session_sha256"]]
    if len(set(sessions)) != len(sessions):
        raise ValueError("reused agent session")
    summary = []
    for profile, reads in CONDITIONS:
        group = [r for r in rows if r["profile"] == profile and r["reads"] == reads]
        ok = [r for r in group if r["adherent"]]
        medians = {key:statistics.median(r[key] for r in ok) if ok else None
                   for key in ("input_tokens","output_tokens","seconds")}
        summary.append({"profile":profile, "reads":reads, "adherent":len(ok), "attempts":len(group), "medians":medians})
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args()
    if args.summarize:
        with args.report.open() as source:
            config = json.loads(next(source))["config"]
            print(json.dumps(summarize(config, list(map(json.loads, source))), indent=2))
        return
    args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 180, 350_000
    args.binary = args.binary.resolve()
    config = {"model":args.model,"seconds_limit":args.seconds,"token_limit":args.token_budget,
              "callers":200,"unrelated":200,"seed":0,"repetitions":5,"environment":provenance(args)}
    rng = random.Random(0)
    with args.report.open("x") as report:
        print(json.dumps({"config":config}), file=report, flush=True)
        for n in range(1, 6):
            order = CONDITIONS.copy()
            rng.shuffle(order)
            for profile, reads in order:
                with tempfile.TemporaryDirectory(prefix="migration-calibration-") as temp:
                    root = Path(temp).resolve()
                    write_project("mizume" if profile=="mizume" else "rust", root, args.binary, 200, 200)
                    print(n, profile, reads, flush=True)
                    row = measure(args, profile, reads, root)
                    print(json.dumps({**row,"repetition":n,"profile":profile,"reads":reads}), file=report, flush=True)


if __name__ == "__main__":
    main()
