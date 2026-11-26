"""Compare isolated native checks with same-session reuse on the histogram CLI."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
import shutil
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT, submit
from benchmarks.recovery.draft_recovery import exchange, histogram_edits
from benchmarks.files.file_cli import Case, grade, OUTPUT_BEFORE
from benchmarks.files.histogram import FILENAMES, expected, workload
from benchmarks.recovery.literal_repair_replay import call

REPETITIONS = 5


def fixture(contents):
    if contents is None:
        return None
    if contents and contents.count(contents[:1]) == len(contents):
        return dict(byte=contents[0], count=len(contents))
    return list(contents)


def criterion(entry, case, outcome):
    source, destination = FILENAMES
    status, output = outcome
    setup = {}
    if case.data is not None:
        setup[source] = fixture(case.data)
    if case.destination == "existing":
        setup[destination] = fixture(OUTPUT_BEFORE)
    return dict(kind="requirement", statement=f"Native case {case.name}", targets=[entry],
                inputs=list(FILENAMES if case.arguments is None else case.arguments), exit_code=status,
                files=dict(setup=setup, expect={source:fixture(case.data), destination:fixture(output)}),
                retained=True)


def apply_request(revision, requirements):
    return dict(revision=revision, verify=True, edits=[dict(op="insert", node=node) for node in requirements])


def experiment(binary, directory):
    seed, program, _, _ = histogram_edits()
    original = directory/"solution.spg.json"
    submit(binary, original, [*seed, dict(op="begin", revision=1), *program, dict(op="commit")])
    state = json.loads(original.read_bytes())
    native_cases = [criterion(state["entry"], case, outcome) for case, outcome in workload("initial")
                    if case.destination != "directory" and not case.measured]
    response, receipt = call(binary, original, "apply", apply_request(state["revision"], native_cases))
    if response["isError"]:
        raise ValueError(receipt)
    native_count = len(receipt["verified_requirements"])
    single = Case("handoff_probe", bytes([17, 17, 9]))
    new = criterion(state["entry"], single, single.outcome(expected(single.data,"initial")))
    amendment = dict(kind="requirement", statement="Retain the audited run after handoff", targets=[state["entry"]])
    edit = apply_request(receipt["revision"], [new, amendment])
    observed = []
    final_graph = None
    observed_report = None
    for repetition in range(REPETITIONS):
        modes = (False,True) if repetition % 2 == 0 else (True,False)
        for reuse in modes:
            folder = directory/f"run-{repetition}-{reuse}"
            folder.mkdir()
            project = Path(shutil.copyfile(original,folder/original.name))
            calls = [("verify",{}),("apply",dict(edit,reuse=reuse)),("verify",dict(reuse=reuse))]
            wire, events, bodies = exchange(binary, project, calls)
            if any(event["result"]["isError"] for event in events):
                raise ValueError(bodies)
            counts = [body.pop("reused_executable_checks",0) for body in bodies]
            if any(body.pop("reused_function_checks",0) for body in bodies):
                raise ValueError("this fixture does not involve executable library examples")
            if counts != ([0,native_count,native_count+1] if reuse else [0,0,0]):
                raise ValueError(counts)
            if not all(check["passed"] for phase in (bodies[0],bodies[-1]) for check in phase["checks"]):
                raise ValueError(bodies)
            if final_graph is None:
                final_graph, observed_report = project.read_bytes(), bodies
            if project.read_bytes()!=final_graph or bodies!=observed_report:
                raise ValueError("the verified program or verification report drifted between modes")
            observed.append(dict(reuse=reuse, repetition=repetition+1, reused_checks=counts, **wire))
    native = directory/"audited.spg.json"
    native.write_bytes(final_graph)
    response, artifact = call(binary,native,"build",dict(output="histogram"))
    if response["isError"]:
        raise ValueError(artifact)
    rows = grade(directory/"histogram",directory,workload("initial"),FILENAMES,0)
    if not rows["passed"]:
        raise ValueError(rows)
    return dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(),checks_before_edit=native_count,
                checks_after_edit=native_count+1, external_cases=len(rows["cases"]),
                final_snapshot_sha256=sha256(final_graph).hexdigest(),
                median_seconds={"reuse" if enabled else "fresh": median(
                    run["seconds"] for run in observed if run["reuse"]==enabled) for enabled in (False,True)},
                observations=observed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary",type=Path,default=ROOT/"target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory() as temp:
        record = experiment(args.binary.resolve(),Path(temp))
    print(json.dumps(record,indent=2))


if __name__=="__main__":
    main()
