"""Keep the previous database until its replacement has a complete match."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from fcntl import LOCK_EX, LOCK_NB, flock
import json
import os
from pathlib import Path
import struct
from subprocess import CompletedProcess, PIPE, Popen, run
import sys
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import crc32

from benchmarks.files.components import publish_component
from benchmarks.files.gtfs_calendar.catalog_member_http import publish_remote
from benchmarks.files.gtfs_calendar.mbta_import import digest, normalize_csv
from benchmarks.files.gtfs_calendar.prepare_stop_catalog import publish as publish_catalog
from benchmarks.files.gtfs_calendar.service_days import service_days
from benchmarks.files.gtfs_calendar.shape_publication import check_candidate
from benchmarks.files.gtfs_calendar.stop_time_diff import COMPONENT, compare_paths
from benchmarks.files.gtfs_calendar.stop_times import append_stop_times
from benchmarks.files.gtfs_calendar.toolkit import MANIFEST, PROGRAMS, resolve_tools
from benchmarks.support import ROOT, regression_binary


class GtfsIngestHandoffTests(unittest.TestCase):
    def test_remote_member_keeps_the_catalog_when_its_checker_changes_the_candidate(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            candidate = root / "member"
            candidate.write_bytes(b"stop_id,stop_name\nA,approved\n")
            checksum = digest(candidate)
            archive = root / "fixture.zip"
            with ZipFile(archive, "w", compression=ZIP_STORED) as fixture:
                fixture.write(candidate, "stops.txt")
                fixture.writestr("untouched.txt", bytes(70_000))
            payload = archive.read_bytes()
            checker = root / "checker"
            checker.write_text('#!/bin/sh\nprintf %s changed > "$1"\n')
            checker.chmod(0o700)
            output = root / "published"
            prior = b"stop_id,stop_name\nA,old\n"
            output.write_bytes(prior)
            files = set(root.iterdir())

            transport = SimpleNamespace(read_at=lambda offset, count: payload[offset:offset + count],
                                        remaining=0)
            with patch("benchmarks.files.gtfs_calendar.catalog_member_http.RangeReader",
                       return_value=transport), self.assertRaisesRegex(
                           ValueError, "did not preserve the verified catalog"):
                publish_remote(("fake", len(payload), '"fixture"'), checksum,
                               candidate.stat().st_size, checker, output, checker_sha256=digest(checker))
            self.assertEqual(output.read_bytes(), prior)
            self.assertEqual(set(root.iterdir()), files)

    def test_catalog_publication_keeps_the_old_bytes_on_archive_and_csv_failure(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            component = ROOT / "apps/gtfs-stop-query/stop-query.component.json"
            publish_component(regression_binary(), root / "query.spg.json", component)
            checker = root / "gtfs-stop-query"
            source = root / "feed.zip"
            destination = root / "stops.txt"
            old = b"stop_id,stop_name\nA,old\n"
            new = b"stop_id,stop_name\nA,new\n"
            destination.write_bytes(old)

            def make_archive(payload, compression=ZIP_STORED):
                with ZipFile(source, "w", compression=compression) as feed:
                    feed.writestr("stops.txt", payload)
                    feed.writestr("untouched.txt", b"\x00")

            def publish(sha=None, archive_limit=None, member_limit=4 * 1024 * 1024):
                return publish_catalog(source, sha or digest(source), checker, destination,
                                       archive_limit=source.stat().st_size if archive_limit is None
                                       else archive_limit, member_limit=member_limit)

            make_archive(new)
            with self.assertRaisesRegex(ValueError, "archive exceeds"):
                publish(archive_limit=source.stat().st_size - 1)
            with self.assertRaisesRegex(ValueError, "approved SHA-256"):
                publish(sha="0" * 64)
            with self.assertRaisesRegex(ValueError, "member exceeds"):
                publish(member_limit=len(new) - 1)
            with ZipFile(source, "a") as feed, self.assertWarnsRegex(UserWarning, "Duplicate name"):
                feed.writestr("stops.txt", old)
            with self.assertRaisesRegex(ValueError, "exactly one"):
                publish()

            payload = b"stop_id,stop_name\nA," + b"x" * (2 * 1024 * 1024) + b"!\n"
            make_archive(payload)
            malformed = source.read_bytes().replace(b"xx!\n", b"xx?\n", 1)
            source.write_bytes(malformed)
            with self.assertRaisesRegex(BadZipFile, "CRC"):
                publish()
            # The declared size and CRC describe a valid prefix, while Deflate contains more data.
            make_archive(new + b"B,hidden\n", ZIP_DEFLATED)
            malformed = bytearray(source.read_bytes())
            central = malformed.index(b"PK\x01\x02")
            for at, value in ((14, crc32(new)), (22, len(new)),
                              (central + 16, crc32(new)), (central + 24, len(new))):
                struct.pack_into("<I", malformed, at, value)
            source.write_bytes(malformed)
            with self.assertRaisesRegex(BadZipFile, "exceeds its declared size"):
                publish(member_limit=len(new))

            make_archive(new + b"A,duplicate\n")
            with self.assertRaisesRegex(ValueError, "refused the candidate"):
                publish()
            self.assertEqual(destination.read_bytes(), old)
            self.assertFalse(list(root.glob(".mizume-stop-catalog-*")))

            make_archive(new, ZIP_DEFLATED)
            limits = dict(archive_limit=source.stat().st_size, member_limit=len(new))
            with self.assertRaisesRegex(ValueError, "checker does not match"):
                publish_catalog(source, digest(source), checker, destination, checker_sha256="0" * 64, **limits)
            fifo = root / "checker-pipe"
            os.mkfifo(fifo)
            with self.assertRaisesRegex(ValueError, "regular executable"):
                publish_catalog(source, digest(source), fifo, destination, **limits)
            changed = root / "changing-checker"
            changed.write_text('#!/bin/sh\nprintf %s incorrect > "$1"\n')
            changed.chmod(0o700)
            with self.assertRaisesRegex(ValueError, "did not preserve the verified catalog"):
                publish_catalog(source, digest(source), changed, destination,
                                checker_sha256=digest(changed), **limits)
            self.assertEqual(destination.read_bytes(), old)
            self.assertFalse(list(root.glob(".mizume-stop-catalog-*")))

            report = publish_catalog(source, digest(source), checker, destination,
                                     checker_sha256=digest(checker), **limits)
            self.assertEqual((report["bytes"], report["sha256"]), (len(new), digest(destination)))
            self.assertEqual(report["checker_sha256"], digest(checker))
            self.assertTrue(report["checker_matches_approval"])
            self.assertEqual(destination.read_bytes(), new)
            query = run([checker, destination, "-"], input=b"A\n", capture_output=True, timeout=5)
            self.assertEqual((query.returncode, query.stdout, query.stderr), (0, b"found,new\n", b""))

    def test_success_exit_without_the_expected_match_count_keeps_the_previous_database(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending"
            pending.mkdir()
            candidate = pending / "candidate.duckdb"
            destination = root / "published.duckdb"
            candidate.write_bytes(b"candidate")
            destination.write_bytes(b"previous")
            args = SimpleNamespace(node="node", verifier="line-compare")
            receipt = {"matched": 1, "changed": 0, "left_only": 0,
                       "right_only": 0, "first_difference": None}
            with patch("benchmarks.files.gtfs_calendar.shape_publication.run", side_effect=[
                CompletedProcess([], 0), CompletedProcess([], 0),
                CompletedProcess([], 0, json.dumps(receipt).encode(), b""),
            ]):
                with self.assertRaisesRegex(ValueError, "complete match"):
                    check_candidate(args, root, candidate, root / "expected.tsv", destination, 2)
            self.assertEqual(destination.read_bytes(), b"previous")
            self.assertEqual(candidate.read_bytes(), b"candidate")

    def test_refresh_preserves_previously_selected_checks(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            pending = root / "pending"
            pending.mkdir()
            candidate = pending / "candidate.duckdb"
            destination = root / "published.duckdb"
            candidate.write_bytes(b"candidate")
            destination.write_bytes(b"previous with fares")
            args = SimpleNamespace(node="node", verifier="line-compare")
            for option, checks in (
                ("--fare-checker", []),
                ("--stop-time-projector", ["fare_products"]),
                ("--departure-check", ["fare_products", "stop_times"]),
            ):
                with self.subTest(option=option), patch(
                    "benchmarks.files.gtfs_calendar.shape_publication.run",
                    return_value=CompletedProcess([], 1, "", f"use {option} to retain the previous check"),
                ) as execution:
                    with self.assertRaisesRegex(ValueError, option):
                        check_candidate(args, root, candidate, root / "expected.tsv", destination, 2,
                                        checks=checks)
                    execution.assert_called_once()
                    self.assertEqual(execution.call_args.args[0][3:], [destination, "check-destination", *checks])
            self.assertEqual(destination.read_bytes(), b"previous with fares")
            self.assertEqual(candidate.read_bytes(), b"candidate")

    def test_a_concurrent_publication_cannot_remove_a_newly_required_check(self):
        receipt = {"matched": 1, "changed": 0, "left_only": 0,
                   "right_only": 0, "first_difference": None}
        for existing in (False, True):
            with self.subTest(existing=existing), TemporaryDirectory() as temporary:
                root = Path(temporary)
                destination = root / "published.duckdb"
                if existing:
                    destination.write_bytes(b"initial")
                weak, strong = (root / label for label in ("weak", "strong"))
                for pending in (weak, strong):
                    pending.mkdir()
                    (pending / "candidate.duckdb").write_bytes(pending.name.encode())
                checking, resume = Event(), Event()

                def execute(command, **kwargs):
                    if command[4:5] == ["check-destination"]:
                        if destination.read_bytes() == b"strong" and "stop_times" not in command[5:]:
                            return CompletedProcess(command, 1, "", "use --stop-time-projector")
                    elif command[0] in ("weak", "strong"):
                        if command[0] == "weak":
                            checking.set()
                            if not resume.wait(10):
                                raise TimeoutError("candidate comparison did not resume")
                        return CompletedProcess(command, 0, json.dumps(receipt).encode(), b"")
                    return CompletedProcess(command, 0, "", "")

                def attempt(pending, checks):
                    args = SimpleNamespace(node="node", verifier=pending.name)
                    return check_candidate(args, root, pending / "candidate.duckdb",
                                           root / "expected.tsv", destination, 1, checks=checks)

                replace = Path.replace

                def replace_under_lock(candidate, target):
                    descriptor = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        with self.assertRaises(BlockingIOError):
                            flock(descriptor, LOCK_EX | LOCK_NB)
                    finally:
                        os.close(descriptor)
                    return replace(candidate, target)

                with patch("benchmarks.files.gtfs_calendar.shape_publication.run", side_effect=execute), \
                        patch.object(Path, "replace", replace_under_lock), \
                        ThreadPoolExecutor(max_workers=2) as pool:
                    stale = pool.submit(attempt, weak, [])
                    try:
                        self.assertTrue(checking.wait(5), "stale candidate did not reach its verifier")
                        accepted = pool.submit(attempt, strong, ["stop_times"]).result(timeout=5)
                        self.assertEqual(accepted["status"], "published")
                    finally:
                        resume.set()
                    with self.assertRaisesRegex(ValueError, "use --stop-time-projector"):
                        stale.result(timeout=5)

                self.assertEqual(destination.read_bytes(), b"strong")
                self.assertEqual((weak / "candidate.duckdb").read_bytes(), b"weak")
                self.assertFalse((strong / "candidate.duckdb").exists())

    def test_departure_comparison_must_finish_successfully_before_replacement(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / "published.duckdb"
            destination.write_bytes(b"previous")
            args = SimpleNamespace(node="node", verifier="line-compare")
            receipt = {"matched": 1, "changed": 0, "left_only": 0,
                       "right_only": 0, "first_difference": None}
            commands = [CompletedProcess([], 0), CompletedProcess([], 0),
                        CompletedProcess([], 0, json.dumps(receipt).encode(), b"")]
            for status in ("data_mismatch", "producer_failed", "timed_out", "empty_reference",
                           "interrupted", "matched"):
                outcome = KeyboardInterrupt if status == "interrupted" else {"status": status}
                with self.subTest(status=status), patch(
                    "benchmarks.files.gtfs_calendar.shape_publication.run",
                    side_effect=commands + [CompletedProcess([], 0)] if status == "matched" else commands,
                ), patch("benchmarks.files.gtfs_calendar.shape_publication.compare_departures",
                         side_effect=[outcome]) as comparison:
                    pending = root / status
                    pending.mkdir()
                    candidate = pending / "candidate.duckdb"
                    candidate.write_bytes(b"candidate")

                    def verify():
                        return check_candidate(args, root, candidate, root / "expected.tsv", destination, 1,
                                               checks=["scheduled_departures"], departures_from=root / "feed")

                    if status == "interrupted":
                        with self.assertRaises(KeyboardInterrupt):
                            verify()
                    else:
                        result = verify()
                        self.assertEqual(result["status"], "published" if status == "matched"
                                         else "departure_check_failed")
                        self.assertEqual(result["departures"], outcome)
                    comparison.assert_called_once_with(root / "feed", candidate, root, args.node, scratch=pending)
                    if status == "matched":
                        self.assertEqual(destination.read_bytes(), b"candidate")
                        self.assertFalse(candidate.exists())
                    else:
                        self.assertEqual(destination.read_bytes(), b"previous")
                        self.assertEqual(candidate.read_bytes(), b"candidate")

    def test_native_stop_times_are_appended_in_database_key_order(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            publish_component(regression_binary(), root / "projector.spg.json", COMPONENT)
            source = root / "stop_times.txt"
            source.write_text(
                "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
                "Z,1,C,,25:01:02\n"
                "A,010,B,24:00:00,24:00:59\n"
                'A,2,"quoted ""A""",0:00:00,00:00:00\n'
                "A!,1,D,05:00:00,05:00:00\n",
                encoding="utf-8",
            )
            expected = root / "expected.tsv"
            expected.write_bytes(b"existing\n")
            result = append_stop_times(root / "gtfs-stop-times", source, expected)
            self.assertEqual(result, {"rows": 4, "already_ordered": False})
            self.assertEqual(expected.read_bytes(),
                             b'existing\nstop\t"A!"\t1\t"D"\t18000\t18000\n'
                             b'stop\t"A"\t2\t"quoted ""A"""\t0\t0\n'
                             b'stop\t"A"\t10\t"B"\t86400\t86459\n'
                             b'stop\t"Z"\t1\t"C"\t\t90062\n')

    def test_stop_time_comparison_keeps_held_rows_and_stops_on_invalid_input(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            publish_component(regression_binary(), root / "comparison.spg.json", COMPONENT)
            header = "trip_id,stop_sequence,stop_id,arrival_time,departure_time,extension\n"
            left, right = root / "before.txt", root / "after.txt"
            shared = 'M,2,"S""Q",25:01:00,25:02:00,' + "q" * 180_000 + "\n"
            left.write_text(header + shared + "M,10,S,0:00:00,,\nN,1,T,,,\n",
                            encoding="utf-8")
            early = "".join(f"A{i:04},2,S,0:00:00,0:00:00,{'a' * 173}\n" for i in range(800))
            late = "".join(f"Z{i:04},10,S,,,{'b' * 211}\n" for i in range(800))
            right.write_text(header + early + shared + "M,10,S,,,\n" + late, encoding="utf-8")
            expected = compare_paths(left, right)
            self.assertEqual(expected, dict(matched=1, changed=1, left_only=1, right_only=1600))
            process = run([root / "gtfs-stop-times", "--mode", "compare", left, right],
                          capture_output=True, timeout=20)
            self.assertEqual((process.returncode, process.stderr), (0, b""))
            self.assertEqual(json.loads(process.stdout), expected)

            left.write_text(header + "M,x,S,25:00:00,25:00:00,\n", encoding="utf-8")
            command = [root / "gtfs-stop-times", "--mode", "compare", left, "-"]
            with Popen(command, stdin=PIPE, stdout=PIPE, stderr=PIPE) as process:
                process.stdin.write((header + "M,1,S,,,\n").encode())
                process.stdin.flush()
                try:
                    self.assertEqual(process.wait(timeout=8), 65)
                finally:
                    if process.poll() is None:
                        process.kill()
                stdout, stderr = process.communicate()
            self.assertEqual(stdout, b"")
            self.assertEqual(json.loads(stderr),
                             dict(error="invalid_stop_sequence", side="before", record=2))

    def test_unordered_stop_time_comparison_preserves_key_identity_and_cleans_scratch(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            publish_component(regression_binary(), root / "comparison.spg.json", COMPONENT)
            scratch = root / "scratch"
            scratch.mkdir()
            before, after = root / "before.csv", root / "after.csv"
            header = "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
            initial = header + 'A!,2,S,,\n"A",010,F,25:00:00,\nA,2,"Q""z",,\nA,004,Removed,,\n'
            before.write_text(initial, encoding="utf-8")
            command = [sys.executable, "-m", "benchmarks.files.gtfs_calendar.compare_unsorted",
                       "--projector", root / "gtfs-stop-times", "--scratch", scratch, before, after]

            cases = (
                ('A,10,F,25:00:00,\nN,1,New,,\n"A!",02,S,,\nA,02,"Q""z",0:00:00,\n',
                 None),
                ('A,0010,F,25:00:00,\nN,1,New,,\n"A",10,L,,\n',
                 b"duplicate_stop_key in after at original record 4"),
                ('A,10,F,25:00:00,\nN,1,bad"quote,,\n', b"invalid_csv"),
            )
            for rows, issue in cases:
                with self.subTest(issue=issue):
                    after.write_text(header + rows, encoding="utf-8")
                    result = run(command, capture_output=True, timeout=15, cwd=ROOT)
                    if issue is None:
                        self.assertEqual((result.returncode, result.stderr), (0, b""))
                        self.assertEqual(json.loads(result.stdout),
                                         dict(matched=2, changed=1, left_only=1, right_only=1))
                    else:
                        self.assertEqual((result.returncode, result.stdout), (1, b""))
                        self.assertIn(issue, result.stderr)
                    self.assertEqual(before.read_text(encoding="utf-8"), initial)
                    self.assertEqual(after.read_text(encoding="utf-8"), header + rows)
                    self.assertFalse(list(scratch.iterdir()))

    def test_service_calendar_is_inclusive_and_applies_exceptions_once(self):
        with TemporaryDirectory() as temporary:
            feed = Path(temporary)
            feed.joinpath("calendar.txt").write_text(
                "service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date\n"
                "regular,0,0,1,1,1,0,0,20240228,20240301\n"
                "single,0,0,0,0,1,0,0,20240301,20240301\n",
                encoding="utf-8",
            )
            exceptions = [
                ("regular", date(2024, 2, 28), "2"),
                ("regular", date(2024, 3, 1), "1"),
                ("regular", date(2024, 3, 2), "1"),
                ("exception_only", date(2024, 2, 29), "1"),
            ]
            self.assertEqual(list(service_days(feed, exceptions)), [
                ("exception_only", date(2024, 2, 29)),
                ("regular", date(2024, 2, 29)),
                ("regular", date(2024, 3, 1)),
                ("regular", date(2024, 3, 2)),
                ("single", date(2024, 3, 1)),
            ])

    def test_calendar_projection_supplies_the_checked_bytes_to_the_importer(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            raw = root / "raw"
            raw.mkdir()
            source = raw / "calendar_dates.txt"
            component = ROOT / "apps/gtfs-calendar-check/calendar.component.json"
            publish_component(regression_binary(), root / "calendar.spg.json", component)
            checker = root / "gtfs-calendar-check"
            source.write_bytes(b'holiday_name,date,exception_type,service_id\r\n"Name, quoted",20240229,1,"S,1"\r\n')
            staged = root / "checked"
            normalize_csv(raw, staged, calendar_checker=checker)
            self.assertEqual((staged / source.name).read_bytes(),
                             b'service_id,date,exception_type\n"S,1",20240229,1\n')
            source.write_bytes(source.read_bytes().replace(b"20240229", b"20230229"))
            staged = root / "rejected"
            with self.assertRaisesRegex(ValueError, r'calendar_dates.txt: .*"invalid_date","record":2'):
                normalize_csv(raw, staged, calendar_checker=checker)
            self.assertEqual((staged / source.name).read_bytes(), b"")

    def test_toolkit_resolves_all_checks_and_refuses_a_changed_executable(self):
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name in PROGRAMS:
                (directory / name).write_text(name)
            (directory / MANIFEST).write_text(json.dumps({
                "format": 1, "programs": {name: digest(directory / name) for name in PROGRAMS},
            }))

            def selection():
                return SimpleNamespace(kit=directory, verifier=None, fare_checker=None, stop_time_projector=None)

            args = selection()
            files = resolve_tools(args)
            self.assertEqual(args.verifier, directory / "line-compare")
            self.assertEqual(args.calendar_checker, directory / "gtfs-calendar-check")
            self.assertEqual(args.fare_checker, directory / "gtfs-fare-check")
            self.assertEqual(args.stop_time_projector, directory / "gtfs-stop-times")
            self.assertCountEqual(files, [directory / name for name in (MANIFEST, *PROGRAMS)])

            (directory / "gtfs-stop-times").write_text("modified binary")
            with self.assertRaisesRegex(ValueError, "gtfs-stop-times"):
                resolve_tools(selection())
