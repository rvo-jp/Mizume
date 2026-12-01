from argparse import ArgumentParser
from gzip import decompress
from pathlib import Path
import json
from subprocess import run
from tarfile import TarInfo, USTAR_FORMAT
from tempfile import TemporaryDirectory
import hashlib
parser=ArgumentParser(description="Compare the existing header reader with the shared-module version.")
parser.add_argument("original",type=lambda arg:Path(arg).resolve())
parser.add_argument("candidate",type=lambda arg:Path(arg).resolve())
parser.add_argument("published_inputs",type=Path)
args=parser.parse_args()
original,candidate=args.original,args.candidate

root=TarInfo("release")
root.type=b"5"
simple=TarInfo("release/path")
simple.mode=0o664
simple.size=16
header=simple.tobuf(format=USTAR_FORMAT)
excess=TarInfo("release/"+"a"*94+"/"+"b"*100)
body=b"sample"*2+b"data"+bytes(496)
padding=bytes(1024)
def change(index,replacement):
    updated=bytearray(header)
    updated[index:index+len(replacement)]=replacement
    updated[148:156]=b" "*8
    updated[148:156]=b"%06o\0 "%sum(updated)
    return bytes(updated)
def observe(binary,source,work):
    report=work/"report"
    report.write_bytes(b"prior\n")
    invocation=run([binary,source,report],env={"PATH":""},capture_output=True,timeout=15)
    return invocation.returncode,invocation.stdout,invocation.stderr,report.read_bytes()
samples={
    "regular":(header+body+padding,True),
    "valid_dir":(root.tobuf(format=USTAR_FORMAT)+padding,True),
    "2_zero_blocks":(bytes(1024),True),
    "32_zero_blocks":(bytes(16384),True),
    "33_zero_blocks":(bytes(16896),False),
    "non_zero_trailer":(bytes(1024)+b"x"+bytes(511),False),
    "one_zero_block":(bytes(512),False),
    "not_aligned":(bytes(1025),False),
    "prefix_used":(excess.tobuf(format=USTAR_FORMAT)+padding,True),
    "byte0_kind":(change(156,b"\0")+body+padding,True),
    "empty_name":(change(0,b"\0")+body+padding,False),
    "leading_slash":(change(0,b"/")+body+padding,True),
    "invalid_ascii":(change(2,b"\t")+body+padding,False),
    "plain_spaces":(change(2,b" ")+body+padding,True),
    "make_large":(change(124,b"00000001500\0")+body+padding,False),
    "invalid_mode":(change(100,b"0010000\0")+body+padding,False),
    "base_256_mode":(change(100,b"\x80"+bytes(6)+b"\x01")+body+padding,False),
    "incomplete_payload":(header+padding,False),
    "wrong_checksum":(header[:2]+b"X"+header[3:]+body+padding,False),
    "wrong_magic":(change(257,b"ustarX")+body+padding,False),
    "unknown_kind":(change(156,b"7")+body+padding,False),
    "pax_after_file":(header+body+change(156,b"g")+body+padding,False),
    "directory_payload":(change(156,b"5")+body+padding,False),
}
for version in ("0.3.0","0.4.0"):
    f=args.published_inputs/f"v{version}/mizume-{version}-source.tar.gz"
    samples["release_"+version]=(decompress(f.read_bytes()),True)
with TemporaryDirectory(prefix="mizume-raw-compatibility-") as d:
    work=Path(d)
    source=work/"source.tar"
    measurements={}
    for name,(data,valid) in samples.items():
        source.write_bytes(data)
        before=observe(original,source,work)
        after=observe(candidate,source,work)
        assert before==after,(name,before,after)
        assert (before[0]==0)==valid,(name,before)
        if not valid:
            assert before[3]==b"prior\n"
        measurements[name]={"successful":valid,"report_sha256":hashlib.sha256(before[3]).hexdigest()}
    print(json.dumps(measurements,indent=2))
