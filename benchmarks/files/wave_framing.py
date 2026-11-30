"""Verify and compare byte, fixed-window and requested WAVE parsing."""

from argparse import ArgumentParser
from contextlib import ExitStack
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from subprocess import PIPE, Popen, check_output
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import check, digest
from benchmarks.files.wave_layout import controls, reference
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT, observe_stop_before_eof


COMPONENT = ROOT / "apps/wav-layout/wave.component.json"


def deliver(compiler, root, name, source, window=None):
    directory = root / name
    app = directory / "source/wav-layout"
    app.mkdir(parents=True)
    spec = app / COMPONENT.name
    spec.write_bytes(source)
    receipt = publish_component(compiler, directory / "wave.spg.json", spec)
    if window is not None:
        from benchmarks.support import call
        output = directory / "narrow"
        reply, result = call(compiler, directory / "wave.spg.json", "deliver", dict(
            revision=receipt["revision"], edits=[], output=output.name, max_fold_buffer_bytes=window))
        if reply["isError"]:
            raise ValueError(result)
    else:
        output = directory / "wav-layout"
    return output, len(receipt["verified_requirements"])


def native_trials(programs, path, expected, rounds, pipe):
    names = list(programs)
    rows = []
    for round in range(rounds + 1):
        start = round % len(names)
        for name in names[start:] + names[:start]:
            with ExitStack() as context:
                stdout = context.enter_context(TemporaryFile())
                stderr = context.enter_context(TemporaryFile())
                command = [*programs[name], "-" if pipe else path]
                options = dict(stdout=stdout, stderr=stderr, timeout=45)
                if pipe:
                    producer = context.enter_context(Popen(["cat", path], stdout=PIPE))
                    options["stdin"] = producer.stdout
                try:
                    status, usage = measured(command, **options)
                    stdout.seek(0)
                    stderr.seek(0)
                    assert status == 0 and not stderr.read() and json.load(stdout) == expected, (name, path)
                    if pipe:
                        assert producer.wait(timeout=8) == 0
                finally:
                    if pipe and producer.poll() is None:
                        producer.kill()
            if round:
                rows.append(dict(round=round, program=name,
                                 cpu_seconds=usage["user_seconds"] + usage["system_seconds"],
                                 wall_seconds=usage["wall_ns"] / 1e9, rss_bytes=usage["max_rss_bytes"]))
    medians = {name: {field: median(row[field] for row in rows if row["program"] == name)
                      for field in ("cpu_seconds", "wall_seconds", "rss_bytes")} for name in names}
    return dict(medians=medians, trials=rows)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--rust", required=True, type=Path)
    parser.add_argument("--byte-revision", required=True)
    parser.add_argument("--fixed-revision", required=True)
    parser.add_argument("--suite", required=True, type=Path)
    parser.add_argument("--input", nargs=2, action="append", metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--rounds", default=9, type=int)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")

    def component_at(revision):
        filename = COMPONENT.relative_to(ROOT)
        return check_output(["git", "show", f"{revision}:{filename}"], cwd=ROOT)

    variants = {
        "mizume_byte": component_at(args.byte_revision),
        "mizume_fixed": component_at(args.fixed_revision),
        "mizume_request": COMPONENT.read_bytes(),
    }
    with TemporaryDirectory(prefix="mizume-wave-framing-") as temporary:
        root = Path(temporary).resolve()
        compiler = args.binary.resolve(strict=True)
        rust = args.rust.resolve(strict=True)
        builds = {name: deliver(compiler, root, name, source) for name, source in variants.items()}
        narrow, _ = deliver(compiler, root, "seven_byte_windows", variants["mizume_request"], 7)
        readers = {name: [program] for name, (program, _) in builds.items()}
        readers["rust_stream"] = [rust]
        seek = [rust, "--seek"]
        case = root / "controlled.wav"
        for raw in controls().values():
            case.write_bytes(raw)
            expected = reference(BytesIO(raw))
            for command in [*readers.values(), [narrow]]:
                check(command[0], case, expected)
                check(command[0], "-", expected, input=raw)
            check(seek[0], case, expected, arguments=seek[1:])
        trailing = controls()["after_riff"]
        for program in [readers["mizume_byte"][0], readers["mizume_request"][0], narrow, rust]:
            before_eof = observe_stop_before_eof([program, "-"], trailing, timeout=8)
            assert before_eof.returncode == 65 and not before_eof.stdout
            assert json.loads(before_eof.stderr) == {"error": "trailing_bytes"}

        inputs = {}
        suite = sorted(args.suite.glob("pluck-pcm*.wav"))
        if len(suite) != 5:
            parser.error("expected the four basic PCM fixtures and one extensible PCM fixture")
        for path in suite:
            with path.open("rb") as file:
                expected = reference(file)
            observed = {**expected[1], "exit_status": expected[0]}
            for command in [*readers.values(), [narrow], seek]:
                check(command[0], path, expected, arguments=command[1:])
            inputs[path.name] = dict(bytes=path.stat().st_size, sha256=digest(path), **observed)

        for filename, proof in args.input:
            path = Path(filename).resolve(strict=True)
            if digest(path) != proof:
                parser.error(f"{path.name} does not match its approved SHA-256")
            with path.open("rb") as file:
                expected = reference(file)
            assert expected[0] == 0, expected
            for command in readers.values():
                check(command[0], path, expected)
                with path.open("rb") as file:
                    check(command[0], "-", expected, stdin=file)
            check(seek[0], path, expected, arguments=seek[1:])
            results = dict(bytes=path.stat().st_size, sha256=proof, **expected[1])
            if not args.check_only:
                named = dict(readers, rust_seek=seek)
                results["named"] = native_trials(named, path, expected[1], args.rounds, pipe=False)
                results["pipe"] = native_trials(readers, path, expected[1], args.rounds, pipe=True)
            inputs[path.name] = results
        summary = dict(
            compiler_sha256=digest(compiler), controls=list(controls()),
            spg_nodes={name: len(json.loads(source)["nodes"]) for name, source in variants.items()},
            owned_state={name: len(next(node["fields"] for node in json.loads(source)["nodes"].values()
                                       if node["kind"] == "record_type" and node["name"] == "wav_scan"))
                         for name, source in variants.items()},
            executable_sha256={name: digest(command[0]) for name, command in readers.items()},
            native_cases={name: cases for name, (_, cases) in builds.items()}, inputs=inputs,
        )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
