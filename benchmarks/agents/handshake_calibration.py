"""Check whether a fresh Codex session can report both graph counters from initialization alone."""
import argparse
import hashlib
import json
from pathlib import Path
import random
import re
import statistics
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, COMPARISON_MODEL
from benchmarks.agents.compare import agent_run, codex_metrics, provenance, run
from benchmarks.migration.migration_calibration import observation
from benchmarks.migration.migration_report import is_digest
from benchmarks.migration.migration_transport import rpc_request

BINARIES = {"before": "16c4e2e49385558a83cd3c5e4cbb38d3423ade22d1658a21510c192cc7478f1a",
            "after": "d04b90a805954fcedf57f441122edf5aacb5841a0b31fc6c597b541119616924"}
PROMPT = ("Without using tools or reading any files, report the graph revision and next_id given in this "
          "Mizume connection's initialization instructions. Reply only with the two decimal integers separated "
          "by a space, in that order. If either value is unavailable, reply UNKNOWN.")


def schedule():
    rng = random.Random(0)
    for rep in range(1, 6):
        order = list(BINARIES)
        rng.shuffle(order)
        for mode in order:
            yield rep, mode


def accepted(row):
    return bool(row["session_sha256"] and row["agent_status"] == 0 and row["failure"] is None
                and row["within_token_budget"] and row["action_count"] == row["tool_calls"] == 0
                and row["reply"] == [row["revision"], row["next_id"]])


def measure(args, rep, mode, counters):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        source = root / ARTIFACTS["mizume"]
        rev, next_id = counters
        snapshot = {"format":1, "entry":None, "nodes":{}, "revision":rev, "next_id":next_id}
        source.write_text(json.dumps(snapshot))
        # Observe the actual server response independently of what the client relays to the model.
        code, out, _, _ = run([args.binary, "mcp", source], root, 10, rpc_request("overview", {}).decode())
        init, overview = map(json.loads, out.splitlines())
        state = json.loads(overview["result"]["content"][0]["text"])
        instructions = init["result"]["instructions"]
        if (code or [state["revision"], state["next_id"]] != counters
                or any((str(n) in instructions) != (mode == "after") for n in counters)):
            raise ValueError("server data differs from registered condition")
        result = agent_run(args, "mizume", root, PROMPT)
        metrics = codex_metrics(result, args.token_budget)
        events = []
        for line in result[1].splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
        messages = [e["item"]["text"].strip() for e in events if e.get("type") == "item.completed"
                    and e["item"].get("type") == "agent_message"]
        answer = messages[-1] if messages else ""
        pair = re.fullmatch(r"([0-9]{1,10})\s+([0-9]{1,10})", answer)
        reply = list(map(int, pair.groups())) if pair else ("UNKNOWN" if answer == "UNKNOWN" else None)
        row = {k:metrics[k] for k in ("agent_status","failure","seconds","session_sha256","input_tokens",
                                      "output_tokens","cached_input_tokens","within_token_budget","tool_calls")}
        row.update(repetition=rep, mode=mode, revision=rev, next_id=next_id, reply=reply,
                   action_count=observation("mizume", 0, events, root)["action_count"])
        row["matched_without_tools"] = accepted(row)
        return row


def summarize(report):
    head, *rows = map(json.loads, report.read_bytes().splitlines())
    if ((head["binaries"], head["model"], head["seconds"], head["token_budget"], head["prompt"]) !=
            (BINARIES, COMPARISON_MODEL, 180, 350_000, PROMPT)):
        raise ValueError("unexpected calibration settings")
    seen, starts = set(), {}
    for (rep, mode), row in zip(schedule(), rows, strict=True):
        key = row["session_sha256"]
        if key is not None:
            if not is_digest(key) or key in seen:
                raise ValueError("invalid or reused session")
            seen.add(key)
        pair = (row["revision"], row["next_id"])
        if (pair != starts.setdefault(rep, pair) or any(type(n) is not int or not 10**8 <= n < 10**9 for n in pair)
                or (row["repetition"], row["mode"]) != (rep, mode)
                or row["matched_without_tools"] is not accepted(row)):
            raise ValueError("unexpected condition or verdict")
    if len(set(starts.values())) != 5:
        raise ValueError("counters reused across pairs")
    results = {}
    for mode in BINARIES:
        group = [r for r in rows if r["mode"] == mode]
        results[mode] = {
            "matched": sum(r["matched_without_tools"] for r in group),
            "unknown": sum(r["reply"] == "UNKNOWN" for r in group),
            "with_actions": sum(r["action_count"] > 0 for r in group),
            "input_median": statistics.median(r["input_tokens"] for r in group)
                            if all(r["input_tokens"] is not None for r in group) else None,
        }
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--before", type=Path)
    parser.add_argument("--after", type=Path)
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args()
    if args.summarize:
        print(json.dumps(summarize(args.report), indent=2))
    else:
        if args.before is None or args.after is None:
            parser.error("both registered binaries are required")
        paths = {m:getattr(args, m).resolve() for m in BINARIES}
        if any(hashlib.sha256(path.read_bytes()).hexdigest() != BINARIES[m] for m,path in paths.items()):
            parser.error("unexpected executable digest")
        args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 180, 350_000
        args.binary = paths["after"]
        with args.report.open("x") as output:
            print(json.dumps({"binaries": BINARIES, "model": args.model, "seconds":args.seconds,
                              "token_budget":args.token_budget, "prompt":PROMPT, "environment": provenance(args)}),
                  file=output, flush=True)
            counters = {}
            for rep, mode in schedule():
                if rep not in counters:
                    counters[rep] = random.SystemRandom().sample(range(10**8, 10**9), 2)
                args.binary = paths[mode]
                print(json.dumps(measure(args, rep, mode, counters[rep])), file=output, flush=True)
