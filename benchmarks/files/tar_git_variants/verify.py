"""Replay the upgraded manifest and compare source archives with Git and two readers."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from subprocess import check_output, run
from tarfile import open as tar_open
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call

COMPONENT = Path("apps/tar-manifest/manifest.component.json")


def git(repo, *args, input=None, env=None):
    return check_output(["git", "-C", repo, *args], input=input, env=env)


def digest(path):
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def tree(repo, commit):
    rows = {}
    for item in filter(None, git(repo, "ls-tree", "-rz", commit).split(b"\0")):
        summary, name = item.split(b"\t", 1)
        mode, _, _ = summary.decode().split()
        rows[Path(name.decode())] = mode

    ancestry = {parent for name in rows for parent in (name, *name.parents) if parent.parts}
    inputs = b"".join(str(name).encode() + b"\0" for name in sorted(ancestry))
    attributes = git(repo, "check-attr", f"--source={commit}", "-z", "--stdin",
                     "export-ignore", input=inputs).split(b"\0")[:-1]
    excluded = {Path(name.decode()) for name, attr, value in
                zip(attributes[::3], attributes[1::3], attributes[2::3], strict=True)
                if attr == b"export-ignore" and value == b"set"}
    visible = {name.as_posix(): mode for name, mode in rows.items()
               if not any(parent in excluded for parent in (name, *name.parents))}
    return visible, len(rows) - len(visible)


def exam(binary, output, archive, repository, commit, prefix):
    rows = []
    observed_modes = {}
    with tar_open(archive, "r:") as tar:
        entries = list(tar)
        assert tar.pax_headers["comment"] == commit
        for member in entries:
            path = member.name.rstrip("/")
            is_root = path == prefix.rstrip("/")
            assert is_root or path.startswith(prefix)
            if not is_root:
                suffix = path.removeprefix(prefix)
                if member.isfile():
                    observed_modes[suffix] = "100755" if member.mode & 0o111 else "100644"
                elif member.issym():
                    observed_modes[suffix] = "120000"
                    assert git(repository, "show", f"{commit}:{suffix}").decode() == member.linkname
                else:
                    assert member.isdir()
            rows.append(f"{member.type.decode()}\t{member.mode}\t{member.size}\t{path}\n")
    archive_names = check_output(["bsdtar", "-tf", archive], text=True).splitlines()
    assert [name.rstrip("/") for name in archive_names] == [m.name.rstrip("/") for m in entries]
    paths, excluded = tree(repository, commit)
    gitlinks = {name for name, mode in paths.items() if mode == "160000"}
    directories = {m.name.removeprefix(prefix) for m in entries if m.isdir()}
    assert gitlinks <= directories
    assert observed_modes == {name: mode for name, mode in paths.items() if mode != "160000"}
    expected = (f"commit\t{commit}\n" + "".join(rows)).encode()
    result = run([binary, archive, output], capture_output=True, timeout=15)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b""), result
    assert output.read_bytes() == expected
    return dict(
        archive_sha256=digest(archive), archive_bytes=archive.stat().st_size,
        manifest_bytes=len(expected), manifest_sha256=sha256(expected).hexdigest(),
        archive_members=len(entries), regular_files=sum(e.isfile() for e in entries),
        symbolic_links=sum(e.issym() for e in entries), gitlinks=len(gitlinks),
        git_tree_match=True, git_export_ignored=excluded, git_commit=commit,
        python_tarfile_tuple_match=True, libarchive_order_match=True,
    )


def format_sha256_fixture(folder):
    checkout = folder / "sha256-object-repo"
    checkout.mkdir()
    git(checkout, "init", "--quiet", "--object-format=sha256")
    (checkout / "file.txt").write_bytes(b"logical input\n")
    (checkout / "ref").symlink_to("file.txt")
    git(checkout, "add", "file.txt", "ref")
    date = "1764547200 +0000"
    env = dict(os.environ, GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    git(checkout, "-c", "user.name=Mizume Research", "-c", "user.email=research@example.invalid",
        "commit", "--quiet", "-m", "Use a SHA-256 object ID", env=env)
    commit = git(checkout, "rev-parse", "HEAD").strip().decode("ascii")
    assert len(commit) == 64
    archive = folder / "sha256-object.tar"
    git(checkout, "archive", "--format=tar", "--prefix=fixture/", f"--output={archive}", commit)
    return archive, checkout, commit, "fixture/"


def verify(compiler, baseline_commit, packages):
    with TemporaryDirectory(prefix="mizume-tar-profile-") as name:
        folder = Path(name).resolve()
        candidate = folder / "candidate"
        candidate.mkdir()
        old = folder / "old"
        old.mkdir()
        original = folder / "tar-manifest" / COMPONENT.name
        original.parent.mkdir()
        original.write_bytes(git(ROOT, "show", f"{baseline_commit}:{COMPONENT}"))
        old_graph = old / "manifest.spg.json"
        old_receipt = publish_component(compiler, old_graph, original)
        new_graph = candidate / "manifest.spg.json"
        new_receipt = publish_component(compiler, new_graph, ROOT / COMPONENT)
        original_graph, current_graph = [json.loads(f.read_bytes()) for f in (old_graph, new_graph)]

        old_nodes, new_nodes = original_graph["nodes"], current_graph["nodes"]
        assert set(old_nodes) <= set(new_nodes)
        for identity, node in old_nodes.items():
            if node["kind"] == "requirement":
                assert node == new_nodes[identity], identity
        changes = [dict(op="replace", id=int(identity), node=node) for identity, node in new_nodes.items()
                   if identity in old_nodes and node != old_nodes[identity]]
        inserts = [dict(op="insert", node=node) for identity, node in new_nodes.items() if identity not in old_nodes]
        git(old, "init", "--quiet")
        git(old, "add", old_graph.name)
        git(old, "-c", "user.name=Mizume Research", "-c", "user.email=research@example.invalid",
            "commit", "--quiet", "-m", "Approve the first native manifest")
        reference = git(old, "rev-parse", "HEAD").strip().decode("ascii")
        answer, receipt = call(compiler, old_graph, "deliver", dict(
            revision=original_graph["revision"], output="revised-tar-manifest", edits=changes+inserts,
            preserve_from=reference))
        assert not answer["isError"] and receipt["artifact"]["status"] == "published", receipt
        assert len(receipt["verified_requirements"]) == len(new_receipt["verified_requirements"])
        assert json.loads(old_graph.read_bytes())["nodes"] == new_nodes
        binary = old / "revised-tar-manifest"
        results = {}
        for archive, repository, commit, prefix in [*packages, format_sha256_fixture(folder)]:
            results[archive.name] = exam(binary, folder / "manifest.tsv", archive, repository, commit, prefix)
        return {
            "compiler_binary_sha256": digest(compiler), "binary_sha256": digest(binary),
            "old_verified_requirements": len(old_receipt["verified_requirements"]),
            "new_verified_requirements": len(receipt["verified_requirements"]),
            "changed_nodes": len(changes), "added_nodes": len(inserts), "retained_ids": True,
            "packages": results,
        }


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("baseline_commit")
    parser.add_argument("--archive", nargs=4, metavar=("TAR", "REPO", "COMMIT", "PREFIX"), action="append", required=True)
    args = parser.parse_args()
    packages = [(Path(archive).resolve(), Path(repository).resolve(), commit, prefix)
                for archive, repository, commit, prefix in args.archive]
    print(json.dumps(verify(args.compiler.resolve(), args.baseline_commit, packages), indent=2))


if __name__ == "__main__":
    main()
