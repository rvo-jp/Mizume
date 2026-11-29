"""Measure the cost of deferring repeated saves against one explicit final save."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
from statistics import median
from subprocess import DEVNULL, Popen
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.support import GraphEdits, call

CAPTURE = 2 * 1024 * 1024


def fixture(binary, project, mode):
    path = project / f"{mode}.spg.json"
    g = GraphEdits()
    src, dst = [g.node("parameter", name=name, ty="path") for name in ("source", "destination")]
    repeats, = g.parameters(("repeat",))
    content = g.node("byte_buffer", name="content", source=g.read(src))
    count = g.node("let", name="count", ty="i32", value=g.integer(0))

    def save():
        return g.node("save_bytes", buffer=content, path=g.read(dst))

    progress = g.node("set", binding=count, value=g.binary("add", g.read(count), g.integer(1)))
    extra = g.node("append_byte", buffer=content, value=g.integer(ord("x")))
    steps = [extra, progress]
    if mode != "explicit_final":
        steps.append(save())
    loop = g.node("while", condition=g.binary("less_than", g.read(count), g.read(repeats)),
                  body=g.node("block", statements=steps))
    statements = [content, count, loop]
    if mode == "explicit_final":
        statements.append(save())
    body = g.node("block", statements=statements)
    entry = g.node("function", name="produce", params=[src, dst, repeats],
                   returns="i32", body=body, result=g.integer(0))
    g.requests.append(dict(op="set_entry", entry=entry))
    g.node("requirement", retained=True, statement="Each iteration extends the result", targets=[entry],
           inputs=["input", "output", 2], exit_code=0,
           files=dict(setup={"input": "A"}, expect={"output": "Axx"}))
    if mode == "deferred":
        g.node("requirement", retained=True, statement="Publish at successful completion",
               targets=[entry], publish_output_on_success=dst)
    g.commit(binary, path)
    response, body = call(binary, path, "deliver", dict(revision=1, edits=[], output=mode))
    assert not response["isError"], body
    return project / mode


def execute(program, root, repeats, expected):
    output = root / "output"
    output.write_bytes(b"prior")
    start = perf_counter()
    with Popen([program, root / "input", output, str(repeats)], cwd=root,
               stdout=DEVNULL, stderr=DEVNULL) as process:
        _, status, usage = os.wait4(process.pid, 0)
        process.returncode = os.waitstatus_to_exitcode(status)
    elapsed = perf_counter() - start
    if process.returncode:
        raise RuntimeError(f"{program.name} returned {process.returncode}")
    peak = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
    assert sha256(output.read_bytes()).digest() == expected
    return dict(milliseconds=elapsed * 1000, cpu_milliseconds=(usage.ru_utime + usage.ru_stime) * 1000, peak_resident_bytes=peak)


def study(binary, optimized, rounds, repeats):
    with TemporaryDirectory(prefix="prepared-output-cost-") as temporary:
        root = Path(temporary)
        contents = bytes(range(256)) * (CAPTURE // 256)
        (root / "input").write_bytes(contents)
        variants = ("immediate", "deferred", "explicit_final")
        executables = {name: fixture(binary, root, name) for name in variants}
        if optimized is not None:
            candidate = root / "candidate"
            candidate.mkdir()
            executables["deferred_reuse"] = fixture(optimized, candidate, "deferred")
        rand = Random(0)
        data = {}
        for count in repeats:
            expected = sha256(contents + b"x" * count).digest()
            values = {name: [] for name in executables}
            for program in executables.values():
                execute(program, root, count, expected)
            for _ in range(rounds):
                order = list(executables)
                rand.shuffle(order)
                for name in order:
                    values[name].append(execute(executables[name], root, count, expected))
            data[str(count)] = {name: dict(
                median_milliseconds=median(row["milliseconds"] for row in runs),
                median_cpu_milliseconds=median(row["cpu_milliseconds"] for row in runs),
                median_peak_resident_bytes=median(row["peak_resident_bytes"] for row in runs),
                trials=runs) for name, runs in values.items()}
        return dict(input_bytes=CAPTURE, repetitions=rounds, comparisons=data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("--optimized", type=Path)
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--saves", type=int, nargs="+", default=[1, 24])
    args = parser.parse_args()
    if args.rounds < 1 or any(not 1 <= count <= 32 for count in args.saves):
        parser.error("choose one or more rounds and 1 to 32 saves")
    optimized = None if args.optimized is None else args.optimized.resolve()
    print(json.dumps(study(args.mizume.resolve(), optimized, args.rounds, args.saves), indent=2))


if __name__ == "__main__":
    main()
