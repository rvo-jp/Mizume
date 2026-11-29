"""Compare byte-exact file projections on complete native runs."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.native.native_process import measured

JSONL_WORKLOADS = {
    "ascii_rows": ("item", '"item"', '"item"', b'{"a":[1,2,{"flag":true}],"source":"west"}'),
    "multilingual_names": ("観測", '"観測"', '"\\u89b3\\u6e2c"', '{"town":"京都","tag":"télescope🌍"}'.encode()),
    "long_values": ("item", '"item"', '"item"', b'{"payload":"' + b'a' * 65_536 + b'","source":[3,4]}'),
}


CSV_HEADER = b"id,secret,notes\r\n"
LONG_FIELD = b"x" * 65_300 + b"\r\nmore" + b"y" * 49
CSV_WORKLOADS = {
    "short": (b'1,sensitive,"hello, world"\r\n', b'1,"","hello, world"\r\n'),
    "mixed": ('1,"秘密\n""箇所""","比較, 記録"\r\n'.encode(), '1,"","比較, 記録"\r\n'.encode()),
    "long_masked": (b'1,"' + LONG_FIELD + b'",kept\r\n', b'1,"",kept\r\n'),
    "long_retained": (b'1,s,"' + LONG_FIELD + b'"\r\n', b'1,"","' + LONG_FIELD + b'"\r\n'),
    "long_unquoted": (b"1," + b"x" * 65_350 + b",kept\r\n", b'1,"",kept\r\n'),
}


def csv_input(path, row, masked):
    count = ((64 << 20) - len(CSV_HEADER)) // len(row)
    path.write_bytes(CSV_HEADER + row * count)
    return ('{"masked":%d}\n' % count).encode(), sha256(CSV_HEADER + masked * count).hexdigest()


def fixtures(path, operation):
    if operation == "csv-redact":
        for case, (row, masked) in CSV_WORKLOADS.items():
            yield case, "secret", *csv_input(path, row, masked)
    else:
        for case, (key, raw, escaped, value) in JSONL_WORKLOADS.items():
            yield case, key, *make_input(path, (raw, escaped), value, operation)


def digest(path):
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def make_input(path, spellings, value, operation):
    raw, escaped = [spelling.encode() for spelling in spellings]
    prefix = b'{"ignored":{"nested":[false,"escaped \\u0060"]},"sum":3.00e4,'
    rows = [prefix + label + b":" + value + b"}\n" for label in (raw, escaped, b'"else"')]
    unit = b"".join(rows)
    copies = (64 << 20) // len(unit)
    path.write_bytes(unit * copies)
    if operation == "redact":
        report = dict(masked=copies * 2, rows=copies * 3)
        record = prefix + raw + b":null}\n" + prefix + escaped + b":null}\n" + rows[2]
        selected = sha256(record * copies).hexdigest()
    else:
        report = dict(extracted=copies * 2, skipped=copies, error=None)
        selected = sha256((value + b"\n") * (copies * 2)).hexdigest()
    expected = json.dumps(report, separators=(",", ":")).encode() + b"\n"
    return expected, selected


def sample(directory, executable, key, expected, selected):
    destination, output, error = (directory / name for name in ("output", "stdout", "stderr"))
    with output.open("wb") as stdout, error.open("wb") as stderr:
        status, usage = measured(
            [executable, directory / "input", destination, key], stdout=stdout, stderr=stderr,
        )
    if (status, output.read_bytes(), error.read_bytes()) != (0, expected, b""):
        raise RuntimeError(f"{executable} returned an unexpected report")
    if digest(destination) != selected:
        raise RuntimeError(f"{executable} returned a different sequence of value bytes")
    return dict(
        cpu_ms=round((usage["user_seconds"] + usage["system_seconds"]) * 1000, 3),
        wall_ms=round(usage["wall_ns"] / 1_000_000, 3),
        rss_bytes=usage["max_rss_bytes"],
    )


def compare(applications, operation="get"):
    cases = {}
    labels = list(applications)
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        source = directory / "input"
        for case, key, expected, selected in fixtures(source, operation):
            samples = {label: [] for label in labels}
            for trial in range(8):
                start = trial % len(labels)
                for label in labels[start:] + labels[:start]:
                    usage = sample(directory, applications[label], key, expected, selected)
                    if trial:
                        samples[label].append(usage)
            medians = {
                name: {item: median(row[item] for row in rows) for item in rows[0]}
                for name, rows in samples.items()
            }
            cases[case] = dict(
                input_bytes=source.stat().st_size,
                input_sha256=digest(source),
                output_sha256=selected,
                expected_stdout=expected.decode(),
                samples=samples,
                medians=medians,
            )
            print(case, medians, flush=True)
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result", type=Path)
    parser.add_argument("binaries", nargs="*", type=Path, metavar="EXECUTABLE")
    parser.add_argument("--known-valid-control", type=Path)
    parser.add_argument("--operation", choices=("get", "redact", "csv-redact"), default="get")
    parser.add_argument("--variant", nargs=2, metavar=("LABEL", "EXECUTABLE"),
                        action="append", default=[])
    args = parser.parse_args()
    if args.binaries and len(args.binaries) != 2:
        parser.error("supply both positional binaries, or specify named variants only")
    applications = {
        name: path.resolve(strict=True)
        for name, path in zip(("mizume", "rust"), args.binaries)
    }
    if args.known_valid_control:
        applications["known_valid_control"] = args.known_valid_control.resolve(strict=True)
    for label, path in args.variant:
        if label in applications:
            parser.error(f"duplicate variant label: {label}")
        applications[label] = Path(path).resolve(strict=True)
    if len(applications) < 2:
        parser.error("specify two or more variants")
    cases = compare(applications, args.operation)
    report = dict(host=platform.platform(), operation=args.operation, cases=cases)
    args.result.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
