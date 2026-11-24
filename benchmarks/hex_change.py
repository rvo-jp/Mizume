"""Compare MCP versions on the same accepted lowercase decoder handoff."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tempfile

import hex_decode
from compare import ARTIFACTS, ROOT, submit, version
from tsv_compare import artifact_sha256, build, policy_bytes, trial


def prepare(binary, folder):
    source = folder / ARTIFACTS["coctra"]
    commands = []
    for line in (ROOT / "examples/hex.jsonl").read_text().splitlines():
        op = json.loads(line)
        if op["op"] == "verify":
            break
        commands.append(op)
    submit(binary, source, commands)
    graph, checks = submit(binary, source, [{"op": "inspect"}, {"op": "verify"}])
    if hex_decode.requirement_failures(graph, checks, "initial"):
        raise ValueError("invalid persisted requirements in initial decoder")
    initial = build("coctra", source, binary, folder)
    grade = hex_decode.grade(initial, folder, stage="initial")
    if not grade["passed"]:
        raise ValueError("initial decoder failed native grading")
    return artifact_sha256([source]), ({source.name: source.read_bytes()}, policy_bytes("coctra", source), grade)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for arm in ("baseline", "candidate"):
        parser.add_argument("--" + arm, type=lambda path: Path(path).resolve(), required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", required=True)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--seconds", type=int, default=180)
    parser.add_argument("--token-budget", type=int, default=350_000)
    args = parser.parse_args()
    if min(args.pairs, args.seconds, args.token_budget) < 1:
        parser.error("pairs and budgets must be positive")
    args.task, args.agent = hex_decode.TASK, "codex"
    versions = {arm: getattr(args, arm) for arm in ("baseline", "candidate")}
    with tempfile.TemporaryDirectory(prefix="coctra-hex-change-") as scratch:
        folder = Path(scratch)
        seed_hash, seed = prepare(args.baseline, folder)
        print(json.dumps({
            "model": args.model, "codex": version([args.codex, "--version"]), "pairs": args.pairs,
            "seconds": args.seconds, "token_budget": args.token_budget, "input_sha256": seed_hash,
            "versions": {arm: hashlib.sha256(binary.read_bytes()).hexdigest() for arm, binary in versions.items()},
        }), flush=True)
        for pair in range(args.pairs):
            for arm in (list(versions) if pair % 2 == 0 else list(reversed(versions))):
                print(f"pair {pair + 1} {arm}", file=sys.stderr, flush=True)
                args.binary = versions[arm]
                row = trial(args, "coctra", folder / f"{pair}-{arm}", change_seed=seed)["change"]
                if row["input_sha256"] != seed_hash:
                    raise ValueError("trial did not receive the accepted handoff")
                print(json.dumps({"pair": pair + 1, "arm": arm, **row}), flush=True)


if __name__ == "__main__":
    main()
