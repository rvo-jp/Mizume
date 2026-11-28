"""Compare an exact public migration commit check on/off on identical native Kernel processes."""
import argparse
import json
import math
from pathlib import Path
import random
import statistics
import tempfile

from benchmarks.support import ROOT, compact
from benchmarks.agents.compare import provenance
from benchmarks.migration.migration_report import is_digest
from benchmarks.migration.migration_transport import PROJECT, SCALES, expected_native, setup, sha
from benchmarks.native.native_process import measured


def order():
    rng = random.Random(0)
    for callers, unrelated in SCALES:
        for repeat in range(1, 10):
            conditions = [False, True]
            rng.shuffle(conditions)
            for checked in conditions:
                yield callers, unrelated, repeat, checked


def run_trial(binary, project, revision, edit, checked):
    spec = {key: value for key, value in edit.items() if key != "op"}
    commit = {"op": "commit"}
    if checked:
        commit["public_migration"] = spec
    requests = [{"op": "begin", "revision": revision}, edit, commit]
    with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stdout:
        stdin.write("".join(compact(r) + "\n" for r in requests).encode())
        stdin.seek(0)
        code, metrics = measured([binary, "session", project], stdin=stdin, stdout=stdout)
        stdout.seek(0)
        replies = list(map(json.loads, stdout))
    if code != 0 or len(replies) != 3 or not all(r.get("ok") is True for r in replies):
        raise ValueError("comparison transaction failed")
    return replies[1]["result"], replies[2]["result"], metrics


def measure(args):
    config = {"repetitions": 9, "shuffle_seed": 0, "environment": provenance(args)}
    prior = None
    with args.output.open("x") as out:
        print(json.dumps({"config": config}), file=out, flush=True)
        for callers, unrelated, repeat, checked in order():
            if prior != (callers, unrelated):
                with tempfile.TemporaryDirectory() as seed:
                    initial, requests, oracle = setup(args.binary, Path(seed), callers, unrelated)
                apply = requests["apply"]
                reference, final_hash, native = oracle["apply"]
                nodes = len(json.loads(initial)["nodes"])
                prior = callers, unrelated
            with tempfile.TemporaryDirectory() as temp:
                project = Path(temp) / PROJECT
                project.write_bytes(initial)
                edit, commit, usage = run_trial(args.binary, project, apply["revision"], apply["edits"][0], checked)
                receipt = commit.get("verified_migration")
                if (commit.get("revision") != apply["revision"] + 1 or edit["updated_calls"] != callers
                        or edit["variant"] != reference["refactorings"][0]["variant"]
                        or receipt != (reference["verified_migration"] if checked else None)):
                    raise ValueError("process receipts disagree with the reference")
                row = dict(callers=callers, unrelated=unrelated, repetition=repeat, checked=checked,
                           input_sha256=sha(initial), output_sha256=sha(project.read_bytes()), expected_sha256=final_hash,
                           base_nodes=nodes, native=native, receipt=receipt, **usage)
                print(json.dumps(row), file=out, flush=True)


def summarize(config, rows):
    if config["repetitions"] != 9 or config["shuffle_seed"] != 0:
        raise ValueError("unregistered measurement configuration")
    observed = [(r["callers"], r["unrelated"], r["repetition"], r["checked"]) for r in rows]
    if observed != list(order()):
        raise ValueError("incomplete or reordered sample")
    fixtures, groups = {}, {}
    for r in rows:
        c, u = scale = r["callers"], r["unrelated"]
        fixture = r["input_sha256"], r["expected_sha256"], r["base_nodes"]
        if (not all(is_digest(value) for value in fixture[:2]) or r["base_nodes"] <= 0
                or r["output_sha256"] != fixture[1] or fixture[0] == fixture[1]
                or fixtures.setdefault(scale, fixture) != fixture or r["native"] != expected_native(c, u)):
            raise ValueError("different fixture, state, or incomplete native checks")
        receipt = r["receipt"]
        if r["checked"]:
            if (not isinstance(receipt, dict) or receipt.get("migrated_calls") != c or receipt.get("preserved_calls") != 0
                    or receipt.get("checked_base_nodes") != r["base_nodes"] or receipt.get("default") != 3
                    or fixtures.setdefault((*scale, "receipt"), receipt) != receipt):
                raise ValueError("missing or inconsistent public API checks")
        elif receipt is not None:
            raise ValueError("control unexpectedly used public API checks")
        for k in ("wall_ns", "max_rss_bytes", "user_seconds", "system_seconds"):
            if type(r[k]) not in (int, float) or not math.isfinite(r[k]) or r[k] < 0:
                raise ValueError("invalid process observation")
        if min(r["wall_ns"], r["max_rss_bytes"]) <= 0:
            raise ValueError("missing elapsed time or peak RSS")
        groups.setdefault((*scale, r["checked"]), []).append(r)
    return [dict(callers=c, unrelated=u, checked=checked, base_nodes=items[0]["base_nodes"],
                 wall_ms=statistics.median(r["wall_ns"] for r in items)/1e6,
                 cpu_ms=statistics.median((r["user_seconds"] + r["system_seconds"])*1000 for r in items),
                 max_rss_bytes=statistics.median(r["max_rss_bytes"] for r in items))
            for (c,u,checked), items in sorted(groups.items())]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--summarize", action="store_true")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    if args.summarize:
        header, *rows = map(json.loads, args.output.read_bytes().splitlines())
        print(json.dumps(summarize(header["config"], rows), indent=2))
    else:
        args.binary = args.binary.resolve()
        args.codex = "codex"
        measure(args)


if __name__ == "__main__":
    main()
