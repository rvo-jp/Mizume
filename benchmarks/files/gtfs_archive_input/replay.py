"""Compare bounded ZIP input to staging and running the regular GTFS comparison."""

from argparse import ArgumentParser
from collections import defaultdict
from contextlib import contextmanager
from hashlib import file_digest
import json
import os
from pathlib import Path
from resource import RUSAGE_CHILDREN, getrusage
from shutil import which
from statistics import median
from subprocess import PIPE, Popen, TimeoutExpired, check_output, run
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic_ns

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

from .archive_checks import MEMBER, check_atomic_copy, check_comparison


SOURCES = Path(__file__).resolve().parent
REFERENCE = "6789872cef84215fb2ea10bc5bc5f28f0a9812e2"
STOP_TIMES = "apps/gtfs-stop-times/stop-times.component.json"
PROOF = ROOT / "docs/measurements/gtfs/stop-time-diff/results.json"


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


@contextmanager
def capture_ir(folder, clang):
    executable = folder / "clang"
    executable.write_text(
        '#!/bin/sh\n'
        'for argument in "$@"; do\n'
        '    if [ "${argument##*/}" = program.ll ] && [ -f "$argument" ]; then\n'
        '        cp "$argument" "$MIZUME_CAPTURE_IR" || exit 1\n'
        '    fi\n'
        'done\n'
        'exec "$MIZUME_REAL_CLANG" "$@"\n'
    )
    executable.chmod(0o700)
    names = {"PATH": str(folder) + os.pathsep + os.environ["PATH"], "MIZUME_REAL_CLANG": str(clang),
             "MIZUME_CAPTURE_IR": str(folder / "captured.ll")}
    old = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    try:
        yield folder / "captured.ll"
    finally:
        for name, value in old.items():
            if value is None:
                del os.environ[name]
            else:
                os.environ[name] = value


def build(directory, compiler, include, generated_headers, libzip):
    clang = Path(which("clang")).resolve()
    source = directory / "gtfs-stop-times"
    source.mkdir()
    component = source / Path(STOP_TIMES).name
    component.write_bytes(check_output(["git", "show", f"{REFERENCE}:{STOP_TIMES}"], cwd=ROOT))
    output = directory / "control"
    output.mkdir()
    with capture_ir(directory, clang) as ir:
        receipt = publish_component(compiler, output / "graph.spg.json", component)
    assert len(receipt["verified_requirements"]) == 23

    runtime = directory / "file_runtime.c"
    run(["python3", SOURCES / "adapt_runtime.py", ROOT / "src/file_runtime.c", runtime], check=True)
    flags = ["-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
             "-I", SOURCES, "-I", include, "-I", generated_headers]
    runtime_object = directory / "file_runtime.o"
    run([clang, *flags, "-DMIZUME_BYTE_LIMIT=8388608", "-DMIZUME_HANDLE_SIGPIPE",
         "-c", runtime, "-o", runtime_object], check=True)
    direct = directory / "metered-zip-stop-times"
    run([clang, "-x", "ir", "-O2", "-Wno-override-module", ir, "-x", "none",
         runtime_object, libzip, "-lz", "-o", direct], check=True)
    extractor = directory / "metered-extract"
    run([clang, *flags, SOURCES / "extract.c", libzip, "-lz", "-o", extractor], check=True)
    ir_hash = digest(ir)
    mask_output = directory / "mask"
    mask_output.mkdir()
    with capture_ir(directory, clang) as mask_ir:
        mask_receipt = publish_component(compiler, mask_output / "graph.spg.json",
                                         ROOT / "apps/line-mask/mask.component.json")
    assert len(mask_receipt["verified_requirements"]) == 18
    mask = directory / "zip-line-mask"
    run([clang, "-x", "ir", "-O2", "-Wno-override-module", mask_ir, "-x", "none",
         runtime_object, libzip, "-lz", "-o", mask], check=True)
    return output / "gtfs-stop-times", direct, extractor, mask, ir_hash


def run_checked(command, *, stdout, expected=None):
    with TemporaryFile() as stderr:
        code, used = measured(command, stdout=stdout, stderr=stderr, timeout=30)
        stderr.seek(0)
        errors = stderr.read()
        if code != 0 or errors:
            raise ValueError((command, code, errors))
        if expected is not None:
            stdout.seek(0)
            assert json.load(stdout) == expected
    return dict(cpu_ms=1000 * (used["user_seconds"] + used["system_seconds"]),
                wall_ms=used["wall_ns"] / 1_000_000, max_child_rss_bytes=used["max_rss_bytes"])


def producer_and_compare(produce, compare):
    # Hold the report until both commands have completed successfully.
    with TemporaryFile() as diagnostics, Popen(produce, stdout=PIPE, stderr=diagnostics) as producer:
        try:
            report = run(compare, stdin=producer.stdout, capture_output=True, timeout=30)
        except BaseException:
            producer.kill()
            raise
        finally:
            producer.stdout.close()
        if report.returncode != 0 and producer.poll() is None:
            producer.kill()
        try:
            status = producer.wait(timeout=5)
        except TimeoutExpired:
            producer.kill()
            raise
        diagnostics.seek(0)
        return report, status, diagnostics.read()


def cpu_ms():
    usage = getrusage(RUSAGE_CHILDREN)
    return 1000 * (usage.ru_utime + usage.ru_stime)


def measure_stage(extractor, comparator, archives, expectations, *, hybrid, inspect, directory):
    with TemporaryDirectory(dir=directory) as staging:
        folder = Path(staging)
        paths = [folder / name for name in ("left.csv", "right.csv")]
        began = monotonic_ns()
        started_cpu = cpu_ms()
        for index in ([1] if hybrid else [0, 1]):
            with paths[index].open("xb") as stream:
                run_checked([extractor, archives[index], MEMBER], stdout=stream)
            assert paths[index].stat().st_size == expectations[index]["member_bytes"]
            if inspect:
                assert digest(paths[index]) == expectations[index]["member_sha256"]
        if hybrid:
            result, status, errors = producer_and_compare(
                [extractor, archives[0], MEMBER], [comparator, "--mode", "compare", "-", paths[1]],
            )
            assert result.returncode == status == 0 and not result.stderr and not errors
            assert json.loads(result.stdout) == expectations[2]
        else:
            with TemporaryFile() as output:
                run_checked([comparator, "--mode", "compare", *paths], stdout=output,
                            expected=expectations[2])
        return dict(cpu_ms=cpu_ms() - started_cpu, wall_ms=(monotonic_ns() - began) / 1_000_000,
                    staged_bytes=sum(path.stat().st_size for path in paths if path.exists()))


def measure_phase(archives, phase, programs, directory, rounds):
    raw, direct, extract, rust = programs
    expected = phase["counts"]
    retained = (phase["before"], phase["after"], expected)
    assert [digest(path) for path in archives] == [record["archive_sha256"] for record in retained[:2]]
    routes = (
        ("staged_mizume", lambda dry: measure_stage(
            extract, raw, archives, retained, hybrid=False, inspect=dry, directory=directory,
        )),
        ("hybrid_mizume", lambda dry: measure_stage(
            extract, raw, archives, retained, hybrid=True, inspect=dry, directory=directory,
        )),
        ("direct_mizume", ["/usr/bin/env", "MIZUME_EXPERIMENT_ARCHIVES=1", direct, "--mode", "compare"]),
        ("direct_rust", [rust]),
    )
    trials = defaultdict(list)
    for attempt in range(rounds + 1):
        start = attempt % len(routes)
        for label, route in routes[start:] + routes[:start]:
            if isinstance(route, list):
                with TemporaryFile() as report:
                    sample = run_checked([*route, *archives], stdout=report, expected=expected)
                sample["staged_bytes"] = 0
            else:
                sample = route(attempt == 0)
            if attempt:
                trials[label].append(sample)
    medians = {route: {key: median(entry[key] for entry in rows) for key in rows[0]}
               for route, rows in trials.items()}
    return dict(counts=expected, medians=medians, trials=trials)


def main():
    parser = ArgumentParser(description=__doc__)
    for field in ("before", "adjacent", "distant", "compiler", "rust", "include", "libzip-build"):
        parser.add_argument("--" + field, type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    if args.rounds <= 0:
        parser.error("--rounds must be positive")
    reference = json.loads(PROOF.read_bytes())["macos_arm64"]["phases"]
    with TemporaryDirectory(prefix="mizume-archive-inputs-") as scratch:
        directory = Path(scratch).resolve()
        built = args.libzip_build.resolve()
        raw, direct, extractor, mask, ir = build(directory, args.compiler.resolve(),
                                                args.include.resolve(), built, built / "lib/libzip.a")
        programs = raw, direct, extractor, args.rust.resolve()
        result = dict(ir_sha256=ir, artifacts={path.name: digest(path) for path in (*programs, mask)}, phases={})
        inputs = {label: [args.before.resolve(), getattr(args, label).resolve()]
                  for label in ("adjacent", "distant")}
        for label, archives in inputs.items():
            result["phases"][label] = measure_phase(archives, reference[label], programs,
                                                    directory, args.rounds)
        result["compressed_budget_checks"] = check_comparison(
            direct, inputs, {name: reference[name]["counts"] for name in inputs},
        )
        result["output_transaction_checks"] = check_atomic_copy(mask)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
