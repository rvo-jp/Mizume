"""Score a native release-diff artifact outside its construction worktree."""

from argparse import ArgumentParser
from collections import Counter
from gzip import compress
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tarfile import REGTYPE
from tempfile import TemporaryDirectory

from benchmarks.files.public_release_content.verify import APPROVED_MANIFESTS
from benchmarks.files.verified_release_cli.compare_reference import Attachment, controlled_pair, fixture
from benchmarks.files.verified_release_cli.diff import expected_report
from benchmarks.files.verified_release_cli.diff_index import ROWS_PER_SIDE, REPORT_LIMIT
from benchmarks.native.verified_gzip_range.verify import ASSET_SHA

PRIOR = b"prior accepted report\n"


def native(binary, old, new, output, *, error=None, expected_exit=65):
    output.write_bytes(PRIOR)
    reply=run(
        [binary,*old.argv(),*new.argv(),output],cwd=output.parent,
        env={"PATH":""},capture_output=True,timeout=25,
    )
    if error is None:
        assert (reply.returncode,reply.stdout,reply.stderr)==(0,b"",b""),reply
        value=output.read_bytes()
        assert value==expected_report(old,new).encode()
        rows=value.decode().splitlines()[3:]
        return {"report_sha256":sha256(value).hexdigest(),"report_bytes":len(value),
                "changes":dict(Counter(row.split("\t",1)[0] for row in rows))}
    assert reply.returncode==expected_exit and reply.stdout==b"" and output.read_bytes()==PRIOR,reply
    if error:
        assert json.loads(reply.stderr)=={"error":error},reply
    return True


def unexpected_asset(folder, identity, data):
    folder.mkdir(parents=True,exist_ok=True)
    file=folder/(identity+".tar.gz")
    file.write_bytes(data)
    digest=sha256(data).hexdigest()
    checksum=f"{digest}  {file.name}\n".encode()
    manifest=folder/"SHA256SUMS"
    manifest.write_bytes(checksum)
    return Attachment(manifest,file.name,file,sha256(checksum).hexdigest(),digest)


def verify(binary, inputs, *, maximum_profile=False):
    with TemporaryDirectory(prefix="mizume-release-diff-check-") as temp:
        temp=Path(temp).resolve()
        cases={}
        sources=[]
        for release, pin in APPROVED_MANIFESTS.items():
            directory=inputs/release
            sums=directory/"SHA256SUMS"
            name=f"mizume-{release[1:]}-source.tar.gz"
            gzip=directory/name
            assert sha256(sums.read_bytes()).hexdigest()==pin
            assert sha256(gzip.read_bytes()).hexdigest()==ASSET_SHA[name]
            sources.append(Attachment(sums,name,gzip,pin,ASSET_SHA[name]))
        output=temp/"report.tsv"
        cases["public_versions"]=native(binary,*sources,output)
        assert cases["public_versions"]["changes"]=={"A":28,"M":33}
        first,last,duplicate=controlled_pair(temp)
        cases["ordered_changes"]=native(binary,first,last,output)
        assert cases["ordered_changes"]["changes"]=={"A":2,"D":2,"M":3}
        cases["duplicate_old"]=native(binary,duplicate,last,output,error="duplicate_archive_path")
        cases["duplicate_new"]=native(binary,first,duplicate,output,error="duplicate_archive_path")
        wrong=Attachment(last.manifest,last.name,first.gzip,last.manifest_sha256,last.payload_sha256)
        cases["wrong_new_payload"]=native(binary,first,wrong,output,error="sha256_mismatch")
        wrong=Attachment(last.manifest,last.name,temp/"missing-gzip","0"*64,last.payload_sha256)
        cases["wrong_manifest_precedes_missing_payload"]=native(binary,first,wrong,output,error="manifest_approval_mismatch")
        malformed=unexpected_asset(temp/"truncated","later",last.gzip.read_bytes()[:-1])
        cases["approved_truncated_gzip"]=native(binary,first,malformed,output,error="invalid_source_tar")
        bad_prefix=unexpected_asset(temp/"prefix","renamed",last.gzip.read_bytes())
        cases["mismatched_archive_prefix"]=native(binary,first,bad_prefix,output,error="invalid_archive_list")
        if maximum_profile:
            cap=unexpected_asset(temp/"limit","expanded",compress(bytes((64<<20)+1),mtime=0))
            cases["expanded_limit_exceeded"]=native(binary,first,cap,output,error="invalid_source_tar")
            old_more,new_more=(fixture(temp/side,side,[(
                "p"*150 + "/" + side[0]+"a"*94+f"{i:05}",0o755,REGTYPE,b"",)
                for i in range(ROWS_PER_SIDE-1,-1,-1) if i>0]) for side in ("left","rght"))
            cases["maximum_indexed_rows"]=native(binary,old_more,new_more,output)
            max_rows=cases["maximum_indexed_rows"]
            assert max_rows["changes"]=={"D":ROWS_PER_SIDE-1,"A":ROWS_PER_SIDE-1}
            assert max_rows["report_bytes"]<=REPORT_LIMIT
            excess=fixture(temp/"over","over",[
                (str(i),0o644,REGTYPE,b"") for i in range(ROWS_PER_SIDE)
            ])
            cases["indexed_row_limit_exceeded"]=native(
                binary,first,excess,output,error="invalid_source_tar",
            )
    return {"artifact_sha256":sha256(binary.read_bytes()).hexdigest(),"checks":cases}


if __name__ == "__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("binary",type=lambda arg:Path(arg).resolve())
    p.add_argument("inputs",type=lambda arg:Path(arg).resolve())
    p.add_argument("--maximum-profile",action="store_true")
    args=p.parse_args()
    print(json.dumps(verify(args.binary,args.inputs,maximum_profile=args.maximum_profile),indent=2))
