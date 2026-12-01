"""Check the exact ZIP records, decoder agreement and staged output after I/O failure."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from benchmarks.files.components import publish_component
from benchmarks.files.test_zip_store import COMPONENT, expected_zip

EXPECTED_INPUT = "2dfc070e85c1ca4acc0200097f6a1ca6a34b42ba7d50e5b5e1006dd53afdad4f"


def check_decoders(contents, output, member, data):
    assert contents == expected_zip(member, data)
    with ZipFile(BytesIO(contents)) as decoded:
        assert decoded.namelist() == [member]
        assert decoded.read(member) == data and decoded.testzip() is None
    for command in (["unzip", "-p", output], ["bsdtar", "-xOf", output]):
        result = run(command, capture_output=True, check=True, timeout=15)
        assert result.stdout == data, command[0]


def check_faults(executable, working, source, output, library):
    changes = {}
    for phase in ("seek", "read", "suffix", "end-record"):
        output.write_bytes(b"previous visible output")
        observed = run([executable, source, output, "data"], capture_output=True, timeout=15,
                       env=dict(os.environ, DYLD_INSERT_LIBRARIES=str(library),
                                MIZUME_TEST_ZIP_IO=phase))
        assert not observed.stdout
        if phase == "seek":
            assert (observed.returncode, observed.stderr) == (0, b""), observed
            assert output.read_bytes() == expected_zip("data", source.read_bytes())
        else:
            assert observed.returncode == 74 and output.read_bytes() == b"previous visible output", observed
        assert not list(working.glob(".mizume-output.*"))
        changes[phase] = observed.returncode
    return changes


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("source", type=Path)
    parser.add_argument("--io-fault-library", type=Path)
    args = parser.parse_args()
    data = args.source.read_bytes()
    assert sha256(data).hexdigest() == EXPECTED_INPUT
    with TemporaryDirectory(prefix="mizume-zip-interoperability-") as temporary:
        working = Path(temporary).resolve()
        receipt = publish_component(args.compiler, working / "archive.spg.json", COMPONENT)
        executable = working / "zip-store"
        source = working / "input.csv"
        source.write_bytes(data)
        output = working / "result.zip"
        checks = {}
        for name in ("calendar_dates.csv", "運行日.csv", "n" * 128):
            for mode, path, payload in (("file", source, None), ("pipe", "-", data)):
                command = run([executable, path, output, name], input=payload, capture_output=True, timeout=15)
                assert (command.returncode, command.stdout, command.stderr) == (0, b"", b""), command
                contents = output.read_bytes()
                check_decoders(contents, output, name, data)
                checks[f"{name}:{mode}"] = sha256(contents).hexdigest()
        result = dict(input_sha256=EXPECTED_INPUT, binary_sha256=receipt["artifact"]["sha256"],
                      expected_cases=len(receipt["verified_requirements"]), archives=checks)
        if args.io_fault_library:
            result["io"] = check_faults(executable, working, source, output, args.io_fault_library.resolve())
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
