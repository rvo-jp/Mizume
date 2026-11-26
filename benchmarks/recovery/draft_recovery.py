"""Replay two faults in the real histogram construction batch through MCP."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT, submit
from benchmarks.agents.compare import run
from benchmarks.files.file_cli import case_passed, exercise
from benchmarks.files.histogram import FILENAMES, workload
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_transport import rpc_requests


def exchange(binary, project, calls):
    request = rpc_requests(calls)
    code, output, error, seconds = run([binary,"mcp",project], project.parent, 35, request.decode())
    events = [json.loads(line) for line in output.splitlines()]
    if code or [row.get("id") for row in events] != list(range(1, len(calls) + 2)):
        raise ValueError((error[-500:], events))
    results = []
    for row in events[1:]:
        content, = row["result"]["content"]
        results.append(json.loads(content["text"]))
    wire = dict(request_bytes=len(request), response_bytes=len(output.encode()), seconds=seconds)
    return wire, events[1:], results


def histogram_edits():
    trace = [json.loads(line) for line in (ROOT/"examples/histogram.jsonl").read_text().splitlines()]
    first = next(i for i, row in enumerate(trace) if row["op"] == "commit")
    next_commit = next(i for i in range(first+1,len(trace)) if trace[i]["op"] == "commit")
    seed, program = trace[:first+1], trace[first+2:next_commit]
    after_seed = 1 + sum(row["op"] == "insert" for row in seed)
    positions = {}
    for index, row in enumerate(program):
        if row["op"] == "insert":
            positions[after_seed] = index
            after_seed += 1
    nodes = {id:program[index]["node"] for id,index in positions.items()}
    path = next(node["source"] for node in nodes.values() if node["kind"] == "byte_buffer" and "source" in node)
    tab, = [node["value"] for node in nodes.values() if node["kind"] == "append_byte"
            and nodes[node["value"]] == dict(kind="i32",value=9)]
    return seed, program, positions, [("type",path,0,"type_mismatch"),("native",tab,32,"acceptance_failed")]


def experiment(binary, work):
    seed, program, positions, cases = histogram_edits()
    assembled = {}
    for label,id,wrong,code in cases:
        at = positions[id]
        correction = dict(op="replace", id=id, node=program[at]["node"])
        bad = program.copy()
        bad[at] = dict(op="insert",node=dict(kind="i32",value=wrong))
        for keep in (False,True):
            folder = work/f"{label}-{keep}"
            folder.mkdir()
            project = folder/"solution.spg.json"
            submit(binary, project, seed)
            first = dict(revision=1,verify=True,edits=bad)
            retry = dict(revision=1,verify=True,edits=program)
            if keep:
                first["draft"] = "keep"
                retry = dict(revision=1, draft="resume", edits=[correction])
            state, events, bodies = exchange(binary,project,[("apply",first),("overview",{}),("apply",retry)])
            failure, unchanged, receipt = bodies
            if not events[0]["result"]["isError"] or events[2]["result"]["isError"] or unchanged["revision"] != 1:
                raise ValueError((failure,unchanged,receipt))
            diag = failure["diagnostics"][0]
            if (diag["code"]!=code or len(receipt["verified_requirements"])!=3
                    or ("draft" in diag)!=keep or (keep and diag["draft"]["applied_edits"]!=len(program))):
                raise ValueError((diag,receipt))
            compiled = project.read_bytes()
            assembled.setdefault(label, compiled)
            if compiled != assembled[label]:
                raise ValueError("retrying only the changed node must yield the same confirmed program")
            yield dict(kind="transport",failure=label,method="resume" if keep else "resend",
                       initial_edits=len(program),retry_edits=len(retry["edits"]),revision_after_failure=unchanged["revision"],
                       verified=len(receipt["verified_requirements"]),snapshot_sha256=sha256(compiled).hexdigest(),
                       **state)
    snapshot = work/"native"
    snapshot.mkdir()
    path = snapshot/"solution.spg.json"
    path.write_bytes(assembled["type"])
    if path.read_bytes() != assembled["native"]:
        raise ValueError("the two repairs must reach the same native program")
    reply, body = call(binary,path,"build",{"output":"checked"})
    if reply["isError"]:
        raise ValueError(body)
    passed = []
    for index, (case, oracle) in enumerate(workload("initial")):
        directory = work/f"grade-{index}"
        directory.mkdir()
        row, _ = exercise(snapshot/"checked",directory,case,oracle,FILENAMES)
        if not case_passed(row):
            raise ValueError((case.name,row))
        passed.append(case.name)
    yield dict(kind="independent_cli", cases=passed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory() as temp:
        print(json.dumps(dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),
                              results=list(experiment(binary,Path(temp)))), indent=2))


if __name__ == "__main__":
    main()
