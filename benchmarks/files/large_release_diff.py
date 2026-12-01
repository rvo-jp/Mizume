"""Replay a larger release comparison and its independent resource limits."""

from argparse import ArgumentParser
from dataclasses import replace
from gzip import GzipFile, compress
import json
from pathlib import Path
import resource
import signal
from shutil import copyfile
from statistics import median
from struct import pack
from subprocess import run
from tarfile import REGTYPE, TarInfo
from tempfile import TemporaryDirectory

from benchmarks.files.release_diff import (
    Attachment, attachment, check, compare as invoke_comparison, digest, expected_report, fixture,
    public_sources, verified_cases,
)
from benchmarks.native.native_process import measured


COMPRESSED = 32 << 20
EXPANDED = 128 << 20
MEMBERS = 32768
WINDOW = 32768
CMAKE_SUMS = {
    "3.31.8": "8d08ce0586bf40ff6b80e46fffe2db8855bab5b030db8b3782f11f68b6274ad8",
    "3.31.9": "b043a3866c72dcb65dfa896dd40aa72e03841b7491558486360de723a22d8d17",
}
GIT_SUMS = {
    "2.52.0": "7e264e0e6c04c41bf9db79d5e6800447bb0d4ef5919e9c51b9e1baa1fca38922",
    "2.52.1": "7c45ff193703b20383b34673fe3424b6b549b4ed80ca24c13a66a2100b3bf4e3",
}


def sources(directory, project="cmake"):
    versions, checksum_suffix = ((CMAKE_SUMS, "-SHA-256.txt") if project == "cmake"
                                 else (GIT_SUMS, ".SHA256SUMS"))
    for version, sums_sha256 in versions.items():
        name = f"{project}-{version}"
        sums_file = directory / f"{name}{checksum_suffix}"
        archive = directory / f"{name}.tar.gz"
        sums = sums_file.read_bytes()
        assert digest(sums) == sums_sha256
        files = [row.split() for row in sums.decode().splitlines()]
        matches = [checksum for checksum, filename in files if filename == archive.name]
        assert matches == [digest(archive.read_bytes())]
        yield Attachment(sums_file, archive.name, archive, sums_sha256, matches[0])


def gzip_tar(filename, basename, expand_to, level, *, short_members=0):
    """Write a USTAR file with the requested total size, including its trailer."""
    member = TarInfo(f"{basename}/payload")
    member.size = expand_to - 3 * 512 - short_members * 1024
    with filename.open("wb") as stream, GzipFile(
        filename="", mode="wb", fileobj=stream, compresslevel=level, mtime=0
    ) as archive:
        archive.write(member.tobuf())
        block = bytes(64 << 10)
        left = member.size
        while left:
            chunk = min(left, len(block))
            archive.write(block[:chunk])
            left -= chunk
        for index in range(short_members):
            short = TarInfo(f"{basename}/short{index}")
            short.size = 1
            archive.write(short.tobuf())
            archive.write(bytes(512))
        archive.write(bytes(2 * 512))


def gzip_at_size(base, target):
    """Pad the gzip header with a single ignored extra subfield."""
    assert base[:4] == b"\x1f\x8b\x08\x00"
    size = target - len(base) - 2
    assert 4 <= size <= 65535
    return (base[:3] + b"\x04" + base[4:10] + pack("<H", size)
            + b"MZ" + pack("<H", size - 4) + bytes(size - 4) + base[10:])


def file_limit(binary, output, left, right, max_file, *, report=None):
    def limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (max_file, max_file))

    original = b"accepted report\n"
    output.write_bytes(original)
    command = [binary]
    for side in (left, right):
        command.extend((side.sums, side.sums_digest, side.name, side.archive))
    reply = run([*command, output], cwd=output.parent, env={"PATH": ""}, preexec_fn=limit,
                capture_output=True, timeout=25)
    if report is None:
        assert (reply.returncode, reply.stdout, json.loads(reply.stderr), output.read_bytes()) == (
            74, b"", {"error": "invalid_source_tar"}, original,
        ), reply
    else:
        assert (reply.returncode, reply.stdout, reply.stderr, output.read_bytes()) == (0, b"", b"", report), reply
    return True


def boundary_cases(binary, work, old, new):
    results = {}
    output = work / "report.tsv"
    tiny = fixture(work / "tiny", "tiny", [("file", 0o644, REGTYPE, b"tiny")])
    padded = gzip_at_size(tiny.archive.read_bytes(), WINDOW)
    crossing = TarInfo("tiny/terminator-window")
    crossing.size = WINDOW - 1024
    raw = crossing.tobuf() + bytes(crossing.size)
    results["zero_header_at_output_window_end"] = check(
        binary, output, tiny, attachment(work / "end-crossover", "tiny", compress(raw + bytes(1024), mtime=0)),
    )
    results["single_zero_block_is_rejected"] = check(
        binary, output, tiny, attachment(work / "short-end", "tiny", compress(raw + bytes(512), mtime=0)),
        diagnostic="invalid_source_tar",
    )
    results["end_at_input_window"] = check(binary, output, tiny, attachment(work / "window", "tiny", padded))
    results["trailing_in_next_window"] = check(
        binary, output, tiny, attachment(work / "trailing", "tiny", padded + b"x"),
        diagnostic="invalid_source_tar",
    )
    length = int.from_bytes(padded[-4:], "little")
    for label, false_extent in (("smaller", length - 512), ("larger", length + 512)):
        patched = padded[:-4] + pack("<I", false_extent)
        results[f"wrong_isize_{label}"] = check(
            binary, output, tiny, attachment(work / label, "tiny", patched),
            diagnostic="invalid_source_tar",
        )
    trailing = padded + b"x" + padded[-4:]
    results["trailing_with_plausible_isize"] = check(
        binary, output, tiny, attachment(work / "plausible", "tiny", trailing),
        diagnostic="invalid_source_tar",
    )
    corrupted_crc = padded[:-8] + bytes([padded[-8] ^ 1]) + padded[-7:]
    corrupted = attachment(work / "crc", "tiny", corrupted_crc)
    results["approved_but_invalid_crc"] = check(
        binary, output, tiny, corrupted, diagnostic="invalid_source_tar",
    )
    unapproved = Attachment(tiny.sums, tiny.name, corrupted.archive, tiny.sums_digest, tiny.archive_digest)
    results["wrong_hash_before_decoding"] = check(binary, output, tiny, unapproved, diagnostic="sha256_mismatch")

    stream = work / "archive.gz"
    gzip_tar(stream, "large", COMPRESSED - (8 << 10), level=0)
    unpadded = stream.read_bytes()
    compressed = gzip_at_size(unpadded, COMPRESSED)
    results["compressed_byte_limit_exact"] = check(
        binary, output, tiny, attachment(work / "full-input", "large", compressed),
    )
    results["compressed_byte_limit_exceeded"] = check(
        binary, output, tiny, attachment(work / "oversized-input", "large", gzip_at_size(unpadded, COMPRESSED + 1)),
        diagnostic="invalid_source_tar",
    )
    gzip_tar(stream, "large", EXPANDED, level=1, short_members=2)
    results["expanded_limit_exact"] = check(
        binary, output, tiny, attachment(work / "full-expansion", "large", stream.read_bytes()),
    )
    gzip_tar(stream, "large", EXPANDED, level=1)
    results["expanded_read_budget_exceeded"] = check(
        binary, output, tiny, attachment(work / "over-read-budget", "large", stream.read_bytes()),
        diagnostic="invalid_source_tar",
    )
    gzip_tar(stream, "large", EXPANDED + 512, level=1, short_members=3)
    results["expanded_limit_exceeded"] = check(
        binary, output, tiny, attachment(work / "oversized-expansion", "large", stream.read_bytes()),
        diagnostic="invalid_source_tar",
    )

    entries = [(f"row{index:05}", 0o644, REGTYPE, b"") for index in range(MEMBERS - 1)]
    many = [fixture(work / label, label, entries) for label in ("left", "right")]
    results["member_limit_both_archives"] = check(binary, output, *many)
    extra = fixture(work / "extra", "extra", [*entries, ("last", 0o644, REGTYPE, b"")])
    results["member_limit_exceeded"] = check(binary, output, tiny, extra, diagnostic="invalid_source_tar")
    long_names = [(f"{'a' * 140}/{'b' * 80}{index:05}", 0o644, REGTYPE, b"")
                  for index in range(16_000)]
    wide = fixture(work / "wide", "wide", long_names)
    results["index_byte_limit_exceeded"] = check(binary, output, tiny, wide, diagnostic="archive_index_limit")
    wide_bytes = wide.archive.read_bytes()
    wide_corrupt = wide_bytes[:-8] + bytes([wide_bytes[-8] ^ 1]) + wide_bytes[-7:]
    results["bad_gzip_precedes_large_index"] = check(
        binary, output, tiny, attachment(work / "wide-crc", "wide", wide_corrupt),
        diagnostic="invalid_source_tar",
    )
    report_overflow = [
        fixture(work / label, label, [(label[0] + name, mode, kind, content)
                                      for name, mode, kind, content in long_names[:12_500]])
        for label in ("added", "removed")
    ]
    results["combined_report_limit_exceeded"] = check(
        binary, output, *report_overflow, diagnostic="report_limit_exceeded",
    )
    results["compressed_staging_write_failed"] = file_limit(binary, output, tiny, new, 1 << 20)
    results["real_archives_with_16_mib_file_limit"] = file_limit(
        binary, output, old, new, 16 << 20, report=expected_report(old, new),
    )
    return results


def validate(binary, baseline, cmake, public_inputs, limits, git_inputs=None):
    old, new = tuple(sources(cmake))
    with TemporaryDirectory(prefix="mizume-large-archive-") as directory:
        work = Path(directory).resolve()
        report = work / "comparison.tsv"
        approved = b"accepted report\n"
        report.write_bytes(approved)
        command = [baseline]
        for side in (old, new):
            command.extend((side.sums, side.sums_digest, side.name, side.archive))
        original = run([*command, report], cwd=work, capture_output=True, timeout=25)
        assert original.returncode == 65 and report.read_bytes() == approved, original
        comparison = check(binary, report, old, new)
        assert comparison["changes"] == {"M": 11}
        duplicate = work / old.archive.name
        copyfile(old.archive, duplicate)
        directory_alias = work / "alias"
        directory_alias.symlink_to(work, target_is_directory=True)
        alias = invoke_comparison(binary, directory_alias / duplicate.name,
                                  replace(old, archive=duplicate), new)
        assert (alias.returncode, alias.stdout, json.loads(alias.stderr)) == (
            65, b"", {"error": "output_input_alias"},
        ), alias
        assert digest(duplicate.read_bytes()) == old.archive_digest
        assert not list(work.glob(".mizume-output.*"))
        bounded = boundary_cases(binary, work, old, new) if limits else {}
        git_comparison = None
        if git_inputs is not None:
            git_old, git_new = tuple(sources(git_inputs, project="git"))
            git_comparison = check(binary, report, git_old, git_new)
            assert git_comparison["changes"] == {"M": 91, "A": 5}
            prior = report.read_bytes()
            rejected = invoke_comparison(baseline, report, git_old, git_new)
            assert (rejected.returncode, report.read_bytes()) == (65, prior), rejected
            git_comparison["regular_profile_rejected"] = True
            git_comparison["same_report_under_16_mib_file_limit"] = file_limit(
                binary, report, git_old, git_new, 16 << 20, report=prior,
            )
    return dict(baseline_rejected=True,
                source=[dict(file=side.name, sums_sha256=side.sums_digest,
                             archive_sha256=side.archive_digest, bytes=side.archive.stat().st_size)
                        for side in (old, new)],
                comparison=comparison, git_comparison=git_comparison, large_input_alias_rejected=True,
                existing=verified_cases(binary, public_inputs, protect_inputs=True), new_bounds=bounded)


def compare(candidates, sides, work):
    expected = expected_report(*sides)
    arguments = [arg for side in sides for arg in (side.sums, side.sums_digest, side.name, side.archive)]
    output = work / "report.tsv"
    trials = {name: [] for name, _ in candidates}
    for attempt in range(8):
        for offset in range(len(candidates)):
            name, binary = candidates[(offset + attempt) % len(candidates)]
            output.write_bytes(b"old report\n")
            status, metrics = measured([binary, *arguments, output], cwd=work)
            assert status == 0 and output.read_bytes() == expected, (name, status)
            if attempt:
                trials[name].append(metrics)
    return {
        "report_sha256": digest(expected),
        "trials": trials,
        "median": {
            name: {
                "wall_ms": median(row["wall_ns"] / 1_000_000 for row in rows),
                "cpu_ms": median((row["user_seconds"] + row["system_seconds"]) * 1000 for row in rows),
                "max_rss_bytes": median(row["max_rss_bytes"] for row in rows),
            }
            for name, rows in trials.items()
        },
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("binary", "baseline", "cmake"):
        parser.add_argument(name, type=lambda name: Path(name).resolve())
    parser.add_argument("--public-inputs", type=lambda name: Path(name).resolve())
    parser.add_argument("--git-inputs", type=lambda name: Path(name).resolve())
    parser.add_argument("--limits", action="store_true")
    parser.add_argument("--rust", type=lambda name: Path(name).resolve())
    args = parser.parse_args()
    report = validate(args.binary, args.baseline, args.cmake, args.public_inputs, args.limits, args.git_inputs)
    if args.rust:
        with TemporaryDirectory(prefix="mizume-large-comparison-") as directory:
            work = Path(directory).resolve()
            share = [("candidate", args.binary), ("rust", args.rust)]
            report["rust_sha256"] = digest(args.rust.read_bytes())
            report["cmake_comparison"] = compare(share, tuple(sources(args.cmake)), work)
            if args.public_inputs:
                report["small_comparison"] = compare(
                    [("baseline", args.baseline), *share],
                    tuple(public_sources(args.public_inputs)),
                    work,
                )
    print(json.dumps(report, indent=2))
