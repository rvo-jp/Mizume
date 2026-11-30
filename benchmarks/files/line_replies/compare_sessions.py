"""Drive the server through actual piped requests with independent CSV decoding."""
from argparse import ArgumentParser
import csv
from hashlib import file_digest
from io import StringIO, TextIOWrapper
import json
from pathlib import Path
from select import select
from shutil import copyfileobj
from statistics import median
from subprocess import PIPE, Popen
from tempfile import TemporaryDirectory
from time import monotonic, perf_counter_ns
from zipfile import ZipFile

expected_sha256 = "ddbf306e6a57e419437fe01c4e865372f031c0a9626b93214b418457c21b72b4"

def encode(id):
    output = StringIO()
    csv.writer(output, lineterminator="\n").writerow([id])
    return output.getvalue().encode()

def reply(stream, deadline):
    response = bytearray()
    while not response.endswith(b"\n"):
        if not select([stream], [], [], max(0, deadline - monotonic()))[0]:
            raise TimeoutError("response did not arrive while input remained open")
        data = stream.read(4096)
        assert data, response
        response.extend(data)
        assert len(response) <= 4096
    return next(csv.reader([response.decode()], strict=True))

def run_session(binary, catalog, cases, *, remove_after_first=False):
    started = perf_counter_ns()
    response_times = []
    with Popen([binary, catalog, "-"], stdin=PIPE, stdout=PIPE, stderr=PIPE, bufsize=0) as child:
        try:
            for request, expected in cases:
                before = perf_counter_ns()
                child.stdin.write(request)
                observed = reply(child.stdout, monotonic() + 10)
                assert observed == expected, (request, observed, expected)
                response_times.append((perf_counter_ns() - before) / 1000)
                if remove_after_first and len(response_times) == 1:
                    catalog.unlink()
            child.stdin.close()
            assert child.wait(timeout=10) == 0, child.stderr.read()
            assert child.stdout.read() == b"" and child.stderr.read() == b""
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)
    return {
        "first_response_us": response_times[0],
        "warm_median_response_us": median(response_times[1:]),
        "total_session_us": (perf_counter_ns() - started) / 1000,
    }

def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("mizume", type=Path)
    parser.add_argument("rust", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    programs = {"mizume": args.mizume.resolve(), "rust": args.rust.resolve()}
    with args.archive.open("rb") as file:
        assert file_digest(file, "sha256").hexdigest() == expected_sha256
    with ZipFile(args.archive) as feed, TemporaryDirectory(prefix="interactive-cta-") as temporary:
        directory = Path(temporary)
        catalog = directory / "stops.txt"
        with feed.open("stops.txt") as source, catalog.open("wb") as out:
            copyfileobj(source, out)
        with feed.open("stops.txt") as source:
            rows = list(csv.DictReader(TextIOWrapper(source, encoding="utf-8-sig", newline=""), strict=True))
        names = {row["stop_id"]: row["stop_name"] for row in rows}
        assert len(names) == len(rows)
        selected = sorted(names)[::47]
        assert selected
        missing = "__mizume_missing_stop__"
        assert missing not in names
        cases = [(encode(id), ["found", names[id]]) for id in selected]
        cases += [(encode(missing), ["missing", ""]), (b"two,fields\n", ["invalid", ""])]
        trials = {label: [] for label in programs}
        for attempt in range(8):
            labels = list(programs)
            for label in labels if attempt % 2 == 0 else reversed(labels):
                observation = run_session(programs[label], catalog, cases)
                if attempt:
                    trials[label].append(observation)
        reused = directory / "once.txt"
        reused.write_bytes(catalog.read_bytes())
        run_session(programs["mizume"], reused, cases, remove_after_first=True)
    output = {
        "archive_sha256": expected_sha256,
        "indexed_stops": len(names),
        "requests_per_session": len(cases),
        "verified_with_catalog_removed_after_first_response": True,
        "trials": trials,
        "medians": {
            label: {field: median(row[field] for row in samples) for field in samples[0]}
            for label, samples in trials.items()
        },
    }
    args.output.write_text(json.dumps(output, indent=2)+"\n")
    print(output["medians"], flush=True)

if __name__ == "__main__":
    main()
