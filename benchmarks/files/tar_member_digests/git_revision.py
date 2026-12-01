"""Check source-archive digests and release changes against Git objects."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component

from .construction import materialize
from .verify import hash_file, observed

PREFIX = "git-src/"
TAGS = {
    "v2.51.1": "81f86aacc4eb74cdb9c2c8082d36d2070c666045",
    "v2.52.0": "9a2fb147f2c61d0cab52c883e7e26f5b7948e3ed",
}


def git(repository, *arguments, **options):
    return run(["git","-C",repository,*arguments], check=True, timeout=30, **options)


def check_objects(repository, commit, reader, cache):
    entries = git(repository,"ls-tree","--full-tree","-rz",commit,capture_output=True).stdout
    ordinary = {}
    for line in entries.split(b"\0"):
        if not line:
            continue
        meta, raw_path = line.split(b"\t",1)
        mode, kind, object_id = meta.split(b" ")
        if kind != b"blob" or mode == b"120000":
            continue
        ordinary[raw_path] = (int(mode,8) & 0o777, object_id)
    attrs = git(repository,"check-attr",f"--source={commit}","-z","--stdin","eol",
                input=b"\0".join(ordinary)+b"\0",capture_output=True).stdout
    attrs = iter(attrs.split(b"\0")[:-1])
    crlf = {path for path,_,value in zip(attrs,attrs,attrs,strict=True) if value==b"crlf"}
    values = {}
    for raw_path,(mode,object_id) in ordinary.items():
        convert_lines = raw_path in crlf
        cached = (object_id,convert_lines)
        if cached not in cache:
            reader.stdin.write(object_id + b"\n")
            reader.stdin.flush()
            reported, classification, length = reader.stdout.readline().strip().split(b" ")
            assert reported == object_id and classification == b"blob"
            content = reader.stdout.read(int(length))
            assert len(content) == int(length) and reader.stdout.read(1) == b"\n"
            if convert_lines:
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            cache[cached] = (len(content), sha256(content).hexdigest())
        size, digest = cache[cached]
        values[raw_path.decode("ascii")] = (mode, size, digest)
    return values, len(crlf)


def listed_regulars(report, commit, prefix=PREFIX):
    header, *rows = report.decode("ascii").splitlines()
    assert header == "commit\t" + commit
    entries = {}
    for line in rows:
        role, mode, size, path, digest = line.split("\t")
        if role != "0":
            continue
        assert path.startswith(prefix)
        name = path.removeprefix(prefix)
        assert name not in entries
        entries[name] = (int(mode), int(size), digest)
    return entries


def changes(before, after):
    common = before.keys() & after.keys()
    return {
        "added_regular_files": after.keys() - before.keys(),
        "removed_regular_files": before.keys() - after.keys(),
        "different_content": {name for name in common if before[name][2] != after[name][2]},
        "different_mode": {name for name in common if before[name][0] != after[name][0]},
    }


def git_changes(repository, tags=TAGS):
    before, after = tags.values()
    raw = git(repository,"diff","--raw","-z","--no-renames",before,after,
              capture_output=True).stdout
    records = iter(raw.split(b"\0")[:-1])
    out = {key:set() for key in changes({}, {})}
    modes = (b"100644", b"100755")
    for metadata,path in zip(records,records,strict=True):
        old_mode,new_mode,old_id,new_id,_ = metadata[1:].split(b" ")
        name = path.decode("ascii")
        if old_mode in modes and new_mode in modes:
            if old_id != new_id:
                out["different_content"].add(name)
            if old_mode != new_mode:
                out["different_mode"].add(name)
        elif old_mode in modes:
            out["removed_regular_files"].add(name)
        elif new_mode in modes:
            out["added_regular_files"].add(name)
    return out


def verify(compiler, rust, repository):
    with TemporaryDirectory(prefix="mizume-git-release-audit-") as folder:
        root = Path(folder).resolve()
        graph = root / "signature.spg.json"
        receipt = publish_component(compiler, graph, materialize(compiler, root / "component"))
        mizume = root / "tar-digests"
        outcomes, actual, cache = {}, [], {}
        with Popen(["git","-C",repository,"cat-file","--batch"],stdin=PIPE,stdout=PIPE) as reader:
            for tag, commit in TAGS.items():
                assert git(repository,"rev-parse",tag+"^{commit}",capture_output=True,
                           text=True).stdout.strip() == commit
                archive = root / (tag+".tar")
                with archive.open("wb") as stream:
                    git(repository,"-c","tar.umask=0022","archive","--format=tar",
                        "--prefix="+PREFIX,commit,stdout=stream)
                report = root / "members.tsv"
                done = run([mizume,archive,report],capture_output=True,timeout=30)
                assert (done.returncode,done.stdout,done.stderr) == (0,b"",b""), done
                manifest = report.read_bytes()
                parsed = listed_regulars(manifest,commit)
                source, exported_crlf = check_objects(repository,commit,reader,cache)
                assert parsed == source, (tag, set(parsed)^set(source),
                    [name for name in parsed.keys() & source.keys() if parsed[name] != source[name]][:10])
                observed(rust,archive,root/"independent-rust.tsv",manifest)
                actual.append(parsed)
                outcomes[tag] = {
                    "commit":commit,"archive_sha256":hash_file(archive),"archive_bytes":archive.stat().st_size,
                    "manifest_sha256":sha256(manifest).hexdigest(),"regular_files_matched":len(parsed),
                    "regular_files_exported_with_crlf":exported_crlf,
                }
            reader.stdin.close()
            assert reader.wait(timeout=10) == 0
        modified = changes(*actual)
        assert modified == git_changes(repository)
        return {
            "compiler_sha256":hash_file(compiler),
            "retained_examples":len(receipt["verified_requirements"]),
            "rust_artifact_sha256":hash_file(rust),
            "mizume_artifact_sha256":hash_file(mizume),
            "blob_presentations_hashed":len(cache),
            "releases":outcomes,
            "changes":{name:len(paths) for name,paths in modified.items()},
        }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("compiler","rust","repository"):
        parser.add_argument(name,type=lambda value:Path(value).resolve())
    arguments = parser.parse_args()
    print(json.dumps(verify(arguments.compiler,arguments.rust,arguments.repository),indent=2))
