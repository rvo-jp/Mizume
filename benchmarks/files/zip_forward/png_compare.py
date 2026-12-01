"""Exercise the real PNG exporter with the same CRC peers."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from struct import unpack_from
from tempfile import TemporaryDirectory
from zlib import crc32

from benchmarks.files.components import publish_component
from benchmarks.native.native_process import measured
from benchmarks.support import ROOT


def inspect(path):
    data = path.read_bytes()
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    offset, chunks = 8, []
    while offset < len(data):
        length, name = unpack_from(">I4s", data, offset)
        end = offset + 8 + length
        actual, = unpack_from(">I", data, end)
        assert actual == crc32(data[offset+4:end])
        chunks.append(name.decode("ascii"))
        offset = end + 4
    assert offset == len(data) and chunks[0] == "IHDR" and chunks[-1] == "IEND"
    return data, chunks


def control(compilers, source, count):
    expected, chunks = inspect(source)
    with TemporaryDirectory(prefix="mizume-png-crc-") as cwd:
        workspace = Path(cwd).resolve()
        target = workspace / "verified.png"
        stdout, stderr = workspace/"out", workspace/"err"
        binaries, receipts = {}, {}
        for label, compiler in compilers.items():
            folder = workspace/label
            folder.mkdir()
            result = publish_component(compiler, folder/"png.spg.json",
                                       ROOT/"apps/png-export/export.component.json")
            binaries[label] = folder/"png-export"
            receipts[label] = result.get("crc32_builtin")
        data = {label:[] for label in binaries}
        previous_report = None
        for index in range(count+1):
            names = list(binaries)
            offset = index % len(names)
            for label in names[offset:] + names[:offset]:
                target.write_bytes(b"previous output")
                with stdout.open("wb") as out, stderr.open("wb") as err:
                    status, measured_times = measured([binaries[label], source, target],
                                                       stdout=out, stderr=err)
                assert status == 0 and not stderr.read_bytes()
                assert target.read_bytes() == expected
                report = json.loads(stdout.read_bytes())
                if previous_report is None:
                    previous_report = report
                assert report == previous_report
                if index:
                    data[label].append(measured_times)
        return dict(
            input_sha256=sha256(expected).hexdigest(), length=len(expected), independent_crc_chunks=chunks,
            checksum_implementations=receipts, same_png_and_report=True,
            cpu_ms={key:median(1000*(r["user_seconds"]+r["system_seconds"]) for r in runs)
                    for key,runs in data.items()}, runs=data,
        )


def main():
    parser = ArgumentParser(description=__doc__)
    for name in ("prior","table","dispatch","png"):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    methods = {key: getattr(args,key).resolve() for key in ("prior","table","dispatch")}
    print(json.dumps(control(methods,args.png.resolve(),9),indent=2))


if __name__ == "__main__":
    main()
