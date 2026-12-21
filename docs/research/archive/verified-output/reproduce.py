"""Reproduce the WAVE runtime calibration or GTFS publication trial."""
from collections import Counter
import csv
from io import BytesIO
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from zipfile import ZipFile

ARCHIVE = Path(__file__).resolve().parent


def command(cwd, *args):
    return subprocess.run(args, cwd=cwd, capture_output=True, timeout=120)


def checked(cwd, *args):
    result = command(cwd, *args)
    assert result.returncode == 0, (args, result.stderr, result.stdout)
    return result


def fixture(pcm):
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setparams((2, 2, 44100, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return buffer.getvalue()


def wave_trial(work, data, writer, mizume, rust):
    with wave.open(str(data), "rb") as wav:
        assert wav.getnchannels() == 2 and wav.getsampwidth() == 2
        pcm = wav.readframes(wav.getnframes())
    input_file, approved, output = (work / name for name in ("source.pcm", "approved.pcm", "candidate.wav"))
    commands = [
        ("checked_mizume", (mizume, input_file, approved, output, "32768")),
        ("checked_rust", (rust, input_file, approved, output, "32768")),
        ("writer_only", (writer, input_file, output, "2", "44100", "16", "auto")),
    ]
    for factor in (1, 4):
        source = pcm * factor
        input_file.write_bytes(source)
        approved.write_bytes(source)
        expected = fixture(source)
        elapsed = {name: [] for name, _ in commands}
        rss = {}
        for name, args in commands:
            measured = checked(work, "/usr/bin/time", "-l", *args)
            assert output.read_bytes() == expected
            rss[name] = next(int(line.split()[0]) for line in measured.stderr.decode().splitlines()
                             if "maximum resident set size" in line)
        for trial in range(23):
            start = trial % len(commands)
            for name, args in commands[start:] + commands[:start]:
                start_time = time.perf_counter_ns()
                result = checked(work, *args)
                duration = (time.perf_counter_ns() - start_time) / 1e6
                assert not result.stderr and output.stat().st_size == len(expected)
                if trial >= 2:
                    elapsed[name].append(duration)
            assert output.read_bytes() == expected
        timings = {name: round(statistics.median(values), 3) for name, values in elapsed.items()}
        print(json.dumps({"bytes": len(expected), "samples": 21, "median_ms": timings, "rss": rss}))


def csv_reference(counts):
    rows = []
    for route, count in sorted(counts.items()):
        escaped = route.replace('"', '""')
        rows.append(f'"{escaped}",{count}\n')
    return "".join(rows).encode()


def transit_trial(work, data, repo, compiler, bare):
    with ZipFile(data) as archive:
        for name in ("trips.txt", "stop_times.txt"):
            (work / name).write_bytes(archive.read(name))
    transit = work / "trips.txt"
    times = work / "stop_times.txt"
    with transit.open(newline="") as file:
        reader = csv.DictReader(file)
        trips = list(reader)
        headings = reader.fieldnames
    routes = {trip["trip_id"]: trip["route_id"] for trip in trips}
    with times.open(newline="") as file:
        per_trip = Counter(row["trip_id"] for row in csv.DictReader(file))
    counts = Counter()
    for trip, count in per_trip.items():
        counts[routes[trip]] += count
    original = csv_reference(counts)
    edited = next(trip for trip in trips if trip["route_id"] == "Blue" and per_trip[trip["trip_id"]] > 0)
    moved = per_trip[edited["trip_id"]]
    edited["route_id"] = "Red"
    counts["Blue"] -= moved
    counts["Red"] += moved
    revised = csv_reference(counts)
    revised_transit = work / "revised-trips.txt"
    with revised_transit.open("w", newline="") as file:
        writer = csv.DictWriter(file, headings, lineterminator="\n")
        writer.writeheader()
        writer.writerows(trips)

    for path in (repo / "mizume/stdlib").glob("*.json"):
        shutil.copyfile(path, work / path.name)
    shutil.copyfile(ARCHIVE / "tally.component.json", work / "tally.component.json")
    graph = work / "comparison.spg.json"
    request = {"revision": 0, "edits": [{"op": "assemble_component", "component": "tally.component.json"}]}
    checked(work, compiler, "call", graph, "apply", json.dumps(request))
    checked(work, compiler, "call", graph, "build", '{"revision":1,"output":"checked"}')
    approved = work / "approved.csv"
    output = work / "output.csv"

    for table, reference, previous, status, expected in [
        (transit, original, b"prior", 0, original),
        (revised_transit, original, original, 65, original),
        (revised_transit, revised, original, 0, revised),
        (transit, original[:-1], revised, 65, revised),
    ]:
        approved.write_bytes(reference)
        output.write_bytes(previous)
        result = command(work, work / "checked", table, times, output, approved)
        assert result.returncode == status and output.read_bytes() == expected, result
        assert approved.read_bytes() == reference
    checked(work, bare, revised_transit, times, output)
    assert output.read_bytes() == revised
    print(json.dumps({"routes": len(counts), "stop_times": sum(per_trip.values()), "reassigned": moved}))


if __name__ == "__main__":
    mode, *inputs = sys.argv[1:]
    with tempfile.TemporaryDirectory(prefix="mizume-verify-study-") as directory:
        files = [Path(path).resolve() for path in inputs]
        if mode == "wave":
            wave_trial(Path(directory), *files)
        elif mode == "transit":
            transit_trial(Path(directory), *files)
        else:
            raise ValueError(mode)
