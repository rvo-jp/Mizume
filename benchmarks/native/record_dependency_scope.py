"""Measure whether unrelated record shapes invalidate native executable checks."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.migration.api_migration import GraphEdits


def verify_after_edit(binary, path, initial, next_id, count):
    path.write_bytes(initial)
    with Popen([binary, "session", path], cwd=path.parent, stdin=PIPE, stdout=PIPE, text=True) as kernel:
        def request(message):
            kernel.stdin.write(json.dumps(message) + "\n")
            kernel.stdin.flush()
            reply = json.loads(kernel.stdout.readline())
            assert reply["ok"], reply
            return reply["result"]

        call = {"op": "verify", "reuse": True}
        first = request(call)
        assert first["checks"][0]["passed"] and first["reused_executable_checks"] == 0, first
        addition = GraphEdits(revision=1, next_id=next_id)
        for index in range(count):
            field = addition.node("record_field", name="count", ty="size")
            addition.node("record_type", name=f"Draft{index}", fields=[field])
        for edit in addition.requests:
            request(edit)
        request({"op": "commit"})
        started = perf_counter()
        final = request(call)
        seconds = perf_counter() - started
        assert final["checks"] == first["checks"], final
        kernel.stdin.close()
        assert kernel.wait(timeout=10) == 0
        return dict(milliseconds=seconds * 1000, checks_reused=final["reused_executable_checks"])


def compare(baseline, current, path, repeats):
    source = GraphEdits()
    entry = source.function("entry", [], source.integer(6))
    source.requests.append(dict(op="set_entry", entry=entry))
    source.node("requirement", statement="The executable returns its approved result.",
                targets=[entry], exit_code=6, retained=True)
    source.commit(baseline, path)
    initial = path.read_bytes()
    compilers = {"whole_graph_layouts": baseline, "entry_layouts": current}
    result = []
    for count in (1, 200, 2000):
        trials = {name: [] for name in compilers}
        for repeat in range(repeats):
            order = tuple(compilers)
            for name in (order if repeat % 2 == 0 else order[::-1]):
                row = verify_after_edit(compilers[name], path, initial, source.next_id, count)
                assert row["checks_reused"] == int(name == "entry_layouts"), row
                trials[name].append(row)
        for name, samples in trials.items():
            result.append(dict(extra_records=count, compiler=name, samples=samples,
                               median_ms=median(row["milliseconds"] for row in samples)))
    return dict(platform=system(), machine=machine(), repetitions=repeats,
                tools={name: sha256(path.read_bytes()).hexdigest() for name, path in compilers.items()},
                measurements=result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--current", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-record-scope-") as folder:
        data = compare(args.baseline.resolve(), args.current.resolve(), Path(folder).resolve() / "app.spg.json",
                       args.repetitions)
        print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()
