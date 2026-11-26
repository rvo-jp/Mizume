"""Replay one requested repair on each published 200/200 handoff, including healthy controls."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, ROOT, run, submit
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.migration.migration_transport import rpc_request
from benchmarks.migration.public_migration import grade_public
from benchmarks.recovery.recovery_examples import ORIGIN, ORIGIN_SHA256, SOURCE_DIR, examples, install
from benchmarks.recovery.recovery_trials import AUDIT, AUDIT_SHA256


def call(binary, source, tool, args):
    code, out, _, _ = run([binary, "mcp", source], source.parent, 30, rpc_request(tool, args).decode())
    init, reply = map(json.loads, out.splitlines())
    if code != 0 or init["id"] != 1 or reply["id"] != 2:
        raise ValueError("incomplete MCP exchange")
    result = reply["result"]
    part, = result["content"]
    response = json.loads(part["text"])
    return result, response


def request_repair(binary, source, revision):
    return call(binary, source, "apply", {"revision": revision, "edits": [{"op": "repair_literal"}]})


def replay(row, binary, cases, reference, follow_suggestion=False):
    stage = row["stage"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        restore(SOURCE_DIR, row["source_sha256"], root)
        identities = install("mizume", root, binary, cases)
        if digest(sources(root, "mizume")) != row["with_examples_sha256"]:
            raise ValueError("treatment differs from published native examples")
        source = root / ARTIFACTS["mizume"]
        before = source.read_bytes()
        snapshot = json.loads(before)
        evidence = {k: row[k] for k in ("repetition", "stage", "source_sha256", "with_examples_sha256")}
        if follow_suggestion:
            result, report = call(binary, source, "verify", {})
            if result.get("isError") is not False or source.read_bytes() != before:
                raise ValueError("read-only verification failed or changed the graph")
            action = report.get("suggested_call")
            evidence["suggested_call"] = action
            if stage != "fault":
                if action is not None or not all(c["passed"] for c in report["function_checks"]):
                    raise ValueError("unexpected failure or suggestion for a healthy control")
                return {**evidence, "unchanged":True}, snapshot
            if action != {"tool":"apply","arguments":{"revision":snapshot["revision"],"edits":[{"op":"repair_literal"}]}}:
                raise ValueError("missing or unexpected revision-bound repair")
            result, response = call(binary, source, action["tool"], action["arguments"])
        else:
            result, response = request_repair(binary, source, snapshot["revision"])
        after = source.read_bytes()
        if stage != "fault":
            errors = [d["code"] for d in response["diagnostics"]]
            if result.get("isError") is not True or errors != ["no_failing_function_example"] or before != after:
                raise ValueError("already accepted graph was changed or rejected for the wrong reason")
            return {**evidence, "diagnostics": errors, "unchanged": True}, snapshot
        if result.get("isError") is not False:
            raise ValueError("repair refused on known faulty handoff")
        receipt = response["literal_repair"]
        legacy = identities[0][1]
        body = snapshot["nodes"][str(legacy)]["result"]
        literal = snapshot["nodes"][str(body)]["args"][-1]
        if receipt != {"function": legacy, "literal": literal, "previous": -3, "value": 3, "checked_examples": 2}:
            raise ValueError("repair receipt does not name the injected fault")
        verified = [i for i, _ in identities]
        final = json.loads(after)
        if (response["revision"] != snapshot["revision"] + 1 or final["revision"] != response["revision"]
                or response["verified_requirements"] != verified
                or final != {**reference, "revision": final["revision"]}):
            raise ValueError("repair differs from the prior accepted graph or its six conditions")
        checked, = submit(binary, source, [{"op": "verify"}])
        if [c["actual"] for c in checked["function_checks"]] != [c[-1] for c in cases]:
            raise ValueError("restored native results differ from the public examples")
        checks = grade_public("mizume", root, binary, 200, 200, "recovery")
        if len(checks) != 12 or any(values != [True] * 5 for values in checks.values()):
            raise ValueError("independent clients rejected the repair")
        return {**evidence, "output_sha256": digest(sources(root, "mizume")), "repair": receipt,
                "verified_requirements": verified, "matches_accepted_except_revision": True,
                "actual": [c["actual"] for c in checked["function_checks"]], "external_checks": checks}, final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--follow-suggestion", action="store_true", help="use only the action supplied by read-only verify")
    args = parser.parse_args()
    binary = args.binary.resolve()
    audit = AUDIT.read_bytes()
    if hashlib.sha256(audit).hexdigest() != AUDIT_SHA256 or hashlib.sha256(ORIGIN.read_bytes()).hexdigest() != ORIGIN_SHA256:
        raise ValueError("registered source or treatment audit changed")
    _, *rows = map(json.loads, audit.splitlines())
    cases = examples(200, 200)
    print(json.dumps({"binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(), "audit_sha256": AUDIT_SHA256,
                      "origin_sha256": ORIGIN_SHA256, **({"follow_suggestion":True} if args.follow_suggestion else {})}))
    states = {(r["repetition"], r["stage"]): r for r in rows if r["arm"] == "mizume"}
    for repetition in range(1, 6):
        reference = None
        for stage in ("migration", "fault", "recovery"):
            record, graph = replay(states[repetition, stage], binary, cases, reference, args.follow_suggestion)
            if stage == "migration":
                reference = graph
            print(json.dumps(record), flush=True)


if __name__ == "__main__":
    main()
