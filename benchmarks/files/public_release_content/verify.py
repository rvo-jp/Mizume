"""Verify downloaded release attachments and compare their regular source files."""

from argparse import ArgumentParser
from gzip import GzipFile, open as gzip_open
from hashlib import sha256
from io import BytesIO
import json
import os
import sys
from pathlib import Path
from subprocess import PIPE, Popen, run
from tarfile import PAX_FORMAT, TarInfo, open as tar_open
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.files.release_manifest.construct import MANIFEST_LIMIT, component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.files.tar_member_digests.git_revision import changes, check_objects, git, git_changes, listed_regulars
from benchmarks.files.tar_member_digests.verify import hash_file, native_expected, observed

TAGS = {
    "v0.3.0": "4b132ca03f1c3c657213a3c504009b3dcb55406e",
    "v0.4.0": "609750bd05ab13b27e0956402e9e32223e1a4e77",
}
APPROVED_MANIFESTS = {
    "v0.3.0": "771594f8f04615bf1c5f8d0984d774aa38489438dd558823513d5c9826548797",
    "v0.4.0": "acd65e768ac07d7a784ca89dc7cf29c81335a14f2a58f8afd1e2f944b95a0da6",
}
TAR_LIMIT = 64 << 20


def extract_staged_tar(source, target, limit=TAR_LIMIT):
    remaining = limit
    with gzip_open(source, "rb") as compressed, target.open("xb") as output:
        while data := compressed.read(1 << 16):
            if len(data) > remaining:
                raise ValueError("source tar exceeds its decompressed limit")
            remaining -= len(data)
            output.write(data)


def digest_manifest(report, tag):
    _, *rows = report.decode("ascii").splitlines()
    prefix = f"mizume-{tag.removeprefix('v')}-source/"
    paths = set()
    for row in rows:
        _, _, _, path, _ = row.split("\t")
        if not (path == prefix.rstrip("/") or path.startswith(prefix)):
            raise ValueError("source tar member is outside its release prefix")
        if path in paths:
            raise ValueError("source tar contains a duplicate path")
        paths.add(path)
    return listed_regulars(report, TAGS[tag], prefix)


def stage_release(select, index, tag, manifest, manifest_sha256, asset, stage, limit):
    stage.mkdir()
    with manifest.open("rb") as source:
        contents = source.read(MANIFEST_LIMIT + 1)
    if len(contents) > MANIFEST_LIMIT or sha256(contents).hexdigest() != manifest_sha256:
        raise ValueError("checksum manifest differs from its approved value")
    frozen_manifest = stage / "approved.sha256"
    frozen_manifest.write_bytes(contents)
    name = f"mizume-{tag.removeprefix('v')}-source.tar.gz"
    verified = stage / name
    result = run([select, frozen_manifest, name, asset, verified], capture_output=True, timeout=15)
    if (result.returncode, result.stdout, result.stderr) != (0, b"", b""):
        raise ValueError(result.stderr.decode())
    archive = stage / "source.tar"
    extract_staged_tar(verified, archive, limit)
    out = stage / "digest.tsv"
    result = run([index, archive, out], capture_output=True, timeout=15)
    if (result.returncode, result.stdout, result.stderr) != (0, b"", b""):
        raise ValueError(result.stderr.decode())
    report = out.read_bytes()
    return digest_manifest(report, tag), archive, report


def publish_difference(select, index, releases, destination, *, limit=TAR_LIMIT):
    with TemporaryDirectory(dir=destination.parent, prefix="staged-release-diff-") as tmp:
        staging = Path(tmp)
        data = [stage_release(select, index, tag, *inputs, staging/tag, limit)
                for tag, inputs in releases.items()]
        before, after = (item[0] for item in data)
        delta = changes(before, after)
        proposal = staging / "diff.json"
        proposal.write_text(json.dumps({name: sorted(paths) for name, paths in delta.items()}, indent=2) + "\n")
        proposal.replace(destination)
        return delta


def reject_second(select, index, releases, destination, wrong, expected, *, limit=TAR_LIMIT):
    before = destination.read_bytes()
    try:
        publish_difference(select, index, releases | {"v0.4.0": wrong}, destination, limit=limit)
    except (ValueError, EOFError, OSError) as error:
        assert expected in str(error), error
    else:
        raise AssertionError("accepting a failed second archive rewrites the prior report")
    assert destination.read_bytes() == before


def verify(compiler, rust, repository, directories):
    with TemporaryDirectory(prefix="mizume-public-release-content-") as tmp:
        root = Path(tmp).resolve()
        select_receipt = publish_component(compiler, root/"select.spg.json",
                                           component(root/"components"/"release-export"/"selected.component.json"))
        index_receipt = publish_component(compiler, root/"index.spg.json", materialize(compiler, root/"content"))
        select, index = root/"release-export", root/"tar-digests"
        releases = {}
        exact, cache = {}, {}
        with Popen(["git", "-C", repository, "cat-file", "--batch"], stdin=PIPE, stdout=PIPE) as reader:
            for tag, folder in zip(TAGS, directories, strict=True):
                commit = TAGS[tag]
                assert git(repository, "rev-parse", f"{tag}^{{commit}}", capture_output=True, text=True).stdout.strip() == commit
                manifest = folder/"SHA256SUMS"
                assert hash_file(manifest) == APPROVED_MANIFESTS[tag]
                checksum = ["shasum", "-a", "256"] if sys.platform == "darwin" else ["sha256sum"]
                check = run([*checksum, "-c", manifest], cwd=folder, capture_output=True, check=True, timeout=15,
                            env={**os.environ, "LC_ALL": "C"})
                assert check.stdout.count(b": OK") == 2 and not check.stderr
                asset = folder/f"mizume-{tag.removeprefix('v')}-source.tar.gz"
                releases[tag] = (manifest, APPROVED_MANIFESTS[tag], asset)
                parsed, archive, report = stage_release(select, index, tag, *releases[tag], root/(tag+"-reference"), TAR_LIMIT)
                independent, metadata = native_expected(archive)
                assert report == independent
                observed(rust, archive, root/"rust.tsv", independent)
                git_objects, crlf = check_objects(repository, commit, reader, cache)
                # A Git tree tracks the executable bit. The public tar uses
                # Git's archive umask, and both archive readers verify its full mode.
                git_tree = {(path, mode & 0o100, size, digest) for path, (mode, size, digest) in git_objects.items()}
                archive_tree = {(path, mode & 0o100, size, digest) for path, (mode, size, digest) in parsed.items()}
                assert git_tree == archive_tree
                assert metadata["regular_files"] == len(parsed)
                exact[tag] = {"commit": commit, "checksum_manifest_sha256": hash_file(manifest), "asset_sha256": hash_file(asset),
                              "tar_bytes": archive.stat().st_size, "tar_sha256": hash_file(archive), "report_sha256": sha256(report).hexdigest(),
                              "regular_files": len(parsed), "crlf_paths": crlf, "entries_with_commit": len(report.splitlines()),
                              "observed_tar_modes": sorted({format(mode, "04o") for mode, _, _ in parsed.values()})}
            reader.stdin.close()
            assert reader.wait(timeout=10) == 0
        report = root/"public-difference.json"
        delta = publish_difference(select, index, releases, report)
        assert delta == git_changes(repository, TAGS)

        new_manifest, approved_manifest_digest, new_asset = releases["v0.4.0"]
        old_manifest, _, old_asset = releases["v0.3.0"]
        reject_second(select, index, releases, report, (new_manifest, approved_manifest_digest, old_asset), "sha256_mismatch")
        reject_second(select, index, releases, report, (old_manifest, approved_manifest_digest, root/"missing"),
                      "checksum manifest differs from its approved value")
        incomplete = root/"truncated.gz"
        incomplete.write_bytes(new_asset.read_bytes()[:-6])
        manifest = root/"approved-truncated.sha256"
        manifest.write_text(f"{hash_file(incomplete)}  {new_asset.name}\n")
        reject_second(select, index, releases, report, (manifest, hash_file(manifest), incomplete), "end-of-stream marker")
        reject_second(select, index, releases, report, releases["v0.4.0"],
                      "source tar exceeds its decompressed limit", limit=exact["v0.3.0"]["tar_bytes"])

        duplicate = root/"duplicate.tar.gz"
        with GzipFile(duplicate, "wb", mtime=0) as compressed:
            with tar_open(fileobj=compressed, mode="w|", format=PAX_FORMAT,
                          pax_headers={"comment": TAGS["v0.4.0"]}) as tar:
                for payload in (b"first", b"second"):
                    item = TarInfo("mizume-0.4.0-source/repeated.txt")
                    item.size = len(payload)
                    tar.addfile(item, BytesIO(payload))
        duplicate_manifest = root/"approved-duplicate.sha256"
        duplicate_manifest.write_text(f"{hash_file(duplicate)}  {new_asset.name}\n")
        reject_second(select, index, releases, report, (duplicate_manifest, hash_file(duplicate_manifest), duplicate),
                      "source tar contains a duplicate path")
        return {
            "compiler_sha256": hash_file(compiler), "rust_sha256": hash_file(rust),
            "releases": exact, "delta": {name: len(paths) for name, paths in delta.items()},
            "output_sha256": hash_file(report), "matches_git_diff": True,
            "retained_conditions": {"select": len(select_receipt["verified_requirements"]), "index": len(index_receipt["verified_requirements"])},
            "decompressed_limit": TAR_LIMIT, "duplicate_member_rejected": True,
            "approved_manifest_copy_is_hashed_before_use": True,
            "previous_report_preserved_for_failed_second_archive": [
                "wrong_digest", "manifest_approval_mismatch", "truncated_gzip", "decompressed_limit", "duplicate_member"],
        }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("compiler", "rust", "repository", "old_release_directory", "new_release_directory"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    print(json.dumps(verify(args.compiler, args.rust, args.repository,
                            [args.old_release_directory, args.new_release_directory]), indent=2))
