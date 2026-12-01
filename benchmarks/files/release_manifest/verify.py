"""Exercise checksum-selected publication against the two public preview assets."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from select import select
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.support import call

from .construct import component, LINE_LIMIT, MANIFEST_LIMIT


PRIOR = b"previous output\n"
V03_SUMS = "771594f8f04615bf1c5f8d0984d774aa38489438dd558823513d5c9826548797"


def digest(path):
    with path.open("rb") as binary:
        return file_digest(binary, "sha256").hexdigest()


def invoke(program, manifest, name, source, destination, *, data=None, error=None,
           status=65, existing=True):
    if existing:
        destination.write_bytes(PRIOR)
    else:
        destination.unlink(missing_ok=True)
    reply = run([program,manifest,name,source,destination], input=data, capture_output=True, timeout=15)
    diagnostic = b"" if error is None else json.dumps(dict(error=error),separators=(",",":")).encode()+b"\n"
    assert (reply.returncode,reply.stdout,reply.stderr) == (0 if error is None else status,b"",diagnostic), reply
    if error is not None:
        if existing:
            assert destination.read_bytes()==PRIOR
        else:
            assert not destination.exists()


def sized_manifest(base, expected, size):
    result = bytearray(base)
    while len(result) < size:
        remaining = size - len(result)
        width = min(LINE_LIMIT+1, remaining)
        if remaining > width and remaining-width < 79:
            width = remaining-79
        assert 79 <= width <= LINE_LIMIT+1
        key = f"asset-{len(result):05d}".ljust(width-67,"x")
        result.extend(f"{expected}  {key}\n".encode())
    assert len(result)==size
    return bytes(result)


def limited_payload(compiler, graph):
    saved = json.loads(graph.read_bytes())
    (identity, policy), = ((int(i),n) for i,n in saved["nodes"].items() if n.get("publish_output_on_success"))
    (_, _, input_arg, _) = saved["nodes"][str(saved["entry"])]["params"]
    revised = 0
    for item in policy["file_read_limits"]:
        if item.get("parameter")==input_arg:
            item["max_bytes"]=513
            revised+=1
    assert revised==2
    (fold_id, fold), = ((int(i),node) for i,node in saved["nodes"].items()
                         if node.get("kind")=="fold_file" and node.get("stdin_max_bytes") is not None)
    fold["stdin_max_bytes"]=513
    reply,receipt=call(compiler,graph,"deliver",dict(
        revision=saved["revision"],output="small-payload",
        edits=[dict(op="set_requirement_retained",id=identity,retained=False),
               dict(op="replace",id=identity,node=policy),
               dict(op="replace",id=fold_id,node=fold)]))
    assert not reply["isError"] and receipt["artifact"]["status"]=="published",receipt
    return graph.parent/"small-payload"


def verify_file_opens(root, program, sums, changed, name, payload, target):
    trace = root / "opens"
    for manifest, expected_status, should_open in ((changed,65,False),(sums,0,True)):
        target.write_bytes(PRIOR)
        result = run(["strace","-qq","-s","4096","-e","trace=open,openat","-o",trace,program,manifest,
                      name,payload,target], capture_output=True, timeout=15)
        assert result.returncode == expected_status, result
        seen = trace.read_text().splitlines()
        manifest_opens = [i for i,line in enumerate(seen) if f'"{manifest}"' in line]
        payload_opens = [i for i,line in enumerate(seen) if f'"{payload}"' in line]
        assert len(manifest_opens) == 1
        if should_open:
            assert len(payload_opens) == 1 and manifest_opens[0] < payload_opens[0]
            assert digest(target) == digest(payload)
        else:
            assert not payload_opens and target.read_bytes() == PRIOR
    return True


def verify(compiler, assets, trace_opens):
    sums = assets/"SHA256SUMS"
    assert digest(sums)==V03_SUMS
    checks = {}
    expected = dict(tuple(reversed(line.split("  ",1))) for line in sums.read_text().splitlines())
    assert len(expected)==2
    with TemporaryDirectory(prefix="mizume-release-manifest-") as folder:
        root=Path(folder).resolve()
        source=component(root/"components"/"release-export"/"checked.component.json")
        graph=root/"release.spg.json"
        receipt=publish_component(compiler,graph,source)
        program=root/"release-export"
        target=root/"target"
        packages={}
        for name,value in expected.items():
            asset=assets/name
            assert digest(asset)==value
            for use_input,data in ((asset,None),("-",asset.read_bytes())):
                invoke(program,sums,name,use_input,target,data=data)
                assert digest(target)==value and target.stat().st_size==asset.stat().st_size
            packages[name]=dict(sha256=value,bytes=asset.stat().st_size)
        (name,value),(other,_) = expected.items()
        real=assets/name
        for exists in (True,False):
            invoke(program,sums,name,assets/other,target,error="sha256_mismatch",existing=exists)
        checks["wrong_valid_asset_keeps_destination_or_leaves_it_absent"]=True

        changed=root/"modified.sha256"
        text=sums.read_bytes()
        changed.write_bytes(text + f"{value}  {name}\n".encode())
        invoke(program,changed,name,root/"missing",target,error="manifest_name_duplicate")
        changed.write_bytes(text+b"malformed later row\n")
        fifo=root/"must-not-open"
        os.mkfifo(fifo)
        invoke(program,changed,name,fifo,target,error="invalid_sha256_manifest")
        invoke(program,sums,"../claimed",fifo,target,error="invalid_manifest_name")
        invoke(program,sums,"not-in-manifest",fifo,target,error="manifest_name_not_found")
        checks["invalid_duplicate_and_missing_keys_take_diagnostic_priority"]=True
        if trace_opens:
            checks["system_calls_verify_manifest_precedes_payload_open"]=verify_file_opens(
                root,program,sums,changed,name,real,target)

        for count in (MANIFEST_LIMIT, MANIFEST_LIMIT+1):
            changed.write_bytes(sized_manifest(text,value,count))
            error=None if count==MANIFEST_LIMIT else "limit_reached"
            invoke(program,changed,name,real,target,error=error)
            if error is None:
                assert digest(target)==value
        checks["manifest_bytes_allowed_then_refused"]=[MANIFEST_LIMIT,MANIFEST_LIMIT+1]

        target.write_bytes(PRIOR)
        with Popen([program,sums,name,"-",target],stdin=PIPE,stdout=PIPE,stderr=PIPE) as pipe:
            pipe.stdin.write(real.read_bytes())
            pipe.stdin.flush()
            assert not select([pipe.stdout],[],[],0.15)[0] and target.read_bytes()==PRIOR
            out,err=pipe.communicate(timeout=15)
        assert (pipe.returncode,out,err)==(0,b"",b"") and digest(target)==value
        checks["open_stdin_keeps_destination_until_eof"]=True

        small=limited_payload(compiler,graph)
        for count in (513,514):
            raw=bytes((i*3+71)%256 for i in range(count))
            changed.write_text(f"{sha256(raw).hexdigest()}  {name}\n")
            error=None if count==513 else "limit_reached"
            path=root/"local"
            path.write_bytes(raw)
            for origin,data in ((path,None),("-",raw)):
                invoke(small,changed,name,origin,target,data=data,error=error)
                if error is None:
                    assert target.read_bytes()==raw
        checks["payload_boundary_file_and_stdin"]=[513,514]
        return {
            "compiler_sha256":digest(compiler),
            "component_sha256":digest(source),
            "native_sha256":digest(program),
            "manifest_sha256":digest(sums),
            "retained_examples":len(receipt["verified_requirements"]),
            "public_attachments_from_file_and_stdin":packages,
            "additional":checks,
        }


if __name__ == "__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("release",type=Path)
    parser.add_argument("--trace-opens",action="store_true",help="verify named opens using Linux strace")
    args=parser.parse_args()
    print(json.dumps(verify(args.compiler.resolve(),args.release.resolve(),args.trace_opens),indent=2))
