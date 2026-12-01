"""Independently check a published native release-diff executable."""

from argparse import ArgumentParser
from collections import Counter
from dataclasses import dataclass, replace
from gzip import compress
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from struct import pack
from subprocess import PIPE, run
from tarfile import DIRTYPE, REGTYPE, USTAR_FORMAT, TarInfo, open as open_tar
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT


@dataclass(frozen=True)
class Attachment:
    sums: Path
    name: str
    archive: Path
    sums_digest: str
    archive_digest: str


def digest(data):
    return sha256(data).hexdigest()


def attachment(folder, basename, payload):
    folder.mkdir()
    name = basename + ".tar.gz"
    archive = folder / name
    archive.write_bytes(payload)
    checksum = digest(payload)
    sums = folder / "SHA256SUMS"
    text = f"{checksum}  {name}\n".encode()
    sums.write_bytes(text)
    return Attachment(sums, name, archive, digest(text), checksum)


def fixture(folder, basename, entries):
    stream = BytesIO()
    with open_tar(fileobj=stream, mode="w", format=USTAR_FORMAT) as output:
        root = TarInfo(basename)
        root.type = DIRTYPE
        output.addfile(root)
        for path, mode, kind, data in entries:
            member = TarInfo(f"{basename}/{path}")
            member.mode = mode
            member.type = kind
            member.size = len(data)
            output.addfile(member, BytesIO(data) if member.isfile() else None)
    return attachment(folder, basename, compress(stream.getvalue(), mtime=0))


def regular_files(side):
    prefix = side.name.removesuffix(".tar.gz") + "/"
    entries = {}
    with open_tar(side.archive, mode="r:gz") as archive:
        for member in archive:
            if member.isfile():
                assert member.name.startswith(prefix)
                with archive.extractfile(member) as source:
                    entries[member.name.removeprefix(prefix)] = (digest(source.read()), member.mode)
    return entries


def expected_report(old, new):
    rows = [("release-diff", "1")]
    for role, side in (("old", old), ("new", new)):
        rows.append((role, side.name, side.sums_digest, side.archive_digest))
    before, after = regular_files(old), regular_files(new)
    for path in sorted(before.keys() | after.keys()):
        if path not in before:
            rows.append(("A", path))
        elif path not in after:
            rows.append(("D", path))
        else:
            changes = [label for index, label in enumerate(("content", "mode"))
                       if before[path][index] != after[path][index]]
            if changes:
                rows.append(("M", "+".join(changes), path))
    return "".join("\t".join(row) + "\n" for row in rows).encode()


def compare(binary, output, old, new, *, stderr=PIPE):
    command = [binary]
    for side in (old, new):
        command.extend((side.sums, side.sums_digest, side.name, side.archive))
    return run([*command, output], cwd=output.parent, env={"PATH": ""},
               stdout=PIPE, stderr=stderr, timeout=25)


def check(binary, output, old, new, *, diagnostic=None):
    prior = b"prior accepted report\n"
    output.write_bytes(prior)
    reply = compare(binary, output, old, new)
    actual = output.read_bytes()
    if diagnostic is not None:
        assert (reply.returncode, reply.stdout, json.loads(reply.stderr), actual) == (
            65, b"", {"error": diagnostic}, prior,
        ), reply
        return True
    assert (reply.returncode, reply.stdout, reply.stderr) == (0, b"", b""), reply
    assert actual == expected_report(old, new)
    rows = actual.splitlines()[3:]
    return {"sha256": digest(actual), "bytes": len(actual),
            "changes": dict(Counter(row.decode().split("\t", 1)[0] for row in rows))}


def protected_input_cases(binary, folder, before, after):
    paths = {"old_archive": before.archive, "old_manifest": before.sums,
             "new_archive": after.archive, "new_manifest": after.sums}
    copies = {path: path.read_bytes() for path in paths.values()}
    linked_directory = folder / "linked-directory"
    linked_directory.symlink_to(before.archive.parent, target_is_directory=True)
    linked_file = folder / "linked-file"
    linked_file.symlink_to(before.archive)
    hard_link = folder / "hard-link"
    hard_link.hardlink_to(before.archive)
    cases = [
        (name, path, before)
        for name, path in {
            **paths,
            "parent_symlink": linked_directory / before.archive.name,
            "output_symlink": linked_file,
            "output_hard_link": hard_link,
        }.items()
    ]
    cases.append(("input_symlink", before.archive, replace(before, archive=linked_file)))
    results = {}
    for name, path, left in cases:
        result = compare(binary, path, left, after)
        assert (result.returncode, result.stdout, json.loads(result.stderr)) == (
            65, b"", {"error": "output_input_alias"},
        ), result
        assert all(path.read_bytes() == contents for path, contents in copies.items())
        assert linked_file.is_symlink() and hard_link.samefile(before.archive)
        assert not list(folder.rglob(".mizume-output.*"))
        results[name] = True

    absent = folder / "new-report.tsv"
    result = compare(binary, absent, before, after)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b""), result
    assert absent.read_bytes() == expected_report(before, after)
    results["new_destination"] = True

    missing = folder / "missing-target"
    dangling = folder / "dangling"
    dangling.symlink_to(missing)
    result = compare(binary, dangling, before, after)
    assert result.returncode == 74 and dangling.is_symlink() and not missing.exists(), result
    assert not list(folder.rglob(".mizume-output.*"))
    results["dangling_destination"] = True

    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as disconnected:
        result = compare(binary, before.archive, before, after, stderr=disconnected)
    assert result.returncode == 65 and before.archive.read_bytes() == copies[before.archive], result
    assert not list(folder.rglob(".mizume-output.*"))
    results["closed_diagnostic_pipe"] = True
    return results


def public_sources(directory):
    directory = directory.resolve()
    approved_releases = ROOT / "docs/measurements/native-portability/release-build"
    for version in ("v0.3.0", "v0.4.0"):
        record = json.loads((approved_releases / f"{version}.json").read_text())["assets"]
        sums = directory / version / "SHA256SUMS"
        name = f"mizume-{version[1:]}-source.tar.gz"
        archive = directory / version / name
        expected_sums = record["SHA256SUMS"]["sha256"]
        expected_archive = record[name]["sha256"]
        assert digest(sums.read_bytes()) == expected_sums
        assert digest(archive.read_bytes()) == expected_archive
        yield Attachment(sums, name, archive, expected_sums, expected_archive)


def verified_cases(binary, inputs=None, *, maximum_profile=False, protect_inputs=False):
    with TemporaryDirectory(prefix="mizume-release-diff-") as directory:
        work = Path(directory).resolve()
        output = work / "report.tsv"
        before = fixture(work / "earlier", "earlier", [
            ("remove", 0o644, REGTYPE, b"lost"),
            ("file becomes dir", 0o644, REGTYPE, b"a"),
            ("mode", 0o644, REGTYPE, b"same"),
            ("both changes", 0o664, REGTYPE, b"a"),
            ("dir becomes file", 0o755, DIRTYPE, b""),
            ("content", 0o644, REGTYPE, b"a"),
        ])
        after = fixture(work / "later", "later", [
            ("content", 0o644, REGTYPE, b"b"),
            ("dir becomes file", 0o644, REGTYPE, b"a"),
            ("both changes", 0o755, REGTYPE, b"b"),
            ("mode", 0o755, REGTYPE, b"same"),
            ("file becomes dir", 0o755, DIRTYPE, b""),
            ("add", 0o644, REGTYPE, b"new"),
        ])
        duplicate = fixture(work / "duplicate", "duplicate", [
            ("same", 0o644, REGTYPE, b"x"), ("same", 0o755, DIRTYPE, b""),
        ])
        swapped = Attachment(after.sums, after.name, before.archive, after.sums_digest, after.archive_digest)
        unapproved = Attachment(after.sums, after.name, work / "no-file", "0" * 64, after.archive_digest)
        payload = after.archive.read_bytes()
        rejected = [
            ("duplicate_first", duplicate, after, "duplicate_archive_path"),
            ("duplicate_second", before, duplicate, "duplicate_archive_path"),
            ("wrong_second_payload", before, swapped, "sha256_mismatch"),
            ("unapproved_before_open", before, unapproved, "manifest_approval_mismatch"),
            ("truncated", before, attachment(work / "truncated", "later", payload[:-1]), "invalid_source_tar"),
            ("gzip_trailing", before, attachment(work / "trailing", "later", payload + b"x"), "invalid_source_tar"),
            ("gzip_second_member", before, attachment(work / "member", "later", payload + payload), "invalid_source_tar"),
            ("name_prefix", before, attachment(work / "other", "other", payload), "invalid_archive_list"),
        ]
        results = {"shuffled": check(binary, output, before, after)}
        for name, old, new, diagnostic in rejected:
            results[name] = check(binary, output, old, new, diagnostic=diagnostic)

        if inputs is not None:
            old, new = public_sources(inputs)
            results["public_versions"] = check(binary, output, old, new)
        if maximum_profile:
            aligned = TarInfo("aligned/payload")
            aligned.size = (64 << 10) - 3 * 512
            archive = compress(aligned.tobuf() + bytes(aligned.size + 2 * 512), mtime=0)
            # Put the CRC and ISIZE just past the first compressed input window.
            extra = (32 << 10) + 8 - len(archive) - 2
            archive = (archive[:3] + b"\x04" + archive[4:10] + pack("<H", extra)
                       + b"MZ" + pack("<H", extra - 4) + bytes(extra - 4) + archive[10:])
            results["aligned_gzip"] = check(
                binary, output, before, attachment(work / "aligned", "aligned", archive),
            )
            damaged = archive[:-8] + bytes([archive[-8] ^ 1]) + archive[-7:]
            results["late_gzip_crc"] = check(
                binary, output, before, attachment(work / "late-crc", "aligned", damaged),
                diagnostic="invalid_source_tar",
            )
            expanded = attachment(work / "expanded", "expanded", compress(bytes((64 << 20) + 1), mtime=0))
            results["expanded_limit"] = check(binary, output, before, expanded, diagnostic="invalid_source_tar")
            sides = [fixture(work / side, side, [
                ("p" * 150 + "/" + side[0] + "a" * 94 + f"{index:05}", 0o755, REGTYPE, b"")
                for index in range(8191, 0, -1)
            ]) for side in ("left", "rght")]
            results["maximum_index"] = check(binary, output, *sides)
            oversized = fixture(work / "over", "over", [
                (str(index), 0o644, REGTYPE, b"") for index in range(8192)
            ])
            results["members_limit"] = check(binary, output, before, oversized, diagnostic="invalid_source_tar")
        if protect_inputs:
            results["protected_inputs"] = protected_input_cases(binary, work, before, after)
    return {"artifact_sha256": digest(binary.read_bytes()), "checks": results}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=lambda value: Path(value).resolve())
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--maximum-profile", action="store_true")
    parser.add_argument("--protect-inputs", action="store_true")
    args = parser.parse_args()
    print(json.dumps(verified_cases(args.binary, args.inputs, maximum_profile=args.maximum_profile,
                                    protect_inputs=args.protect_inputs), indent=2))
