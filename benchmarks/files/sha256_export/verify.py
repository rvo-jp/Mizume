"""Validate checked one-pass publication with the actual preview attachments."""

from argparse import ArgumentParser
from hashlib import file_digest
import json
from pathlib import Path
from statistics import median
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT

COMPONENT = ROOT / "apps/sha256-export/export.component.json"
OLD = b"previous destination\n"


def digest(path):
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def approved(directory):
    manifest = directory / "SHA256SUMS"
    results = {}
    for line in manifest.read_text(encoding="ascii").splitlines():
        expected, name = line.split("  ")
        assert Path(name).name == name and name not in results and len(expected) == 64
        path = directory / name
        assert digest(path) == expected
        results[name] = (path, expected)
    assert len(results) == 2
    return results


def observed(process, status, errors=b""):
    assert (process.returncode, process.stdout, process.stderr) == (status, b"", errors), process


def cases(tool, scratch, assets):
    protocols = {}
    files = list(assets.values())
    for file, expected in files:
        prefix = scratch / file.name
        prefix.mkdir()
        target = prefix / "output"
        payload = file.read_bytes()
        for channel in ("file", "stdin"):
            target.write_bytes(OLD)
            result = run([tool, file if channel == "file" else "-", target, expected],
                         input=payload if channel == "stdin" else None, capture_output=True, timeout=15)
            observed(result, 0)
            assert target.read_bytes() == payload
        protocols[file.name] = dict(bytes=file.stat().st_size, sha256=expected, named_and_stdin_exact=True)

    held = scratch / "held"
    held.mkdir()
    target = held / "output"
    target.write_bytes(OLD)
    (example, expected), (other, _) = files
    full = example.read_bytes()
    before = monotonic()
    with Popen([tool, "-", target, expected], stdin=PIPE, stdout=PIPE, stderr=PIPE) as task:
        task.stdin.write(full)
        task.stdin.flush()
        sleep(0.1)
        assert task.poll() is None and target.read_bytes() == OLD
        out, err = task.communicate(timeout=10)
    assert (task.returncode, out, err) == (0, b"", b"")
    assert target.read_bytes() == full
    held_seconds = monotonic() - before

    target.write_bytes(OLD)
    wrong = run([tool, other, target, expected], capture_output=True, timeout=15)
    observed(wrong, 65, b'{"error":"sha256_mismatch"}\n')
    assert target.read_bytes() == OLD
    assert set(x.name for x in held.iterdir()) == {"output"}

    alias = held / "alias"
    alias.write_bytes(full)
    same = run([tool, alias, alias, expected], capture_output=True, timeout=15)
    observed(same, 0)
    assert alias.read_bytes() == full

    directory = held / "not-a-file"
    directory.mkdir()
    (directory / "marker").write_bytes(OLD)
    refused = run([tool, example, directory, expected], capture_output=True, timeout=15)
    observed(refused, 74)
    assert (directory / "marker").read_bytes() == OLD
    assert set(x.name for x in held.iterdir()) == {"output", "alias", "not-a-file"}

    return dict(official_attachments=protocols, held_while_stdin_open=held_seconds,
                intact_wrong_file_keeps_prior=True, input_equals_output=True,
                cannot_replace_directory_keeps_prior=True)


def timings(engines, scratch, assets, repeats):
    results = {}
    for label, (source, expected) in assets.items():
        runs = {name: [] for name in engines}
        destination = scratch / "output"
        for index in range(repeats + 1):
            names = list(engines)
            offset = index % len(names)
            for name in names[offset:] + names[:offset]:
                destination.write_bytes(OLD)
                status, metrics = measured([engines[name], source, destination, expected])
                assert status == 0 and digest(destination) == expected, (name, status, source)
                if index:
                    runs[name].append(metrics)
        results[label] = {
            name: {
                "cpu_ms": median(t["user_seconds"] + t["system_seconds"] for t in items) * 1000,
                "wall_ms": median(t["wall_ns"] for t in items) / 1_000_000,
                "max_rss_bytes": median(t["max_rss_bytes"] for t in items),
                "runs": items,
            }
            for name, items in runs.items()
        }
    return results


def verify(compiler, release, rust, repeats):
    with TemporaryDirectory(prefix="mizume-approved-sha-copy-") as tmp:
        scratch = Path(tmp).resolve()
        assets = approved(release)
        graph = scratch / "release.spg.json"
        receipt = publish_component(compiler, graph, COMPONENT)
        mizume = scratch / "sha256-export"
        result = {
            "compiler_binary_sha256": digest(compiler), "graph_sha256": digest(graph),
            "mizume_executable_sha256": digest(mizume),
            "retained_examples": len(receipt["verified_requirements"]),
        }
        if rust is not None:
            result["rust_executable_sha256"] = digest(rust)
        engines = {"mizume": mizume} if rust is None else {"mizume": mizume, "rust_sha2": rust}
        result["cases"] = {}
        for name, tool in engines.items():
            work = scratch / name
            work.mkdir()
            result["cases"][name] = cases(tool, work, assets)
        if repeats:
            result["repeat"] = repeats
            result["performance"] = timings(engines, scratch, assets, repeats)
        return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("release", type=Path)
    parser.add_argument("--rust", type=Path)
    parser.add_argument("--repeat", type=int, default=0)
    args = parser.parse_args()
    if args.repeat < 0:
        parser.error("repeat cannot be negative")
    print(json.dumps(verify(args.compiler.resolve(), args.release.resolve(),
                            args.rust.resolve() if args.rust else None, args.repeat), indent=2))


if __name__ == "__main__":
    main()
