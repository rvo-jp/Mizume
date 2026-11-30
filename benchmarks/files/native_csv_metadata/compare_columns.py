"""Compare C buffer and Clang record entry points over identical native input."""
from argparse import ArgumentParser
import csv
from hashlib import file_digest
import json
from pathlib import Path
from statistics import median
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.native.native_process import measured

parser = ArgumentParser(description=__doc__)
parser.add_argument("work", type=Path)
parser.add_argument("mbta_stop_times", type=Path)
parser.add_argument("cta_stop_times", type=Path)
parser.add_argument("output", type=Path)
args = parser.parse_args()
root = args.work.resolve()
binaries = {name: root / f"direct/project-{name}" for name in ("buffer", "record")}

def fields(path, wanted):
    with path.open(encoding="utf-8-sig", newline="") as source:
        header=next(csv.reader(source,strict=True))
    return [str(header.index(name)+1) for name in wanted]

def verify_output(source,two_names,projection):
    with source.open(encoding="utf-8-sig", newline="") as raw, projection.open("rb") as generated:
        rows=csv.DictReader(raw,strict=True)
        count=0
        for row, actual in zip(rows,generated,strict=True):
            parts=actual.removesuffix(b"\n").split(b"\t")
            assert len(parts)==2,parts
            values=[next(csv.reader([part.decode()],strict=True),[""]) or [""] for part in parts]
            assert values==[[row[name]] for name in two_names], (count,values)
            count+=1
    return count

def compare(source,columns):
    args=[source,*fields(source,columns)]
    counts,shas={},{}
    with TemporaryDirectory(prefix="c-abi-readback-",dir=root) as temporary:
        for name, binary in binaries.items():
            output=Path(temporary)/name
            with output.open("wb") as target:
                trial=run([binary,*args],stdout=target,capture_output=False,timeout=45,check=True)
                assert trial.returncode==0
            with output.open("rb") as result:
                shas[name]=file_digest(result,"sha256").hexdigest()
            counts[name]=verify_output(source,columns,output)
        assert len(set(shas.values()))==len(set(counts.values()))==1
    measurements={name:[] for name in binaries}
    with open("/dev/null","wb") as sink:
        for index in range(8):
            names=list(binaries)
            for name in names if index%2==0 else reversed(names):
                code, elapsed=measured([binaries[name],*args],stdout=sink,timeout=45)
                assert code==0
                if index:
                    measurements[name].append({
                        "cpu_ms":1000*(elapsed["user_seconds"]+elapsed["system_seconds"]),
                        "wall_ms":elapsed["wall_ns"]/1_000_000,
                        "rss":elapsed["max_rss_bytes"],
                    })
    return dict(raw_output_sha256=shas["buffer"],rows=counts["buffer"], trials=measurements,
                medians={name:{key:median(row[key] for row in samples) for key in samples[0]}
                         for name,samples in measurements.items()})

answer = {
    name: compare(file.resolve(), ("trip_id", "stop_id"))
    for name, file in (("mbta_20250521", args.mbta_stop_times), ("cta", args.cta_stop_times))
}
args.output.write_text(json.dumps(answer, indent=2) + "\n")
print({name:result["medians"] for name,result in answer.items()})
