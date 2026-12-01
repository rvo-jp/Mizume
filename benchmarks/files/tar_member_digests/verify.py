"""Compare per-member digests for real Git source archives and retained output."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
from shutil import copyfile
from statistics import median
from subprocess import run
from tarfile import TarInfo, USTAR_FORMAT, open as tar_open
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import call

from .construction import materialize

PREVIOUS = b"previous manifest\n"


def hash_file(path):
    with path.open("rb") as source:
        return file_digest(source,"sha256").hexdigest()


def native_expected(path):
    empty_files = files = 0
    payload = 0
    rows = []
    with tar_open(path,"r:") as archive:
        for member in archive:
            digest = "-"
            if member.isfile():
                files += 1
                payload += member.size
                empty_files += member.size == 0
                with archive.extractfile(member) as block:
                    digest = file_digest(block,"sha256").hexdigest()
            archive_path = member.name.rstrip("/") if member.isdir() else member.name
            rows.append(f"{member.type.decode()}\t{member.mode}\t{member.size}\t{archive_path}\t{digest}\n")
        if commit := archive.pax_headers.get("comment"):
            rows.insert(0,f"commit\t{commit}\n")
    return "".join(rows).encode(), dict(regular_files=files,empty_files=empty_files,payload_bytes=payload)


def observed(program, archive, manifest, expected):
    manifest.write_bytes(PREVIOUS)
    result = run([program,archive,manifest],capture_output=True,timeout=15)
    assert (result.returncode,result.stdout,result.stderr)==(0,b"",b""),result
    assert manifest.read_bytes()==expected
    return manifest.read_bytes()


def mutation(only, scratch, archive, expected):
    with tar_open(archive) as source:
        member = next(x for x in source if x.isfile() and x.size > 1)
        offset = member.offset_data
    changed = scratch/"changed.tar"
    copyfile(archive,changed)
    with changed.open("r+b") as output:
        output.seek(offset)
        original = output.read(1)
        output.seek(offset)
        output.write(bytes((original[0]^1,)))
    reference, _ = native_expected(changed)
    data = observed(only,changed,scratch/"changes.tsv",reference)
    rows, baseline = data.splitlines(), expected.splitlines()
    changed_rows = [(a,z) for a,z in zip(rows,baseline,strict=True) if a!=z]
    (before, after), = changed_rows
    left, oldhash = before.rsplit(b"\t",1)
    right, newhash = after.rsplit(b"\t",1)
    assert left == right and oldhash != newhash and left.endswith(member.name.encode())
    return {"changed_rows":len(changed_rows),"payload_name":member.name}


def windows(root, programs):
    archive_path = root/"boundary.tar"
    lengths = (0, 55, 56, 63, 64, 65, 32767, 32768, 32769, 32823, 32824)
    with tar_open(archive_path,"w",format=USTAR_FORMAT) as archive:
        for length in lengths:
            payload = bytes(((i * 13 + 11) % 255) for i in range(length))
            member = TarInfo(f"entry_{length}")
            member.size = length
            archive.addfile(member,BytesIO(payload))
    expected,_ = native_expected(archive_path)
    for program in programs.values():
        observed(program,archive_path,root/"boundary.tsv",expected)
    return len(lengths)


def budget(compiler, graph, result, archive):
    before = json.loads(graph.read_bytes())
    ((identity, rule),) = ((int(i), n) for i,n in before["nodes"].items() if n.get("file_read_limits"))
    rule["file_read_limits"][0]["max_bytes"] = 4 << 20
    edits = [
        dict(op="set_requirement_retained",id=identity,retained=False),
        dict(op="replace",id=identity,node=rule),
    ]
    reply, receipt = call(compiler,graph,"deliver",
                          dict(revision=before["revision"],edits=edits,output="budget-limited"))
    assert not reply["isError"] and receipt["artifact"]["status"]=="published",receipt
    result.write_bytes(PREVIOUS)
    limited = run([graph.parent/"budget-limited",archive,result],capture_output=True,timeout=15)
    assert (limited.returncode,limited.stdout,result.read_bytes())==(65,b"",PREVIOUS),limited


def compare(compiler, rust, sources, repeat):
    with TemporaryDirectory(prefix="mizume-tar-content-") as folder:
        root = Path(folder).resolve()
        graph = root/"input.spg.json"
        receipt=publish_component(compiler,graph,materialize(compiler, root / "component"))
        product=root/"tar-digests"
        target=root/"manifest.tsv"
        programs={"mizume":product}
        if rust:
            programs["rust_tar_sha2"]=rust
        outcomes={}
        largest=max(sources,key=lambda source:source.stat().st_size)
        for source in sources:
            expected, metadata=native_expected(source)
            samples={name:[] for name in programs}
            for index in range(repeat+1):
                names=list(programs)
                offset=index % len(names)
                for name in names[offset:]+names[:offset]:
                    target.write_bytes(PREVIOUS)
                    stdout, stderr=root/"stdout", root/"stderr"
                    with stdout.open("wb") as out, stderr.open("wb") as err:
                        code, usage=measured([programs[name],source,target],stdout=out,stderr=err)
                    assert (code,stdout.read_bytes(),stderr.read_bytes())==(0,b"",b"")
                    assert target.read_bytes()==expected
                    if index:
                        samples[name].append(usage)
            if source==largest:
                changed=mutation(product,root,source,expected)
            outcomes[source.name]=dict(
                archive_bytes=source.stat().st_size, archive_sha256=hash_file(source),
                manifest_sha256=sha256(expected).hexdigest(), manifest_bytes=len(expected),
                **metadata,
                performance={name:dict(
                    cpu_ms=median(1000*(r["user_seconds"]+r["system_seconds"]) for r in items),
                    wall_ms=median(r["wall_ns"] for r in items)/1e6,
                    rss_bytes=median(r["max_rss_bytes"] for r in items), runs=items)
                    for name,items in samples.items()},
            )
        block_ends = windows(root,programs)
        budget(compiler,graph,target,largest)
        return dict(repeat=repeat,source_limit=64 << 20,max_borrowed_chunk=32768,
                    retained_examples=len(receipt["verified_requirements"]), boundary_shapes=block_ends,
                    binary_sha256={name:hash_file(path) for name,path in programs.items()},
                    compiler_sha256=hash_file(compiler),
                    comparable_payload_change=changed, narrowed_budget_retained=True,
                    workloads=outcomes)


def main():
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=Path)
    p.add_argument("sources",type=Path,nargs="+")
    p.add_argument("--rust",type=Path)
    p.add_argument("--repeat",type=int,default=7)
    args=p.parse_args()
    if args.repeat < 1:
        p.error("repeat must be positive")
    print(json.dumps(compare(args.compiler,args.rust,args.sources,args.repeat),indent=2))


if __name__=="__main__":
    main()
