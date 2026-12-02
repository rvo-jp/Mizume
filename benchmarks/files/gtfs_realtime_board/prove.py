"""Grade the file pipeline on generated contract cases and optional real snapshots."""
import argparse
from collections import Counter
from hashlib import file_digest
import json
import os
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile, ZipInfo

from google.transit import gtfs_realtime_pb2 as gtfs

from benchmarks.files.gtfs_realtime_board.oracle import expected


DATE = "20261201"
NOW = 1_796_168_983
FIXED = {
    "feed-static.zip": "b863aa41c93c3c3ac7ebf6058c4410bc0001424dda3b93c4f75881ce070332af",
    "feed-a.pb": "e3a6ddfbae4a2dbbe8e40aee9d340fa4c30c1f6b7993703ca54445b66a33ec4b",
    "feed-b.pb": "b8609899aacfcd280bfea1ce46cc37d5b3fb73c9559e1e1961357c08332d0403",
}


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def fixture(root):
    plan = root / "tiny.zip"
    schema = {
        "agency.txt": "agency_timezone\nAmerica/New_York\n",
        "feed_info.txt": "feed_start_date,feed_end_date,feed_version\n20261124,20261212,fixed\n",
        "stops.txt": "stop_id\n10\n99\n",
        "calendar_dates.txt": "service_id,date,exception_type\nactive,20261201,1\n",
        "trips.txt": "trip_id,service_id,route_id\n",
        "stop_times.txt": "trip_id,stop_id,stop_sequence,departure_time,pickup_type\n",
    }
    for index in range(1, 10):
        schema["trips.txt"] += f"trip{index},active,R\n"
        schema["stop_times.txt"] += f"trip{index},10,1,19:{index:02}:00,0\n"
    schema["stop_times.txt"] += "trip1,10,2,19:11:00,1\n"
    with ZipFile(plan, "x") as archive:
        for name, data in schema.items():
            archive.writestr(ZipInfo(name, (2026, 12, 1, 0, 0, 0)), data)

    feed = gtfs.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.incrementality = gtfs.FeedHeader.FULL_DATASET
    feed.header.feed_version = "fixed"
    feed.header.timestamp = NOW - 13
    relations = gtfs.TripUpdate.StopTimeUpdate
    for index in range(1, 9):
        entity = feed.entity.add(id=str(index))
        descriptor = entity.trip_update.trip
        descriptor.trip_id, descriptor.route_id, descriptor.start_date = f"trip{index}", "R", DATE
        descriptor.start_time = f"19:{index:02}:00"
        descriptor.schedule_relationship = (
            gtfs.TripDescriptor.CANCELED if index == 1 else gtfs.TripDescriptor.SCHEDULED
        )
        if index == 7:
            continue
        stop = entity.trip_update.stop_time_update.add(stop_sequence=1, stop_id="10")
        if index in (1, 2):
            stop.schedule_relationship = relations.SKIPPED
        elif index == 3:
            stop.schedule_relationship = relations.NO_DATA
        elif index == 4:
            stop.departure.delay = 0
            stop.departure.uncertainty = 300
        elif index == 5:
            stop.departure.time = NOW + 650
            stop.departure.delay = 800
            stop.departure.uncertainty = 301
        elif index == 6:
            stop.stop_time_properties.assigned_stop_id = "99"
            stop.stop_id = "99"
            stop.departure.time = NOW + 1200
        elif index == 8:
            stop.arrival.time = NOW + 500
    first = root / "first.pb"
    first.write_bytes(feed.SerializeToString())
    feed.header.timestamp = NOW
    feed.entity[4].trip_update.stop_time_update[0].departure.time += 10
    second = root / "second.pb"
    second.write_bytes(feed.SerializeToString())
    return plan, first, second


def invocation(library, schedule, updates, output, stops, *, static_sha=None, update_sha=None, now=NOW):
    query = {"date": DATE, "stops": sorted(stops), "start_epoch": NOW - 900, "end_epoch": NOW + 5400}
    args = [sys.executable, "-m", "benchmarks.files.gtfs_realtime_board.board",
            "--schedule", schedule, "--schedule-sha256", static_sha or digest(schedule),
            "--updates", updates, "--updates-sha256", update_sha or digest(updates),
            "--library", library, "--output", output, "--day", DATE, "--as-of", str(now),
            "--start", str(query["start_epoch"]), "--end", str(query["end_epoch"])]
    for stop in stops:
        args.extend(["--stop", stop])
    return args, query


def run(library, schedule, updates, target, stops, expected_error=None, **options):
    args, query = invocation(library, schedule, updates, target, stops, **options)
    result = subprocess.run(args, text=True, capture_output=True, timeout=40)
    if expected_error is not None:
        assert result.returncode == 65 and expected_error in result.stderr, result
        return
    assert result.returncode == 0 and not result.stderr and not result.stdout, result
    report = json.loads(target.read_bytes())
    assert report["query"] == query
    assert report["schedule_sha256"] == digest(schedule)
    assert report["realtime_sha256"] == digest(updates)
    assert report["snapshot_epoch"] == gtfs.FeedMessage.FromString(updates.read_bytes()).header.timestamp
    assert report["departures"] == expected(schedule, updates, query), report
    return {"sha256": digest(target), "rows": len(report["departures"]),
            "states": Counter(row["state"] for row in report["departures"])}


def negative(approved, output, library, schedule, variants, stops):
    before = digest(output), output.stat().st_ino
    corrupt = output.parent / "truncated.pb"
    corrupt.write_bytes(approved.read_bytes()[:-1])
    run(library, schedule, corrupt, output, stops, "Error parsing message")
    run(library, schedule, approved, output, stops, "input identity mismatch", update_sha="0" * 64)
    run(library, schedule, approved, output, stops, "five minutes old", now=NOW + 301)
    hardlink = output.parent / "alias.json"
    os.link(schedule, hardlink)
    run(library, schedule, approved, hardlink, stops, "separate regular file")
    assert digest(hardlink) == digest(schedule) and hardlink.stat().st_ino == schedule.stat().st_ino
    hardlink.unlink()
    for name, modify, message in variants:
        changed = gtfs.FeedMessage.FromString(approved.read_bytes())
        modify(changed)
        path = output.parent / f"{name}.pb"
        path.write_bytes(changed.SerializeToString())
        run(library, schedule, path, output, stops, message)
    assert before == (digest(output), output.stat().st_ino)
    assert not list(output.parent.glob(".departure-*"))
    return 4 + len(variants)


def check_pair(library, schedule, old, new, target, stops):
    initial = run(library, schedule, old, target, stops)
    old_inode = target.stat().st_ino
    with target.open("rb") as reader:
        replacement = run(library, schedule, new, target, stops)
        assert file_digest(reader, "sha256").hexdigest() == initial["sha256"]
    assert target.stat().st_ino != old_inode
    before = digest(target), target.stat().st_ino
    assert run(library, schedule, new, target, stops) == replacement
    run(library, schedule, old, target, stops, "equal or newer snapshot")
    assert before == (digest(target), target.stat().st_ino)
    return [initial, replacement]


def check_concurrent(library, schedule, old, new, target, final):
    newest, _ = invocation(library, schedule, new, target, ["10"])
    older, _ = invocation(library, schedule, old, target, ["10"])
    with subprocess.Popen(newest, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as later:
        with subprocess.Popen(older, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as earlier:
            old_stdout, old_error = earlier.communicate(timeout=20)
        new_stdout, new_error = later.communicate(timeout=20)
    assert not old_stdout and not new_stdout and not new_error and later.returncode == 0
    assert (earlier.returncode == 0 and not old_error) or (
        earlier.returncode == 65 and "equal or newer snapshot" in old_error
    )
    assert digest(target) == final["sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("library", type=lambda path: Path(path).resolve())
    parser.add_argument("work", type=lambda path: Path(path).resolve())
    parser.add_argument("--live-inputs", type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    args.work.mkdir()
    library_sha256 = digest(args.library)
    plan, first, second = fixture(args.work)
    output = args.work / "fixture-report.json"
    cases = check_pair(args.library, plan, first, second, output, ["10"])
    check_concurrent(args.library, plan, first, second, args.work / "race-report.json", cases[1])

    def wrong_start(feed):
        feed.entity[3].trip_update.trip.start_time = "18:00:00"

    def stop_conflict(feed):
        feed.entity[3].trip_update.stop_time_update[0].stop_id = "99"

    def skipped_conflict(feed):
        feed.entity[1].trip_update.stop_time_update[0].stop_id = "99"

    def unknown_assignment(feed):
        stop = feed.entity[5].trip_update.stop_time_update[0]
        stop.stop_id = "invalid"
        stop.stop_time_properties.assigned_stop_id = "invalid"

    invalid = negative(
        second, output, args.library, plan,
        [
            ("missing_incr", lambda f: f.header.ClearField("incrementality"), "complete GTFS"),
            ("wrong_schedule", lambda f: setattr(f.header, "feed_version", "other"), "schedule version"),
            ("wrong_first", wrong_start, "first scheduled departure"),
            ("stop_conflict", stop_conflict, "scheduled or assigned stop"),
            ("skipped_conflict", skipped_conflict, "scheduled or assigned stop"),
            ("unknown_stop", unknown_assignment, "unknown assigned stop"),
        ],
        ["10"],
    )
    run(args.library, plan, second, output, ["10"], "signed-64-bit observation time", now=1 << 64)
    assert digest(output) == cases[1]["sha256"]
    result = {"library_sha256": library_sha256, "fixture": cases, "additional_rejections": invalid + 1,
              "concurrent_newest_wins": True}
    if args.live_inputs:
        paths = [args.live_inputs / name for name in FIXED]
        for path, approved in zip(paths, FIXED.values(), strict=True):
            if digest(path) != approved:
                raise ValueError(f"unexpected fixed snapshot identity: {path}")
        result["live"] = check_pair(args.library, *paths, args.work / "live-report.json", ["1148", "50021"])
    assert digest(args.library) == library_sha256
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
