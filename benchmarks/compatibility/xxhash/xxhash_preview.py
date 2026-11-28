"""Check historical repair discovery from the same clean XXH32 graph in fresh MCP sessions."""
import argparse
import json
from pathlib import Path
import tempfile

from benchmarks.support import ROOT
from benchmarks.migration.migration_replay import digest, restore
from benchmarks.migration.migration_transport import host_call
from benchmarks.compatibility.xxhash.xxhash_handoff_grade import upstream_client
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, sha
from benchmarks.compatibility.xxhash.xxhash_trials import calibration_data, files, grade


def replay(binary, checkout):
    measured = ROOT / "docs/measurements/xxhash"
    control = calibration_data()["after"]
    starts = [json.loads(line) for line in (measured/"xxhash-clean-starts.jsonl").read_bytes().splitlines()]
    clean, = [s for s in starts if s["condition"]=="after"]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        project = root/"project"
        restore(measured/"xxhash-repair-sources", clean["previous_sha256"], project)
        (project/LIB).unlink()
        initial = files(project)
        if digest(initial)!=clean["clean_sha256"] or clean["previous_sha256"]!=control["input_sha256"]:
            raise ValueError("unexpected starting files")
        graph = project/"solution.spg.json"
        revision = json.loads(initial[graph.name])["revision"]
        plain, _ = host_call(binary, graph, "mcp", "verify", {})
        if len(plain["function_checks"])!=9 or sum(not c["passed"] for c in plain["function_checks"])!=4:
            raise ValueError("incorrect initial failure")
        args = {"reference":"passing.spg.json"}
        preview, query_cost = host_call(binary, graph, "mcp", "verify", args)
        action = preview["suggested_call"]
        checks = sorted(c["requirement"] for c in plain["function_checks"])
        if (preview["function_checks"]!=plain["function_checks"] or "suggested_call" in plain
                or preview["verified_candidate_requirements"]!=checks or files(project,initial)!=initial
                or action["tool"]!="apply" or action["arguments"].get("verify") is not True
                or action["arguments"]["revision"]!=revision):
            raise ValueError("invalid or mutating preview")
        receipt, commit_cost = host_call(binary, graph, "mcp", action["tool"], action["arguments"])
        if receipt["verified_requirements"]!=checks or receipt["revision"]!=revision+1:
            raise ValueError("commit omitted saved requirements")
        fixed = files(project,initial)
        healthy, _ = host_call(binary, graph, "mcp", "verify", args)
        if ("suggested_call" in healthy or files(project,initial)!=fixed or not all(c["passed"] for c in healthy["function_checks"])
                or [d["code"] for d in healthy["snapshot_diagnostics"]]!=["no_failing_function_example"]):
            raise ValueError("healthy state was modified or offered a repair")
        # The independent native grade uses its own disposable sources for the word substitution.
        client = upstream_client(checkout,root)
        native = grade("mizume",project,binary,client,initial)
        if any(native[k]!=control["observations"]["restored"][k] for k in ("ordinary","word_probe")):
            raise ValueError("external observations disagree")
        return {"binary_sha256":sha(binary),"input_sha256":digest(initial),"output_sha256":digest(fixed),
                "client_sha256":sha(client),"failed_requirements":[c["requirement"] for c in plain["function_checks"] if not c["passed"]],
                "snapshot_repair":preview["snapshot_repair"],"suggested_call":action,"receipt":receipt,
                "query_process":query_cost,"apply_process":commit_cost,"healthy_diagnostics":healthy["snapshot_diagnostics"],
                "ordinary":native["ordinary"],"word_probe":native["word_probe"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    parser.add_argument("--xxhash",required=True,type=Path)
    args = parser.parse_args()
    print(json.dumps(replay(args.binary.resolve(),args.xxhash.resolve()),indent=2))
