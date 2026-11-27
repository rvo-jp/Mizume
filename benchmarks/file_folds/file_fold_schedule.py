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
from benchmarks.native.native_process import measured
from benchmarks.recovery.literal_repair_replay import call


FILE_LIMIT = 32 * 1024 * 1024
KERNEL_FILE_LIMIT = 8 * 1024 * 1024
BLOCK = 32 * 1024
POLYNOMIAL = 0xEDB88320 - 2**32


def crc_step(edit):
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
    return edit.node("function", name="crc_byte", params=[state, byte], returns="i32",
                     body=edit.node("block", statements=statements), result=edit.read(accumulator))


def file_checksum(edit, windows):
    step = crc_step(edit)
    incoming, outgoing = [edit.node("parameter", name=name, ty="path")
                          for name in ("file", "result")]
    initial = edit.integer(-1)
    folds = []
    for window in windows:
        state, byte = edit.parameters(["state", "byte"])
        update = edit.node("call", function=step, args=[edit.read(state), edit.read(byte)])
        initial = edit.node("fold_file", path=edit.read(incoming), initial=initial,
                            state=state, byte=byte, update=update, max_buffer_bytes=window)
        folds.append(initial)
    result = edit.binary("bit_xor", initial, edit.integer(-1))
    buffer = edit.node("byte_buffer", name="output")
    append = edit.node("append_i32", buffer=buffer, value=result)
    store = edit.node("save_bytes", buffer=buffer, path=edit.read(outgoing))
    entry = edit.node("function", name="checksum", params=[incoming, outgoing], returns="i32",
                      body=edit.node("block", statements=[buffer, append, store]), result=edit.integer(0))
    module = edit.node("module", name="commands", functions=[entry, step], exports=[entry])
    edit.requests.append(dict(op="set_entry", entry=entry))
    return dict(input=incoming, output=outgoing, entry=entry, step=step, module=module, folds=folds)


def seed(binary, graph):
    edit = GraphEdits()
    step = crc_step(edit)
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


def fixtures(work, file_limit):
    fixtures = {
        "empty": b"", "nul": b"\0", "reference": b"123456789",
        "one_before": (bytes(range(256)) * (BLOCK // 256))[:-1],
        "exact_block": bytes(range(256)) * (BLOCK // 256),
        "one_after": bytes(range(256)) * (BLOCK // 256) + b"r",
        "two_blocks": bytes(reversed(range(256))) * (2 * BLOCK // 256),
        "file_limit": bytes(range(256)) * (file_limit // 256),
    }
    cases = []
    for name, data in fixtures.items():
        path = work / name
        path.write_bytes(data)
        cases.append((path, 0, crc32(data)))
    oversize = work / "too_large"
    with oversize.open("wb") as output:
        output.truncate(file_limit + 1)
    cases.extend([(oversize, 65, None), (work / "absent", 74, None), (work, 74, None)])
    return cases


def limit_crc(cases):
    return next(result for path, _, result in cases if path.name == "file_limit")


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
    cases = fixtures(work, FILE_LIMIT)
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
                                              result=limit_crc(cases)))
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


def kernel_observe(image, fixture, output, *, status, expected):
    output.write_bytes(b"untouched")
    code, metrics = measured([image, fixture, output])
    assert code == status, (fixture.name, code, status)
    if status:
        assert output.read_bytes() == b"untouched"
    else:
        assert int(output.read_text()) & 0xffffffff == expected, fixture.name
    return metrics


def kernel_study(binary, work, repetitions, *, deployment=False):
    project = work / "fold.spg.json"
    edit = GraphEdits()
    program = file_checksum(edit, [KERNEL_FILE_LIMIT])
    fold, = program["folds"]
    edit.node("requirement", statement="Checksum of an empty input is zero", retained=True,
              targets=[program["entry"]], inputs=["input", "output"], exit_code=0,
              files=dict(setup=dict(input=""), expect=dict(output="0")))
    edit.commit(binary, project)
    saved = project.read_bytes()
    before = json.loads(saved)
    new_fold = dict(before["nodes"][str(fold)], max_buffer_bytes=BLOCK)
    variants = {"whole": KERNEL_FILE_LIMIT, "bounded": BLOCK}
    revision = before["revision"]
    for name, cap in variants.items():
        request = dict(revision=revision, output=name, edits=[])
        if deployment:
            request["max_fold_buffer_bytes"] = cap
        elif name == "bounded":
            request["edits"] = [dict(op="replace", id=fold, node=new_fold)]
        response, result = call(binary, project, "deliver", request)
        assert not response["isError"] and result["artifact"]["status"] == "published", result
        if deployment:
            assert result["max_fold_buffer_bytes"] == cap, result
        revision = result["revision"]
    after = json.loads(project.read_bytes())
    if deployment:
        assert project.read_bytes() == saved
    else:
        assert after["nodes"] == before["nodes"] | {str(fold): new_fold}
    cases = fixtures(work, KERNEL_FILE_LIMIT)
    output = work / "output"
    for name in variants:
        for path, status, expected in cases:
            kernel_observe(work / name, path, output, status=status, expected=expected)
    observations = {name: [] for name in variants}
    expected = limit_crc(cases)
    for iteration in range(repetitions):
        order = tuple(variants) if iteration % 2 == 0 else tuple(reversed(variants))
        for name in order:
            observations[name].append(kernel_observe(work / name, work / "file_limit", output,
                                                     status=0, expected=expected))
    summaries = {name: dict(buffer=variants[name], peak_rss_median=median(row["max_rss_bytes"] for row in rows),
                            wall_ns_median=median(row["wall_ns"] for row in rows))
                 for name, rows in observations.items()}
    return dict(environment=dict(system=system(), machine=machine()),
                mizume_sha256=sha256(binary.read_bytes()).hexdigest(), file_limit=KERNEL_FILE_LIMIT,
                revision=before["revision"], snapshot_unchanged=after == before,
                changed_node=None if deployment else fold,
                changed_field="max_fold_buffer_bytes" if deployment else "max_buffer_bytes",
                retained_native_examples=1, cases=len(cases), repetitions=repetitions,
                variants=summaries, observations=observations)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--kernel", action="store_true", help="measure native folds after changing their stored local cap")
    mode.add_argument("--deployment", action="store_true", help="measure native folds under two release caps")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fold-budget-") as directory:
        arguments = (args.binary.resolve(), Path(directory).resolve(), args.repetitions)
        result = kernel_study(*arguments, deployment=args.deployment) if args.kernel or args.deployment else study(*arguments)
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
