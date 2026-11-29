"""Check the observable CLI conditions behind the reported dos2unix consumers."""

import argparse
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.dos2unix.bundle_study import extract, release, upstream_binary
from benchmarks.files.dos2unix.construct import Construction
from benchmarks.files.dos2unix.upstream import VERSIONS, measure

PROFILES = (
    ("line-rewrite", (), False),
    ("line-rewrite-strict", ("--error-binary",), True),
    ("line-rewrite-quiet", ("-q",), False),
    ("line-rewrite-quiet-strict", ("-q", "--error-binary"), False),
)
TEXT = b"source\r\n"
CONTROL = b"registry\x01data\r\n"


def archive(binary, project):
    build = Construction()
    base = build.base(ascii_controls=True)
    wrappers = [build.convert(name, base["rewrite"], strict=strict)[0] for name, _, strict in PROFILES]
    build.node("module", name="line_endings", functions=[*base["members"], *wrappers], exports=wrappers)
    build.e.commit(binary, project / "program.spg.json")
    receipt = release(binary, project, "consumers.tar")
    return extract(project / "consumers.tar", "compiled", receipt)


def downstream(version, builds, directory):
    program = upstream_binary(builds, version)
    observations = {}
    for name, flags in (("default", ()), ("quiet", ("-q",))):
        tree = directory / f"{version}-{name}"
        tree.mkdir()
        (tree / "documentation").write_bytes(TEXT)
        (tree / "test.data").write_bytes(CONTROL)
        (tree / ".git").mkdir()
        (tree / ".git" / "fixture").write_bytes(TEXT)
        result = run(
            ["sh", "-c",
             'find . -type f ! -path "./.git/*" -exec "$@" {} + && touch completed',
             "consumer", program, *flags],
            cwd=tree, capture_output=True, check=False, timeout=15,
        )
        observations[name] = dict(
            pipeline_status=result.returncode,
            reached_next_step=(tree / "completed").is_file(),
            text_converted=(tree / "documentation").read_bytes() == b"source\n",
            binary_preserved=(tree / "test.data").read_bytes() == CONTROL,
            git_content_preserved=(tree / ".git" / "fixture").read_bytes() == TEXT,
        )
    return observations


def compare_ascii(builds, binary_dir, directory):
    base = upstream_binary(builds, "7.5.5")
    checks = {}
    for name, flags, _ in PROFILES:
        observed = []
        for byte in range(128):
            current = directory / "target"
            reference = directory / "expected"
            content = b"A" + bytes([byte]) + b"\r\n"
            current.write_bytes(content)
            reference.write_bytes(content)
            actual = measure(binary_dir / name, ["target", "target"], directory)
            oracle = measure(base, [*flags, "expected"], directory)
            if actual.returncode != oracle.returncode or current.read_bytes() != reference.read_bytes():
                raise AssertionError((name, byte, actual.returncode, oracle.returncode,
                                      current.read_bytes(), reference.read_bytes()))
            if current.read_bytes() == content:
                observed.append(byte)
        checks[name] = dict(compared=128, skipped_ascii_octets=observed)
    return checks


def study(binary, builds):
    with TemporaryDirectory(prefix="line-consuming-tools-") as temporary:
        root = Path(temporary)
        programs = archive(binary, root)
        commands = compare_ascii(builds, programs, root)
        upstream = {version: downstream(version, builds, root) for version in VERSIONS}
        assert not upstream["7.5.3"]["default"]["reached_next_step"]
        assert upstream["7.5.3"]["quiet"]["reached_next_step"]
        assert upstream["7.5.2"]["default"]["reached_next_step"]
        assert upstream["7.5.4"]["default"]["reached_next_step"]
        assert all(mode["binary_preserved"] and mode["git_content_preserved"]
                   for comparison in upstream.values() for mode in comparison.values())
        return dict(upstream_pipelines=upstream, native_ascii=commands)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("upstream_builds", type=Path)
    args = parser.parse_args()
    print(json.dumps(study(args.mizume.resolve(), args.upstream_builds.resolve()), indent=2))


if __name__ == "__main__":
    main()
