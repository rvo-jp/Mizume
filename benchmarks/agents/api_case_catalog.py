"""Compare guidance in the tool schema while holding API response content fixed."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from benchmarks.agents.api_case_edit import TASKS, REQUEST, query, success, trial
from benchmarks.agents.compare import ROOT, provenance
from benchmarks.compatibility.sqlite.sqlite_borrowed_prepare import graph_for, prepare
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.recovery.literal_repair_replay import call


MODES = ("baseline", "scope")


def check_catalog(binaries):
    left, right = (json.loads(check_output([binaries[mode], "tools"])) for mode in MODES)
    old, = [tool for tool in left if tool["name"] == "overview"]
    new, = [tool for tool in right if tool["name"] == "overview"]
    schema = new["inputSchema"]["properties"]["case"]
    description = schema.pop("description")
    if ("every direct saved scalar example" not in description
            or new["description"] == old["description"]):
        raise ValueError("scope binary lacks the intended catalog change")
    new["description"] = old["description"]
    if left != right:
        raise ValueError("an unrelated tool schema has changed")
    return description


def schedule(repetitions):
    rng = random.Random(4362)
    for repetition in range(1, repetitions + 1):
        for name in rng.sample(list(TASKS), len(TASKS)):
            for mode in rng.sample(MODES, len(MODES)):
                yield repetition, name, mode


def summary(repetitions, rows):
    for row, key in zip(rows, schedule(repetitions), strict=True):
        if tuple(row[k] for k in ("repetition", "task", "mode")) != key:
            raise ValueError("catalog comparisons are missing or out of order")
    sessions = [row["session_sha256"] for row in rows if row["session_sha256"] is not None]
    if len(sessions) != len(set(sessions)):
        raise ValueError("a Codex session was reused")
    result = {}
    for mode in MODES:
        all_rows = [r for r in rows if r["mode"] == mode]
        accepted = [r for r in all_rows if r["accepted"]]
        result[mode] = dict(
            accepted=len(accepted), trials=len(all_rows),
            correct_outcome=sum(r["grade"]["passed"] for r in all_rows),
            calls=median(r["tool_calls"] for r in accepted) if accepted else None,
            input=median(r["input_tokens"] for r in accepted) if accepted else None,
            seconds=median(r["seconds"] for r in accepted) if accepted else None,
        )
    paired = {}
    for item in rows:
        if item["accepted"]:
            paired.setdefault((item["task"], item["repetition"]), {})[item["mode"]] = item
    valid = [pair for pair in paired.values() if len(pair) == len(MODES)]
    result["paired_scope_minus_baseline"] = {
        "pairs": len(valid),
        **{key: median(p["scope"][key] - p["baseline"][key] for p in valid) if valid else None
           for key in ("tool_calls", "input_tokens", "seconds")},
    }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--scope", type=Path)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.summarize:
        settings, *rows = map(json.loads, args.report.read_text().splitlines())
        print(json.dumps(summary(settings["repetitions"], rows), indent=2))
        return
    if args.baseline is None or args.scope is None or args.archives is None or args.repetitions < 1:
        parser.error("two binaries and SQLite archives are required, with a positive trial count")
    binaries = {mode: getattr(args, mode).resolve() for mode in MODES}
    description = check_catalog(binaries)
    args.seconds, args.token_budget = 90, 220_000
    args.binary = binaries["baseline"]
    with TemporaryDirectory(prefix="mizume-case-catalog-") as temporary:
        root = Path(temporary).resolve()
        dependency = prepare(root, args.archives.resolve())
        fixture = root / "fixture.spg.json"
        graph_for(args.binary, fixture, dependency)
        for task in TASKS.values():
            cmd = query(task, "case")
            responses = [success(*call(binaries[mode], fixture, "overview", cmd)) for mode in MODES]
            if responses[0] != responses[1]:
                raise ValueError("the two binaries returned different case evidence")
        with args.report.open("x") as output:
            settings = dict(environment=provenance(args), scope_description=description, request=REQUEST,
                            repetitions=args.repetitions, model=args.model, seconds=args.seconds,
                            token_budget=args.token_budget, fixture_sha256=sha256(fixture.read_bytes()).hexdigest(),
                            binaries={mode: sha256(path.read_bytes()).hexdigest() for mode, path in binaries.items()},
                            harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
            print(json.dumps(settings), file=output, flush=True)
            for repetition, name, mode in schedule(args.repetitions):
                options = SimpleNamespace(**vars(args))
                options.binary = binaries[mode]
                with TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    observation = trial(options, Path(directory), fixture, dependency.parent,
                                        TASKS[name], "case", False)
                print(json.dumps(dict(observation, repetition=repetition, task=name, mode=mode)),
                      file=output, flush=True)


if __name__ == "__main__":
    main()
