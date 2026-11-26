"""Replay the caller exception on accepted uniform migrations and check the exact submitted sources."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, ROOT, grade
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.migration.migration_report import summarize

REPORT = ROOT / "docs/measurements/migration-comparison-codex-1186fc8.jsonl"


def replay(binary):
    data = REPORT.read_bytes()
    head, *rows = map(json.loads, data.splitlines())
    config = head["config"]
    summary = summarize(config, rows)
    if (config["callers"], config["unrelated"], summary["summary"]["mizume"]["completed"]) != (200,200,5):
        raise ValueError("expected the five accepted large internal migration pairs")
    yield {"report_sha256":hashlib.sha256(data).hexdigest(),"binary_sha256":hashlib.sha256(binary.read_bytes()).hexdigest()}
    for row in rows:
        if row["arm"] != "mizume" or row["phase"] != "exception":
            continue
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            restore(REPORT.parent / "migration-sources", row["input_sha256"], project)
            graph = project / ARTIFACTS["mizume"]
            before = json.loads(graph.read_bytes())
            edit = {"op":"change_call_argument","caller":"route_0199","callee":"fee","parameter":"delta","from":3,"to":-2}
            result, receipt = call(binary, graph, "apply", {"revision":before["revision"],"edits":[edit]})
            after = json.loads(graph.read_bytes())
            updated = [key for key, node in before["nodes"].items() if after["nodes"].get(key) != node]
            if result["isError"] or len(updated) != 1 or len(receipt["refactorings"]) != 1:
                raise ValueError("expected one targeted argument change")
            changed, = updated
            if (before["nodes"][changed] != {"kind":"i32","value":3} or
                    after != {**before, "revision":before["revision"]+1,
                              "nodes":{**before["nodes"], changed:{"kind":"i32","value":-2}}}):
                raise ValueError("unexpected structural change")
            key = digest(sources(project, "mizume"))
            if key != row["output_sha256"]:
                raise ValueError("submitted exception graph and automatic edit differ")
            observed = grade("mizume", project, binary, 200, 200, "exception")
            if observed != row["checks"] or not all(all(v) for v in observed.values()):
                raise ValueError("native client observations differ")
            yield {"repetition":row["repetition"], "input_sha256":row["input_sha256"], "output_sha256":key,
                   "edit":edit,"receipt":receipt["refactorings"][0],"changed_node":int(changed),"checks":observed}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    for record in replay(parser.parse_args().binary.resolve()):
        print(json.dumps(record), flush=True)
