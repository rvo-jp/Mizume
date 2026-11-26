"""Exercise a retained input byte limit without editing the histogram implementation."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT
from benchmarks.files.file_cli import case_passed, exercise
from benchmarks.files.histogram import FILENAMES, expected, workload
from benchmarks.files.histogram_file_paths import fixture
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.native.native_process import measured

LIMIT = 1024 * 1024
LARGE = 6 * LIMIT
REPETITIONS = 9


def prepare(binary, directory, capped):
    graph = directory/"candidate.spg.json"
    entry,source,_ = fixture(graph)
    before = json.loads(graph.read_bytes())
    if capped:
        rule = dict(kind="requirement",statement="Permit at most one MiB for all reads of the input role",
                    targets=[entry],retained=True,file_read_limits=[dict(parameter=source,max_bytes=LIMIT)])
        reply, report = call(binary,graph,"apply",dict(revision=before["revision"],verify=True,
                                                      edits=[dict(op="insert",node=rule)]))
        if reply["isError"] or len(report["verified_requirements"])!=9:
            raise ValueError(report)
        after = json.loads(graph.read_bytes())
        if any(after["nodes"][key] != node for key,node in before["nodes"].items()):
            raise ValueError("adding the runtime policy should leave the implementation intact")
    reply, report = call(binary,graph,"build",dict(output="histogram"))
    if reply["isError"]:
        raise ValueError(report)
    return graph


def grade(binary, directory):
    directory.mkdir()
    reported = []
    for index, (case, oracle) in enumerate(workload("change")):
        folder = directory / str(index)
        folder.mkdir()
        report, _ = exercise(binary,folder,case,oracle,FILENAMES)
        if not case_passed(report):
            raise ValueError((case.name,report))
        reported.append(case.name)
    return reported


def loosen(binary, path, capped):
    before = path.read_bytes()
    state = json.loads(before)
    policy, = [node for node in state["nodes"].values()
               if node["kind"]=="function" and node["name"]=="maximum_input_bytes"]
    id = policy["result"]
    if state["nodes"][str(id)]!=dict(kind="i32",value=LIMIT):
        raise ValueError("wrong archived input-size check")
    edit = dict(op="replace",id=id,node=dict(kind="i32",value=8*LIMIT))
    reply, report = call(binary,path,"apply",dict(revision=state["revision"],verify=True,edits=[edit]))
    if capped:
        if reply["isError"] or len(report["verified_requirements"])!=9:
            raise ValueError("the runtime contract did not enforce its original limit")
        return dict(committed=True,verified=len(report["verified_requirements"]))
    if not reply["isError"] or path.read_bytes()!=before:
        raise ValueError("loosening the only limit should fail the stored native check")
    diagnostic, = report["diagnostics"]
    if diagnostic["code"]!="acceptance_failed" or diagnostic["acceptance"]["actual"].get("code")!=0:
        raise ValueError(diagnostic)
    return dict(committed=False,diagnostic=diagnostic)


def results(binary, work):
    programs = {arm:prepare(binary,work/arm,arm=="bounded") for arm in ("original","bounded")}
    checked = {arm:grade(path.parent/"histogram",work/("grade-"+arm)) for arm,path in programs.items()}
    measurements = []
    for size in (LIMIT,LARGE):
        data = b"\x80"*size
        source = work/"input.bin"
        source.write_bytes(data)
        report = work/"counts.tsv"
        correct = b"previous" if size>LIMIT else expected(data,"change")
        for repetition in range(REPETITIONS):
            order = tuple(programs) if repetition%2==0 else tuple(reversed(programs))
            for arm in order:
                report.write_bytes(b"previous")
                binary_path = programs[arm].parent/"histogram"
                exit_code, row = measured([binary_path,source,report])
                if exit_code!=(65 if size>LIMIT else 0) or report.read_bytes()!=correct:
                    raise ValueError((arm,size,exit_code))
                measurements.append(dict(arm=arm,bytes=size,attempt=repetition+1,exit=exit_code,**row))
        if source.read_bytes()!=data:
            raise ValueError("the input changed during the paired measurements")
    medians = {}
    for arm in programs:
        medians[arm] = {}
        for size in (LIMIT,LARGE):
            rows = [r for r in measurements if r["arm"]==arm and r["bytes"]==size]
            medians[arm][str(size)] = {metric:median(row[metric] for row in rows)
                                      for metric in ("wall_ns","max_rss_bytes")}
    mutation = {arm:loosen(binary,path,arm=="bounded") for arm,path in programs.items()}
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),repetitions=REPETITIONS,
                independent_cli=checked,medians=medians,mutation=mutation,measurements=measurements)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        print(json.dumps(results(args.binary.resolve(),Path(directory)),indent=2))


if __name__=="__main__":
    main()
