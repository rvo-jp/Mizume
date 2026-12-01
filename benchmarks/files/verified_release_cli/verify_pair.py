"""Check the two-source staging route independently of the comparison code."""
from argparse import ArgumentParser
from gzip import decompress
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.public_release_content.verify import APPROVED_MANIFESTS
from benchmarks.files.tar_member_digests.verify import native_expected


def verify(binary, inputs):
    sides = []
    with TemporaryDirectory(prefix="mizume-release-pair-") as temp:
        temp = Path(temp).resolve()
        lengths = []
        for release in APPROVED_MANIFESTS:
            directory = inputs/release
            sums = directory/"SHA256SUMS"
            pin = APPROVED_MANIFESTS[release]
            assert sha256(sums.read_bytes()).hexdigest() == pin
            name = f"mizume-{release[1:]}-source.tar.gz"
            payload = directory/name
            sides.append([sums,pin,name,payload])
            tar = temp/"archive.tar"
            tar.write_bytes(decompress(payload.read_bytes()))
            expected,_=native_expected(tar)
            lengths.append(len(expected))
        left,right=sides
        out=temp/"report"
        success=run([binary,*left,*right,out],capture_output=True,timeout=15)
        assert (success.returncode,success.stdout,success.stderr)==(0,b"",b""),success
        assert out.read_text()==f"{lengths[0]}\n{lengths[1]}\n"
        cases={
            "wrong_second_sums": ([right[0],"0"*64,*right[2:]],65, b'{"error":"manifest_approval_mismatch"}\n'),
            "wrong_second_payload": ([*right[:3],left[3]],65,b'{"error":"sha256_mismatch"}\n'),
        }
        for _,(arguments,code,diagnostic) in cases.items():
            out.write_bytes(b"previous report\n")
            failed=run([binary,*left,*arguments,out],capture_output=True,timeout=15)
            assert (failed.returncode,failed.stdout,failed.stderr)==(code,b"",diagnostic),failed
            assert out.read_bytes()==b"previous report\n"
    return {"binary_sha256":sha256(binary.read_bytes()).hexdigest(),"list_lengths":lengths,
            "kept_prior_output":list(cases)}


if __name__ == "__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("binary",type=lambda arg:Path(arg).resolve())
    p.add_argument("inputs",type=lambda arg:Path(arg).resolve())
    args=p.parse_args()
    print(json.dumps(verify(args.binary,args.inputs),indent=2))
