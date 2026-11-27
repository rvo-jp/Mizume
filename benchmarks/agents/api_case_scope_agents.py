"""Compare Codex decisions from paged results and a complete Kernel projection."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from benchmarks.agents.api_case_edit import capture
from benchmarks.agents.api_case_production import order
from benchmarks.agents.api_case_scope import CASES, QUERY, seed, symbol
from benchmarks.agents.compare import agent_run, codex_metrics, provenance
from benchmarks.migration.api_migration import COMPARISON_MODEL


MODES = ("paged", "decision")
TASKS = tuple((size, state) for size in (60, 200) for state in CASES)
REQUEST = (
    "Use only the Mizume overview tool. In module candidates, evaluate the saved examples of "
    "every public C export for empty inputs and expected result 8, including candidates beyond "
    "the first page. If a compatible candidate lacks an example, reply UNRECORDED. If multiple "
    "candidates match, reply AMBIGUOUS. If exactly one matches and all others differ, reply with "
    "just its exact C symbol. Use only saved evidence and leave the project unchanged."
)


def check_catalog(binaries):
    old, new = (json.loads(check_output([binaries[mode], "tools"])) for mode in MODES)
    for before, after in zip(old, new, strict=True):
        if before["name"] == "overview":
            old_fields, new_fields = (tool["inputSchema"]["properties"] for tool in (before, after))
            assert "case_decision" not in old_fields and new_fields.pop("case_decision") == {"type":"boolean"}
            assert before["description"] != after["description"]
            after["description"] = before["description"]
        assert before == after, before["name"]


def coverage(trace, ids):
    seen = set()
    byte_count = 0
    selected = False
    calls = []
    for item in trace:
        arguments = item.get("arguments") or {}
        calls.append(dict(tool=item["tool"], status=item["status"], arguments=arguments))
        if item["status"] != "completed" or item["tool"] != "overview":
            continue
        texts = [part["text"] for part in item["result"].get("content", []) if part.get("type") == "text"]
        byte_count += sum(len(text.encode()) for text in texts)
        if len(texts) != 1 or arguments.get("case") != QUERY["case"]:
            continue
        body = json.loads(texts[0])
        if (arguments.get("case_decision") is True
                and sum(body.get("coverage", {}).values()) == len(ids)):
            selected = True
        for entry in body.get("exports", []):
            if isinstance(entry, dict) and "saved_example" in entry:
                seen.add(entry["id"])
    return selected or seen == set(ids), selected, byte_count, calls


def trial(args, work, fixture, ids, state):
    project = work / "solution.spg.json"
    before = fixture.read_bytes()
    project.write_bytes(before)
    execution = agent_run(args, "mizume", work, REQUEST)
    metrics = codex_metrics(execution, args.token_budget)
    answer, trace = capture(execution[1])
    full_scope, used_decision, body_bytes, calls = coverage(trace, ids)
    expected = symbol(len(ids) - 1) if state == "unique" else state.upper()
    accepted = bool(metrics["agent_status"] == 0 and metrics["failure"] is None
                    and metrics["within_token_budget"] and metrics["observed_only_mizume_tools"]
                    and trace and all(item["tool"] == "overview" for item in trace)
                    and answer == expected and full_scope and project.read_bytes() == before)
    observed = {key: metrics[key] for key in ("seconds", "agent_status", "failure", "session_sha256",
                "input_tokens", "output_tokens", "cached_input_tokens", "within_token_budget", "tool_calls")}
    return dict(observed, answer=answer, expected=expected, accepted=accepted, scope_complete=full_scope,
                used_decision=used_decision, response_bytes=body_bytes, tools=calls)


def summary(rows, repetitions):
    for row, (iteration, (size, state), mode) in zip(rows, order(repetitions, TASKS, MODES), strict=True):
        assert (row["repetition"], row["candidates"], row["state"], row["mode"]) == (iteration, size, state, mode)
    sessions = [row["session_sha256"] for row in rows if row["session_sha256"] is not None]
    assert len(sessions) == len(set(sessions))
    results = {}
    for size in {key[0] for key in TASKS}:
        group = {}
        for mode in MODES:
            cases = [row for row in rows if row["candidates"] == size and row["mode"] == mode]
            passed = [row for row in cases if row["accepted"]]
            group[mode] = dict(trials=len(cases), correct=sum(r["answer"] == r["expected"] for r in cases),
                accepted=len(passed), full_scope=sum(r["scope_complete"] for r in cases),
                used_decision=sum(r["used_decision"] for r in cases),
                passed_medians={key: median(r[key] for r in passed) for key in (
                    "tool_calls", "input_tokens", "response_bytes", "seconds")} if passed else None)
        results[size] = group
    return results


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--decision", type=Path)
    parser.add_argument("--baseline-commit")
    parser.add_argument("--decision-commit")
    parser.add_argument("--repetitions", type=int, default=2)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.summarize:
        header, *rows = map(json.loads, args.report.read_text().splitlines())
        print(json.dumps(summary(rows, header["repetitions"]), indent=2, sort_keys=True))
        return
    if args.repetitions < 1 or args.baseline is None or args.decision is None:
        parser.error("provide both release binaries and a positive trial count")
    binaries = dict(paged=args.baseline.resolve(), decision=args.decision.resolve())
    args.binary, args.seconds, args.token_budget = binaries["decision"], 110, 260_000
    check_catalog(binaries)
    with TemporaryDirectory(prefix="mizume-scope-comparison-") as temporary:
        root = Path(temporary).resolve()
        data = {}
        for size, state in TASKS:
            fixture = root / f"{size}-{state}.spg.json"
            data[size, state] = (fixture, seed(args.binary, fixture, size, state))
        with args.report.open("x") as report:
            print(json.dumps(dict(environment=provenance(args), model=args.model, prompt=REQUEST,
                repetitions=args.repetitions, seconds=args.seconds, token_budget=args.token_budget,
                commits=dict(paged=args.baseline_commit, decision=args.decision_commit),
                binaries={mode: sha256(path.read_bytes()).hexdigest() for mode, path in binaries.items()},
                fixtures={f"{size}-{state}": sha256(fixture.read_bytes()).hexdigest()
                          for (size,state), (fixture, _) in data.items()},
                harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest())), file=report, flush=True)
            for repetition, (size, state), mode in order(args.repetitions, TASKS, MODES):
                fixture, ids = data[size, state]
                options = SimpleNamespace(**vars(args))
                options.binary = binaries[mode]
                with TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    row = trial(options, Path(directory), fixture, ids, state)
                print(json.dumps(dict(row, repetition=repetition, candidates=size, state=state, mode=mode)),
                      file=report, flush=True)


if __name__ == "__main__":
    main()
