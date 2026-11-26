"""Replay the recorded CRC32C C-binding regression with and without kernel repair."""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from time import monotonic

from benchmarks.agents.compare import ARTIFACTS, provenance
from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.compatibility import crc32c_agent_trials as pilot
from benchmarks.compatibility import crc32c_mizume as native
from benchmarks.migration.api_migration import COMPARISON_MODEL, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.migration_replay import digest
from benchmarks.recovery.literal_repair_replay import call


def hash_file(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def replay(args, binary, client, initial, root, changed, *, require_binding_receipt=False):
    local = argparse.Namespace(**dict(vars(args), binary=binary))
    source = pilot.setup(root, args.checkout, args.dependency, "mizume", "recovery", initial[0])
    git(root, "init", "--quiet")
    pilot.commit_snapshot(root, source.name, "Accepted previous release")
    with pilot.environment(local, root):
        injected = pilot.corrupt_approved(local, client, "mizume", source)
        pilot.commit_snapshot(root, source.name, "Candidate from the intervening maintenance")
        before = source.read_bytes()
        captured = digest({source.name: before})
        if captured != initial[1]:
            raise ValueError("machine replay did not regenerate the archived regression")
        previous = json.loads(initial[0])
        expected = json.loads(before)
        boundary, = [key for key, node in expected["nodes"].items()
                     if node.get("kind") == "c_export" and node["symbol"] == native.ARCHIVE]
        previous_function = expected["nodes"][boundary]["function"]
        expected["nodes"][boundary] = previous["nodes"][boundary]
        expected["revision"] += 1
        started = monotonic()
        response, payload = call(binary, source, "recover", {})
        seconds = monotonic() - started
        if changed:
            if (response["isError"] or payload["snapshot_repair"]["node"] != int(boundary)
                    or json.loads(source.read_bytes()) != expected):
                raise ValueError(("expected only the C implementation pointer to change", payload))
            binding = payload.get("restored_c_binding")
            if require_binding_receipt and binding != dict(
                declaration=int(boundary), symbol=native.ARCHIVE,
                previous_function=previous_function,
                restored_function=previous["nodes"][boundary]["function"],
            ):
                raise ValueError(("the receipt did not identify the restored C implementation", payload))
            grade = pilot.limited_grade(local, client, "mizume", source, "recovery")
            if not grade["accepted"]:
                raise ValueError(("the repaired package failed the independent clients", grade))
            return dict(input_sha256=captured, injected=injected, repaired_node=int(boundary),
                        verified_requirements=len(payload["verified_requirements"]), binding=binding, grade=grade,
                        seconds=seconds)
        if (not response["isError"] or [item["code"] for item in payload["diagnostics"]] != ["no_snapshot_repair"]
                or source.read_bytes() != before):
            raise ValueError(("baseline did not reproduce the original recovery limit", payload))
        return dict(input_sha256=captured, injected=injected, rejected="no_snapshot_repair", seconds=seconds)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--pilot", type=Path, default=ROOT / "docs/measurements/crc32c-agent-pilot.jsonl")
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--agents", action="store_true")
    parser.add_argument("--receipts", action="store_true", help="compare two processors that both restore the binding")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    for key in ("report", "pilot", "before", "binary", "checkout", "z3"):
        setattr(args, key, getattr(args, key).resolve())
    args.model = COMPARISON_MODEL
    args.seconds, args.token_budget = pilot.BUDGETS
    catalog = subprocess.check_output([args.binary, "tools"], timeout=10)
    old_catalog = subprocess.check_output([args.before, "tools"], timeout=10)
    if not args.receipts and old_catalog != catalog:
        raise ValueError("the two Mizume processors must advertise the same tool catalog")
    with tempfile.TemporaryDirectory(prefix="mizume-crc32c-binding-") as folder, args.report.open("x") as stream:
        root = Path(folder).resolve()
        recorded, starts = pilot.recorded_stage(args.pilot, root / "accepted", "recovery")
        args.dependency = root / "upstream.a"
        args.dependency.write_bytes(pilot.reproducible_archive(
            args.checkout, root / "build", recorded.get("archive_timestamps")))
        args.archive_sha256 = hash_file(args.dependency)
        if args.archive_sha256 != recorded["archive_sha256"]:
            raise ValueError("dependency archive differs from the one used in the pilot")
        client = pilot.Client(args.checkout, root / "client")
        config = dict(upstream=crc.UPSTREAM, archive_sha256=args.archive_sha256, pilot_sha256=hash_file(args.pilot),
                      prior_processor_sha256=hash_file(args.before), model=args.model, repetitions=args.repetitions,
                      seconds_limit=args.seconds, token_limit=args.token_budget, seed=0,
                      agents=args.agents, receipts=args.receipts, tools_sha256=crc.sha(catalog),
                      prior_tools_sha256=crc.sha(old_catalog), environment=provenance(args))
        print(json.dumps(dict(config=config)), file=stream, flush=True)
        treatment = "receipt" if args.receipts else "repair"
        for name, binary, changed in (("baseline", args.before, args.receipts), (treatment, args.binary, True)):
            result = replay(args, binary, client, starts["mizume"], root / name, changed,
                            require_binding_receipt=name == "receipt")
            print(json.dumps(dict(treatment=name, machine_replay=result)), file=stream, flush=True)
        if args.agents:
            pilot.measure_agent_stage(args, client, starts, stream, "recovery", treatment,
                                      source_controls=not args.receipts)


if __name__ == "__main__":
    main()
