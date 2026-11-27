"""Check retained interval contracts through publication."""

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.test_release_probe import compile_probe, initialized_executable
from benchmarks.recovery.literal_repair_replay import call


def span(start, ticks, micros):
    return dict(start=start, ticks=ticks, microseconds=micros)


def report(*segments):
    return {"playback": {"audio": list(segments), "empty": []}}


def projection():
    return dict(records="rows", view="kind", equals={"stream_index": 0},
                fields={"playback": dict(start=["pts"], ticks=["duration", "pkt_duration"],
                                         seconds=["duration_time", "pkt_duration_time"])})


def raw_report(*rows):
    return dict(audio=dict(rows=list(rows), metadata={"build": 7}), empty=dict(rows=[]))


class NativeReleasePartitionTests(TestCase):
    binary = ROOT / "target/release/mizume"

    def test_publishes_different_valid_partitions_using_the_approved_units(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph, commit, digest = self.initialize(root)
            graph.with_name("contract.json").write_text("unapproved working-tree content")
            shapes = (report(span(-1, 4, 2)), report(span(-1, 1, 0), span(0, 3, 2)))
            for index, observation in enumerate(shapes):
                with self.subTest(index=index):
                    reply, result = self.deliver(root, graph, f"valid{index}", observation, commit, metrics=True)
                    self.assertFalse(reply["isError"], result)
                    self.assertEqual(result["artifact"]["status"], "published")
                    self.assertEqual(result["native_probe"]["partitions"],
                                     dict(checked_cases=2, contract_sha256=digest))
                    self.assertEqual(result["native_probe"]["metrics"], {"samples": 4})

    def test_rejects_unapproved_contracts_and_incorrect_observations(self):
        cases = (
            ("units", report(span(-1, 4, 3)), "duration", 0),
            ("gap", report(span(-1, 1, 0), span(1, 2, 1)), "discontinuity", 1),
            ("overlap", report(span(-1, 2, 1), span(0, 3, 2)), "discontinuity", 1),
            ("extra", report(span(-1, 5, 2)), "past_end", 0),
            ("short", report(span(-1, 1, 1)), "incomplete", 1),
            ("overflow", report(span(-1, 2**64 - 1, 0)), "past_end", 0),
            ("zero_ticks", report(span(-1, 0, 0)), "invalid_release_probe_partitions", None),
            ("missing_case", {"playback": {"audio": [span(-1, 4, 2)]}}, "invalid_release_probe_partitions", None),
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph, commit, _ = self.initialize(root)
            saved = graph.read_bytes()
            for output, observation, reason, index in cases:
                with self.subTest(output=output):
                    reply, result = self.deliver(root, graph, output, observation, commit)
                    self.assertTrue(reply["isError"], result)
                    diagnostic, = result["diagnostics"]
                    if index is None:
                        self.assertEqual(diagnostic["code"], reason)
                    else:
                        self.assertEqual(diagnostic["code"], "release_probe_partition_mismatch")
                        mismatch = diagnostic["release_probe_partitions"]
                        self.assertEqual((mismatch["view"], mismatch["case"], mismatch["reason"], mismatch["index"]),
                                         ("playback", "audio", reason, index))
                        if reason == "incomplete":
                            self.assertIsNone(mismatch["actual"])
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / output).exists())
            for output, base, name, code in (
                ("unanchored", None, "contract.json", "invalid_release_policy"),
                ("nested", commit, "../contract.json", "invalid_release_policy"),
                ("untracked", commit, "unknown.json", "invalid_release_probe_partition_contract"),
            ):
                reply, result = self.deliver(root, graph, output, report(span(-1, 4, 2)), base, file=name)
                self.assertTrue(reply["isError"], result)
                self.assertEqual(result["diagnostics"][0]["code"], code)
                self.assertEqual(graph.read_bytes(), saved)
                self.assertFalse((root / output).exists())

    def test_approved_projection_handles_only_equal_aliases_and_exact_decimal_seconds(self):
        modern = dict(kind="playback", stream_index=0, pts=-1, duration=4, duration_time="0.000002")
        old = dict(kind="playback", stream_index=0, pts=-1, pkt_duration=4, pkt_duration_time="0.000002")
        both = {**modern, **old, "pkt_duration_time": "00.000002"}
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            graph, commit, _ = self.initialize(root, record_projection=projection())
            for index, row in enumerate((modern, old, both)):
                reply, result = self.deliver(root, graph, f"projected{index}", raw_report(row), commit)
                self.assertFalse(reply["isError"], result)
                self.assertEqual(result["native_probe"]["partitions"]["checked_cases"], 2)
            saved = graph.read_bytes()
            duplicate = json.dumps(raw_report(modern)).replace('"duration": 4', '"duration": 4, "duration": 4')
            faults = (
                ("conflict", raw_report(dict(both, pkt_duration=5)), "ticks fields duration and pkt_duration disagree"),
                ("wrong_view", raw_report(dict(modern, kind="other")), "use an approved view"),
                ("wrong_stream", raw_report(dict(modern, stream_index=1)), "require stream_index to equal 0"),
                ("inexact", raw_report(dict(modern, duration_time="0.0000021")), "invalid seconds field"),
                ("too_large", raw_report(dict(modern, duration_time="18446744073710")), "invalid seconds field"),
                ("missing", raw_report({key: value for key, value in modern.items() if key != "duration"}),
                 "missing an approved ticks field"),
                ("duplicate", duplicate, "record array at rows with unique JSON keys"),
                ("malformed_after_mismatch", dict(raw_report(dict(modern, duration_time="0.000003")),
                                                   empty={"rows": None}), "case empty needs a record array"),
            )
            for output, observation, message in faults:
                with self.subTest(output=output):
                    reply, result = self.deliver(root, graph, output, observation, commit)
                    self.assertTrue(reply["isError"], result)
                    diagnostic, = result["diagnostics"]
                    self.assertEqual(diagnostic["code"], "invalid_release_probe_partitions")
                    self.assertIn(message, diagnostic["message"])
                    self.assertEqual(graph.read_bytes(), saved)
                    self.assertFalse((root / output).exists())

    def test_rejects_a_projection_assigning_one_field_to_two_roles(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            bad = projection()
            bad["fields"]["playback"]["start"].append("duration")
            graph, commit, _ = self.initialize(root, record_projection=bad)
            reply, result = self.deliver(root, graph, "invalid", raw_report(), commit)
            self.assertTrue(reply["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], "invalid_release_probe_partition_contract")
            self.assertFalse((root / "invalid").exists())

    def initialize(self, root, **contract_fields):
        graph = initialized_executable(self.binary, root)
        git(root, "init", "--quiet")
        contract = root / "contract.json"
        case = dict(start=-1, end=3, ticks_per_second=2_000_000)
        contract.write_text(json.dumps(dict(format=1, views=["playback"], cases=dict(audio=case, empty=dict(case, end=-1)),
                                            **contract_fields)))
        git(root, "add", "--", contract.name)
        return graph, checkpoint(graph, "Approve the interval contract"), sha256(contract.read_bytes()).hexdigest()

    def deliver(self, root, graph, output, observation, commit, *, file="contract.json", metrics=False):
        metric_body = r'''
    FILE *metrics = fopen(argv[2], "wb");
    if (!metrics || fputs("{\"samples\":4}", metrics) == EOF || fclose(metrics)) return 11;
''' if metrics else ""
        observation_json = observation if isinstance(observation, str) else json.dumps(observation)
        source = f'''
#include <stdio.h>
int main(int argc, char **argv) {{
    if (argc != {4 if metrics else 3}) return 10;
{metric_body}
    FILE *report = fopen(argv[argc - 1], "wb");
    if (!report || fputs({json.dumps(observation_json)}, report) == EOF || fclose(report)) return 12;
    return 0;
}}
'''
        probe = compile_probe(root, f"{output}-observer", source)
        policy = root / "host-policy.json"
        policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=commit,
                                          native_probe=dict(probe, partitions_from=file, metrics=metrics))))
        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
            request = dict(revision=json.loads(graph.read_bytes())["revision"], edits=[], output=output)
            return call(self.binary, graph, "deliver", request)
