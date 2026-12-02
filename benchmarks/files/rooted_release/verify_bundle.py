"""Independently validate an archive made from the verified leaf buffers."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory

from benchmarks.files.rooted_release.prepare import project
from benchmarks.files.rooted_release.verify import ARCHIVES, HEADER, digest, row


def check_archive(archive, approved):
    rows = {}
    for line in approved.splitlines()[1:]:
        checksum, length, name = line.split(b"\t")
        rows[name.decode("ascii")] = (int(length), checksum.decode("ascii"))
    system = subprocess.run(["tar", "-tf", archive], capture_output=True, check=True, timeout=15)
    assert system.stdout.decode().splitlines() == list(rows)
    with tarfile.open(archive, "r:") as reader:
        entries = list(reader)
        assert [entry.name for entry in entries] == list(rows)
        for entry in entries:
            length, checksum = rows[entry.name]
            assert entry.isreg()
            assert (entry.size, entry.uid, entry.gid, entry.mtime, entry.mode) == (length, 0, 0, 0, 0o644)
            with reader.extractfile(entry) as data:
                assert file_digest(data, "sha256").hexdigest() == checksum
    length = archive.stat().st_size
    assert length == 1024 + sum(512 + (count+511)//512*512 for count,_ in rows.values())
    with archive.open("rb") as data:
        checksum = file_digest(data, "sha256").hexdigest()
        data.seek(-1024, 2)
        assert data.read() == bytes(1024)
    return dict(files=len(rows), archive_bytes=length, archive_sha256=checksum,
                payload_bytes=sum(count for count, _ in rows.values()))


def produce(binary, root, source, approval, candidate):
    with candidate.open("xb") as destination:
        completed = subprocess.run([binary, "--result", "archive", root, source, approval],
                                   stdout=destination, stderr=subprocess.PIPE, timeout=20, env={"PATH": ""})
    assert (completed.returncode, completed.stderr) == (0, b""), completed


def observe(binary, work, inputs):
    real = {}
    for version, (source_pin, count, bytes_) in ARCHIVES.items():
        origin = inputs / f"cmake-{version}.tar.gz"
        path = f"cmake-{version}/Help"
        manifest, found, total = project(origin, source_pin, path)
        assert (found, total) == (count, bytes_)
        listing = work / "manifest"
        listing.write_bytes(manifest)
        subprocess.run(["tar", "-xf", origin, "-C", work, path], check=True, timeout=15)
        tree = work / path
        candidate = work / f"cmake-{version}.tar"
        produce(binary, tree, listing, digest(manifest), candidate)
        tree.rename(tree.with_name("isolated-while-reading-the-archive"))
        assert not tree.exists()
        real[version] = check_archive(candidate, manifest)

    tree = work / "bounds"
    tree.mkdir()
    (tree / "a").write_bytes(b"one")
    (tree / "z").write_bytes(b"bad")
    manifest = HEADER + row("a", b"one") + row("z", b"two")
    listing.write_bytes(manifest)
    failed = subprocess.run([binary, "--result", "archive", tree, listing, digest(manifest)],
                            capture_output=True, timeout=10, env={"PATH": ""})
    assert (failed.returncode, failed.stdout, failed.stderr) == (65,b"",b'{"error":"tree_mismatch","matched":1}\n')
    too_wide = "a" * 101
    (tree / too_wide).write_bytes(b"x")
    manifest = HEADER + row(too_wide, b"x")
    listing.write_bytes(manifest)
    failed = subprocess.run([binary, "--result", "archive", tree, listing, digest(manifest)],
                            capture_output=True, timeout=10, env={"PATH": ""})
    assert (failed.returncode, failed.stdout, failed.stderr) == (65,b"",b'{"error":"tree_mismatch","matched":0}\n')
    boundary_name = "a" * 100
    (tree / boundary_name).write_bytes(b"x")
    manifest = HEADER + row(boundary_name, b"x")
    listing.write_bytes(manifest)
    produced = work / "longest-name.tar"
    produce(binary, tree, listing, digest(manifest), produced)
    assert check_archive(produced, manifest)["files"] == 1

    profiles = work / "capacity"
    profiles.mkdir()
    full_bytes = bytes(128 << 10)
    full_hash = digest(full_bytes)
    exact_tail = 97280
    children = []
    for index in range(64):
        name = f"file-{index:03}"
        length = len(full_bytes) if index < 63 else exact_tail
        with (profiles / name).open("wb") as data:
            data.truncate(length)
        children.append(row(name, b"", size=length, checksum=full_hash if index < 63 else digest(bytes(length))))
    manifest = HEADER + b"".join(children)
    listing.write_bytes(manifest)
    exact = work / "8-mib.tar"
    produce(binary, profiles, listing, digest(manifest), exact)
    assert check_archive(exact, manifest)["archive_bytes"] == 8 << 20

    with (profiles / "file-063").open("r+b") as data:
        data.truncate(exact_tail+1)
    children[-1] = row("file-063", bytes(exact_tail+1))
    manifest = HEADER + b"".join(children)
    listing.write_bytes(manifest)
    failed = subprocess.run([binary, "--result", "archive", profiles, listing, digest(manifest)],
                            capture_output=True, timeout=10, env={"PATH": ""})
    assert (failed.returncode, failed.stdout, failed.stderr) == (
        65,b"",b'{"error":"archive_too_large","matched":63}\n',
    )
    ordinary = subprocess.run([binary, profiles, listing, digest(manifest)],
                              capture_output=True, timeout=10, env={"PATH": ""})
    assert ordinary.returncode == 0 and ordinary.stdout.endswith(b"\t64\t8354817\n"), ordinary
    return dict(real=real, late_invalid_payload_withholds_archive=True, name_over_100_withholds_archive=True,
                name_at_100=True, archive_at_8_mib=True, archive_limit_diagnosed_before_output=True)


def replaces_one_verified_leaf(binary, work, interposer):
    tree = work / "changing"
    tree.mkdir()
    changed = tree / "a"
    changed.write_bytes(b"one")
    (tree / "z").write_bytes(b"last")
    manifest = HEADER + row("a", b"one") + row("z", b"last")
    source = work / "mutation-checklist"
    source.write_bytes(manifest)
    bundle = work / "captured.tar"
    with bundle.open("xb") as output:
        result = subprocess.run(
            [binary, "--result", "archive", tree, source, digest(manifest)],
            stdout=output, stderr=subprocess.PIPE, timeout=15,
            env={**os.environ, "LD_PRELOAD": str(interposer), "MIZUME_TEST_REPLACE_AFTER_READ": str(changed)},
        )
    assert (result.returncode, result.stderr, changed.read_bytes()) == (0, b"", b"two"), result
    packaged = check_archive(bundle, manifest)
    repeated = subprocess.run([binary, "--result", "archive", tree, source, digest(manifest)],
                              capture_output=True, timeout=10)
    assert (repeated.returncode, repeated.stdout, repeated.stderr) == (
        65, b"", b'{"error":"tree_mismatch","matched":0}\n',
    )
    return packaged


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--interposer", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-verified-bundle-") as folder:
        work = Path(folder).resolve()
        binary = args.binary.resolve()
        report = observe(binary, work, args.archives.resolve())
        if args.interposer:
            report["leaf_replaced_after_read"] = replaces_one_verified_leaf(binary, work, args.interposer.resolve())
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
