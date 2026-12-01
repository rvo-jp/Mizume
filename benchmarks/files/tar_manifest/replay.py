"""Verify the shipped source-tar manifest, including exact release metadata."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT
from .fixtures import RELEASE_COMMIT, manifest


COMPONENT = ROOT / "apps/tar-manifest/manifest.component.json"
TAR_SHA256 = "bf443d5722363601a51410e42c7fa8a0d859d3601e913f8b1fc76412feffe74f"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def independent(source):
    expected = manifest(source.read_bytes())
    records = [line.split("\t", 3) for line in expected.splitlines()[1:]]
    assert expected.splitlines()[0] == f"commit\t{RELEASE_COMMIT}"
    archive_order = check_output(["bsdtar", "-tf", source], text=True).splitlines()
    assert archive_order == [row[3] + ("/" if row[0] == "5" else "") for row in records]
    previous = dict(line.split("\t", 1)[::-1] for line in
                    check_output(["git", "ls-tree", "-rz", RELEASE_COMMIT], text=True).split("\0") if line)
    tagged = {path: info.split(" ", 1)[0] == "100755" for path, info in previous.items()}
    extracted = {}
    prefix = "mizume-0.3.0-source/"
    for kind, mode, _, filename in records:
        if kind == "0":
            assert filename.startswith(prefix)
            name = filename[len(prefix):]
            assert name not in extracted
            extracted[name] = bool(int(mode) & 0o111)
    assert tagged == extracted
    return expected.encode(), len(records), len(tagged)


def run_once(binary, source, destination, expected):
    destination.write_bytes(b"prior verified output")
    with TemporaryFile() as stderr, TemporaryFile() as stdout:
        status, usage = measured([binary, source, destination], stdout=stdout, stderr=stderr, timeout=20)
        stderr.seek(0)
        stdout.seek(0)
        assert status == 0 and not stderr.read() and not stdout.read(), binary
    assert destination.read_bytes() == expected
    return dict(cpu_ms=1000 * (usage["user_seconds"] + usage["system_seconds"]),
                wall_ms=usage["wall_ns"] / 1_000_000, peak_rss_bytes=usage["max_rss_bytes"])


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--rust", type=Path)
    parser.add_argument("--rounds", type=int, default=7)
    args = parser.parse_args()
    assert args.rounds > 0 and digest(args.archive) == TAR_SHA256
    expected, members, git_files = independent(args.archive)
    with TemporaryDirectory(prefix="mizume-tar-replay-") as working:
        folder = Path(working).resolve()
        graph = folder / "manifest.spg.json"
        receipt = publish_component(args.compiler, graph, COMPONENT)
        binary = folder / "tar-manifest"
        controls = {"mizume": binary}
        if args.rust:
            controls["rust_tar"] = args.rust.resolve(strict=True)
        numbers = {label: [] for label in controls}
        target = folder / "manifest.tsv"
        labels = list(controls)
        for index in range(args.rounds + 1):
            shift = index % len(labels)
            for label in labels[shift:] + labels[:shift]:
                result = run_once(controls[label], args.archive, target, expected)
                if index:
                    numbers[label].append(result)
        print(json.dumps(dict(
            tar_sha256=TAR_SHA256, tar_bytes=args.archive.stat().st_size, tag_commit=RELEASE_COMMIT,
            manifest_sha256=sha256(expected).hexdigest(), archive_members=members,
            tracked_files_with_matching_executable_bit=git_files,
            graph_sha256=digest(graph), verified_requirements=len(receipt["verified_requirements"]),
            native={name: dict(runs=rows, sha256=digest(controls[name]),
                               median={key: median(row[key] for row in rows) for key in rows[0]})
                    for name, rows in numbers.items()}
        ),indent=2))


if __name__ == "__main__":
    main()
