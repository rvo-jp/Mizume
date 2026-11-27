"""Compile one SPG fold under different input-buffer budgets and check native behavior."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from platform import machine, system
from statistics import median
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
from zlib import crc32

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import LINUX
from benchmarks.recovery.literal_repair_replay import call


FILE_LIMIT = 32 * 1024 * 1024
BLOCK = 32 * 1024
POLYNOMIAL = 0xEDB88320 - 2**32


def seed(binary, graph):
    edit = GraphEdits()
    state, byte = edit.parameters(["state", "byte"])
    xor = edit.binary("bit_xor", edit.read(state), edit.read(byte))
    accumulator = edit.node("let", name="crc", ty="i32", value=xor)
    statements = [accumulator]
    for bit in range(8):
        shifted = edit.binary("logical_shift_right", edit.read(accumulator), edit.integer(1))
        shifted = edit.node("let", name=f"shifted{bit}", ty="i32", value=shifted)
        doubled = edit.binary("multiply", edit.read(shifted), edit.integer(2))
        low = edit.binary("bit_xor", edit.read(accumulator), doubled)
        correction = edit.binary("multiply", low, edit.integer(POLYNOMIAL))
        merged = edit.binary("bit_xor", edit.read(shifted), correction)
        statements.extend([shifted, edit.node("set", binding=accumulator, value=merged)])
    step = edit.node("function", name="crc_byte", params=[state, byte], returns="i32",
                     body=edit.node("block", statements=statements), result=edit.read(accumulator))
    update, *_ = edit.byte_fold("crc_update", step)
    edit.node("module", name="fold", functions=[step, update], exports=[update])
    edit.node("c_export", symbol="crc_update", function=update,
              signature=dict(params=["u32", "const_u8_bytes"], returns="u32"))
    edit.commit(binary, graph)
    for artifact, name in (("c_header", "fold.h"), ("object", "fold.o")):
        response, details = call(binary, graph, "build", dict(artifact=artifact, output=name))
        assert not response["isError"], details


def choose(max_input_bytes, buffer_budget):
    if buffer_budget < 1:
        return None
    if buffer_budget >= max_input_bytes:
        return ("materialize", max(1, max_input_bytes))
    return ("stream", min(BLOCK, buffer_budget))


def compile_variant(work, name, file_limit, limit):
    mode, buffer = choose(file_limit, limit)
    assert buffer <= limit
    driver = Path(__file__).with_suffix(".c")
    subprocess.run(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", work,
                    f"-DINPUT_LIMIT={file_limit}u", f"-DBUFFER_BYTES={buffer}u", driver, work / "fold.o",
                    "-o", work / name], check=True, timeout=15)
    return dict(mode=mode, budget=limit, buffer=buffer)


def observe(executable, fixture, *, status, result=None):
    start = monotonic()
    process = subprocess.run([executable, fixture], capture_output=True, timeout=20)
    elapsed = monotonic() - start
    assert process.returncode == status, (fixture.name, process.returncode, process.stderr)
    if status:
        assert not process.stdout
        return None
    assert int(process.stdout) == result, (fixture.name, process.stdout, result)
    buffer, rss = map(int, process.stderr.split())
    if LINUX:
        rss *= 1024
    return dict(buffer=buffer, rss_bytes=rss, seconds=elapsed)


def study(binary, work, repetitions):
    graph = work / "fold.spg.json"
    seed(binary, graph)
    before = graph.read_bytes()
    variants = {
        "whole": compile_variant(work, "whole", FILE_LIMIT, FILE_LIMIT),
        "bounded": compile_variant(work, "bounded", FILE_LIMIT, BLOCK),
    }
    assert choose(FILE_LIMIT, 0) is None
    assert graph.read_bytes() == before
    fixtures = {
        "empty": b"", "nul": b"\0", "reference": b"123456789",
        "one_before": (bytes(range(256)) * (BLOCK // 256))[:-1],
        "exact_block": bytes(range(256)) * (BLOCK // 256),
        "one_after": bytes(range(256)) * (BLOCK // 256) + b"r",
        "two_blocks": bytes(reversed(range(256))) * (2 * BLOCK // 256),
        "file_limit": bytes(range(256)) * (FILE_LIMIT // 256),
    }
    cases = []
    for name, data in fixtures.items():
        path = work / name
        path.write_bytes(data)
        cases.append((path, 0, crc32(data)))
    oversize = work / "too_large"
    with oversize.open("wb") as output:
        output.truncate(FILE_LIMIT + 1)
    cases.extend([(oversize, 65, None), (work / "absent", 74, None), (work, 74, None)])
    for image, variant in variants.items():
        for path, status, result in cases:
            row = observe(work / image, path, status=status, result=result)
            if row:
                assert row["buffer"] == variant["buffer"]
    observations = {name: [] for name in variants}
    for iteration in range(repetitions):
        order = tuple(variants) if iteration % 2 == 0 else tuple(reversed(variants))
        for name in order:
            observations[name].append(observe(work / name, work / "file_limit", status=0,
                                              result=crc32(fixtures["file_limit"])))
    for name, series in observations.items():
        variants[name]["peak_rss_median"] = median(row["rss_bytes"] for row in series)
        variants[name]["seconds_median"] = median(row["seconds"] for row in series)
    assert graph.read_bytes() == before
    return dict(
        environment=dict(system=system(), machine=machine(),
                         clang=subprocess.check_output(["clang", "--version"], text=True).splitlines()[0]),
        file_limit=FILE_LIMIT, mizume_sha256=sha256(binary.read_bytes()).hexdigest(),
        spg_sha256=sha256(before).hexdigest(), fold_object_sha256=sha256((work / "fold.o").read_bytes()).hexdigest(),
        cases=[dict(input=path.name if path != work else "directory", status=status, crc32=result)
               for path, status, result in cases],
        repetitions=repetitions, variants=variants, observations=observations, zero_buffer="no_candidate",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fold-budget-") as directory:
        print(json.dumps(study(args.binary.resolve(), Path(directory).resolve(), args.repetitions), indent=2))


if __name__ == "__main__":
    main()
