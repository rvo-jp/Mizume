"""Recheck the issued tree-audit executable against source archives and boundary cases."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import resource
import signal
from shutil import copyfile
import subprocess
from statistics import median
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

from benchmarks.files.rooted_release.prepare import project
from benchmarks.files.rooted_release.report import publish

ARCHIVES = {
    "3.31.8": ("e3cde3ca83dc2d3212105326b8f1b565116be808394384007e7ef1c253af6caa", 2316, 3613723),
    "3.31.9": ("5d4fdec04247ca8a8e8f63692f0d0f1e9d6d082a2bdd008dff8ab3ba7215aa83", 2316, 3613739),
}
FAKE_SOURCE = "0" * 64
HEADER = f"tree-v1\t{FAKE_SOURCE}\n".encode()


def digest(contents):
    return sha256(contents).hexdigest()


def row(name, data, *, size=None, checksum=None):
    length = len(data) if size is None else size
    return f"{checksum or digest(data)}\t{length}\t{name}\n".encode()


def evidence(archive, approval, count, size):
    return f"tree-audit\t1\t{archive}\t{approval}\t{count}\t{size}\n".encode()


def invoke(binary, tree, checklist, approval):
    return subprocess.run(
        [binary, tree, checklist, approval], capture_output=True, timeout=15, env={"PATH": ""},
    )


def real(binary, inputs, work):
    results = {}
    for version, (source_pin, expected_files, expected_bytes) in ARCHIVES.items():
        archive = inputs / f"cmake-{version}.tar.gz"
        prefix = f"cmake-{version}/Help"
        with archive.open("rb") as payload:
            assert file_digest(payload, "sha256").hexdigest() == source_pin
        subprocess.run(["tar", "-xf", archive, "-C", work, prefix], check=True, timeout=25)
        tree = work / prefix
        original_list, count, size = project(archive, source_pin, prefix)
        # The deployed path inventory and file digests come from system tar, independently
        # of the projection's Python tar parser.
        extracted = []
        for path in tree.rglob("*"):
            assert not path.is_symlink()
            if path.is_file():
                with path.open("rb") as payload:
                    extracted.append((path.relative_to(tree).as_posix(),
                                      path.stat().st_size, file_digest(payload, "sha256").hexdigest()))
        extracted.sort()
        independently_built = f"tree-v1\t{source_pin}\n".encode() + b"".join(
            row(name, b"", size=size, checksum=sha) for name, size, sha in extracted
        )
        assert independently_built == original_list
        assert (count, size) == (expected_files, expected_bytes)
        assert any(" " in name for name, _, _ in extracted)
        checklist = work / f"manifest-{version}"
        checklist.write_bytes(original_list)
        approval = digest(original_list)
        result = invoke(binary, tree, checklist, approval)
        assert (result.returncode, result.stderr) == (0, b""), result
        actual = result.stdout
        assert actual == evidence(source_pin, approval, count, size)
        results[version] = dict(
            archive_sha256=source_pin, accepted_files=count, file_bytes=size,
            manifest_bytes=len(original_list), manifest_sha256=approval, report_sha256=digest(actual),
        )
    return results


def boundaries(binary, work):
    tree = work / "input-tree"
    tree.mkdir()
    nested = tree / "parts"
    nested.mkdir()
    file = nested / "name with spaces"
    file.write_bytes(b"first")
    tail = tree / "z"
    tail.write_bytes(b"last")
    outside = work / "outside"
    outside.mkdir()
    (outside / "contents").write_bytes(b"first")
    correct = HEADER + row("parts/name with spaces", b"first") + row("z", b"last")
    checklist = work / "expected"
    cases = {}

    def accept(label, listing, entries, size):
        checklist.write_bytes(listing)
        approval = digest(listing)
        result = invoke(binary, tree, checklist, approval)
        assert (result.returncode, result.stderr) == (0, b""), (label, result)
        assert result.stdout == evidence(FAKE_SOURCE, approval, entries, size), label
        assert not list(work.glob(".mizume-output.*"))
        cases[label] = True

    def reject(label, listing, *, code=65, matched=0, error="tree_mismatch", root=tree, pin=None):
        checklist.write_bytes(listing)
        result = invoke(binary, root, checklist, pin if pin is not None else digest(listing))
        expected = (f'{{"error":"{error}","matched":{matched}}}\n'.encode()
                    if error in ("tree_mismatch", "read_failed")
                    else (f'{{"error":"{error}"}}\n'.encode() if error else b""))
        assert (result.returncode, result.stdout, result.stderr) == (code, b"", expected), (label, result)
        assert not list(work.glob(".mizume-output.*"))
        cases[label] = True

    accept("spaces_and_nested", correct, 2, 9)
    unlisted = tree / "unlisted"
    os.mkfifo(unlisted)
    accept("ignored_unlisted_fifo", correct, 2, 9)
    unlisted.unlink()
    reject("invalid_approval", correct, code=64, pin="not-a-sha256", error="invalid_manifest_approval")
    reject("manifest_mismatch_precedes_root_open", correct, root=work / "absent", pin="1" * 64)
    reject("no_ambient_root", correct, root=work / "absent", code=74, error="read_failed")
    root_link = work / "root-link"
    root_link.symlink_to(tree, target_is_directory=True)
    reject("symlink_root", correct, root=root_link, code=74, error="read_failed")
    reject("empty_entries", HEADER)
    reject("unapproved_header", correct.replace(b"tree-v1", b"tree-v0", 1))
    reject("missing_final_lf", correct[:-1], matched=1)
    reject("duplicate_name", correct + row("z", b"last"), matched=2)
    reject("unsorted_names", HEADER + row("z", b"last") + row("parts/name with spaces", b"first"), matched=1)
    reject("invalid_leaf_sha", HEADER + row("z", b"last", checksum="x" * 64))
    reject("overflowing_size", HEADER + row("z", b"last", size="18446744073709551616"))
    reject("positive_size_sign", HEADER + row("z", b"last", size="+4"))
    reject("noncanonical_decimal", HEADER + row("z", b"last", size="004"))
    for index, bad in enumerate(("/z", "parts/../z", "parts/./z", "parts//z", "parts\\z", "parts/z/", "é")):
        reject(f"invalid_relative_name_{index}", HEADER + row(bad, b"last"))
    reject("missing_at_last", correct + row("zz", b"absent"), matched=2)
    tail.write_bytes(b"LAST")
    reject("same_size_changed_last", correct, matched=1)
    tail.write_bytes(b"longer")
    reject("wrong_size", correct, matched=1)
    tail.write_bytes(b"last")

    file.unlink()
    file.symlink_to(outside / "contents")
    reject("external_leaf_symlink", correct)
    file.unlink()
    file.symlink_to(tail)
    reject("internal_leaf_symlink", correct)
    file.unlink()
    os.link(outside / "contents", file)
    reject("hard_link_outside", correct)
    file.unlink()
    os.mkfifo(file)
    reject("listed_fifo", correct)
    file.unlink()
    nested.rmdir()
    nested.symlink_to(outside, target_is_directory=True)
    reject("external_directory_symlink", HEADER + row("parts/contents", b"first"))
    nested.unlink()
    nested.mkdir()
    reject("directory_at_leaf", HEADER + row("parts", b""))
    file.write_bytes(b"first")

    checklist.write_bytes(correct)
    args = [binary, tree, checklist, digest(correct), file]
    original = file.stat().st_ino, file.read_bytes()
    refused = subprocess.run(args, capture_output=True, timeout=15, env={"PATH": ""})
    assert (refused.returncode, refused.stdout) == (64, b""), refused
    assert original == (file.stat().st_ino, file.read_bytes())
    cases["no_file_destination_argument"] = True
    empty = tree / "empty"
    empty.touch()
    accept("empty_file_contents", HEADER + row("empty", b""), 1, 0)
    maximum = tree / "max"
    payload = bytes(128 << 10)
    maximum.write_bytes(payload)
    accept("128_kib_file", HEADER + row("max", payload), 1, len(payload))
    maximum.write_bytes(payload + b"x")
    reject("oversize_leaf", HEADER + row("max", payload + b"x"))
    reject("oversize_manifest", b"x" * ((1 << 20) + 1), error="")

    many = tree / "many"
    many.mkdir()
    immutable_rows = []
    for index in range(4097):
        relative = f"many/{index:04}"
        (tree / relative).touch()
        immutable_rows.append(row(relative, b""))
    accept("4096_entries", HEADER + b"".join(immutable_rows[:4096]), 4096, 0)
    reject("too_many_entries", HEADER + b"".join(immutable_rows), matched=4096)

    large = tree / "large"
    large.mkdir()
    file_bytes = (32 << 20) - 256
    full = digest(bytes(128 << 10))
    parts = []
    for index in range(256):
        leaf = f"large/{index:03}"
        length = min(128 << 10, file_bytes - (index * (128 << 10)))
        with (tree / leaf).open("wb") as output:
            output.truncate(length)
        parts.append(row(leaf, b"", size=length,
                         checksum=full if length == 128 << 10 else digest(bytes(length))))
    accept("read_budget_including_end_checks", HEADER + b"".join(parts), 256, file_bytes)
    final = file_bytes - (255 << 17) + 1
    with (tree / "large/255").open("r+b") as output:
        output.truncate(final)
    parts[-1] = row("large/255", bytes(final))
    reject("read_budget_one_byte_over", HEADER + b"".join(parts), matched=255)

    return cases


def preparation_limits(work):
    class ZeroBytes:
        def read(self, size):
            return bytes(size)

    def require_rejection(archive, reason):
        with archive.open("rb") as source:
            approved = file_digest(source, "sha256").hexdigest()
        try:
            project(archive, approved, "accepted")
        except ValueError as error:
            assert str(error) == reason, error
        else:
            raise AssertionError(f"accepted: {reason}")

    huge = work / "expanded.tar.gz"
    with tarfile.open(huge, "w:gz", compresslevel=1) as archive:
        member = tarfile.TarInfo("outside/large")
        member.size = (128 << 20) + 1
        archive.addfile(member, ZeroBytes())
    require_rejection(huge, "decompressed archive exceeds its byte limit")

    many = work / "members.tar.gz"
    with tarfile.open(many, "w:gz", compresslevel=1) as archive:
        for index in range(35001):
            member = tarfile.TarInfo(f"outside/{index}")
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
    require_rejection(many, "archive exceeds its member limit")
    return {"expanded_bytes_outside_prefix": True, "member_count_outside_prefix": True}


def named_reports(binary, work):
    source, reports = work / "source", work / "reports"
    source.mkdir()
    (source / "child").mkdir()
    reports.mkdir()
    leaf = source / "child" / "expected-data"
    leaf.write_bytes(b"approved")
    original = leaf.stat().st_ino, leaf.read_bytes()
    manifest = work / "manifest"
    listing = HEADER + row("child/expected-data", b"approved")
    manifest.write_bytes(listing)
    approval = digest(listing)
    retained = reports / "existing.tsv"
    retained.write_bytes(b"old report\n")
    prior = retained.stat().st_ino, retained.read_bytes()
    expected = evidence(FAKE_SOURCE, approval, 1, 8)
    cases = {}

    def limit_output():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (40, 40))

    def execute(label, destination, code, *, failure=False, pin=approval, auditor=binary):
        result = subprocess.run(
            [sys.executable, "-m", "benchmarks.files.rooted_release.report",
             auditor, source, manifest, pin, destination], capture_output=True, timeout=20,
            preexec_fn=limit_output if failure else None,
        )
        assert (result.returncode, result.stdout) == (code, b""), (label, result)
        assert (leaf.stat().st_ino, leaf.read_bytes()) == original, label
        assert manifest.read_bytes() == listing, label
        assert not list(work.rglob(".mizume-tree-audit-*")), label
        cases[label] = True

    execute("failed_audit_keeps_report", retained, 65, pin="1" * 64)
    assert (retained.stat().st_ino, retained.read_bytes()) == prior
    execute("partial_save_keeps_report", retained, 74, failure=True)
    assert (retained.stat().st_ino, retained.read_bytes()) == prior
    execute("existing_input_is_report", leaf, 65)
    absent = source / "child" / "new-report"
    execute("new_report_inside_input", absent, 65)
    assert not absent.exists()
    parent_alias = work / "tree-alias"
    parent_alias.symlink_to(source, target_is_directory=True)
    execute("ancestor_alias_to_input", parent_alias / "child" / "report", 65)
    assert not (source / "child" / "report").exists()
    execute("manifest_is_report", manifest, 65)
    manifest_alias = reports / "manifest-alias"
    os.link(manifest, manifest_alias)
    execute("hard_link_to_manifest", manifest_alias, 65)
    assert manifest_alias.samefile(manifest)
    symlink = reports / "entry-link"
    symlink.symlink_to(retained)
    execute("output_symlink", symlink, 65)
    assert symlink.is_symlink() and retained.read_bytes() == prior[1]
    program = reports / "auditor"
    copyfile(binary, program)
    program.chmod(0o700)
    original_program = program.read_bytes()
    execute("auditor_is_report", program, 65, auditor=program)
    assert program.read_bytes() == original_program
    execute("replace_old_report", retained, 0)
    assert retained.read_bytes() == expected and retained.stat().st_ino != prior[0]
    added = reports / "new.tsv"
    execute("new_report_in_output_directory", added, 0)
    assert added.read_bytes() == expected

    delegated = reports / "published.tsv"
    published = False
    call_replace, call_close = os.replace, os.close

    def replace(*args, **kwargs):
        nonlocal published
        call_replace(*args, **kwargs)
        published = True

    def close_after_publication(fd):
        call_close(fd)
        if published:
            raise OSError("post-publication directory close failed")

    with patch("os.replace", replace), patch("os.close", close_after_publication):
        assert publish(binary, source, manifest, approval, delegated) == (0, b"")
    assert published and delegated.read_bytes() == expected
    cases["cleanup_does_not_report_a_completed_replacement_as_failed"] = True
    return cases


def comparison(binary, control, folder, observations):
    timings = {}
    for version, item in observations.items():
        tree = folder / f"cmake-{version}/Help"
        checklist = folder / f"manifest-{version}"
        approval = item["manifest_sha256"]
        expected = evidence(item["archive_sha256"], approval, item["accepted_files"], item["file_bytes"])
        runs = {"mizume": [], "rust": []}
        pairs = []
        for sample in range(25):
            order = (("mizume", binary), ("rust", control))
            measured = {}
            for name, executable in order[::(-1 if sample % 2 else 1)]:
                start = perf_counter_ns()
                result = invoke(executable, tree, checklist, approval)
                elapsed = perf_counter_ns() - start
                assert (result.returncode, result.stdout, result.stderr) == (0, expected, b""), (name, result)
                if sample >= 4:
                    runs[name].append(elapsed)
                    measured[name] = elapsed
            if measured:
                pairs.append(measured["mizume"] / measured["rust"])
        timings[version] = {
            "warmup": 4, "paired_observations": len(pairs),
            "median_ms": {key: median(values) / 1e6 for key, values in runs.items()},
            "median_paired_mizume_over_rust": median(pairs),
        }
    return timings


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--compare-with", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-rooted-tree-") as temporary:
        work = Path(temporary).resolve()
        observations = real(args.binary.resolve(), args.archives.resolve(), work)
        cases = boundaries(args.binary.resolve(), work)
        publishing = work / "publish"
        publishing.mkdir()
        evidence = {"real": observations, "boundaries": cases,
                    "named_publication": named_reports(args.binary.resolve(), publishing),
                    "preparation_limits": preparation_limits(work)}
        if args.compare_with:
            control = args.compare_with.resolve()
            reference = work / "reference"
            reference.mkdir()
            assert cases == boundaries(control, reference)
            evidence["timing"] = comparison(args.binary.resolve(), control, work, observations)
        print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
