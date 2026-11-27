"""Check native output, read budgets and callback restrictions for bounded file folds."""

import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zlib import crc32

from benchmarks.files.file_fold_schedule import file_checksum
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call


class FileFoldTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.project = self.folder / "crc.spg.json"

    def seed(self, *, twice=False):
        e = GraphEdits()
        nodes = file_checksum(e, [3, 2] if twice else [3])
        self.input, self.output = nodes["input"], nodes["output"]
        self.entry, self.step, self.module = nodes["entry"], nodes["step"], nodes["module"]
        self.fold = nodes["folds"][0]
        e.commit(self.binary, self.project)
        self.update = self.snapshot()[str(self.fold)]["update"]
        self.next_id = e.next_id

    def request(self, tool, **args):
        return call(self.binary, self.project, tool, args)

    def success(self, tool, **args):
        reply, result = self.request(tool, **args)
        self.assertFalse(reply["isError"], result)
        return result

    def refuse(self, code, **args):
        before = self.project.read_bytes()
        reply, result = self.request("apply", **args)
        self.assertTrue(reply["isError"], result)
        self.assertIn(code, {row["code"] for row in result["diagnostics"]}, result)
        self.assertEqual(self.project.read_bytes(), before)
        return result

    def snapshot(self):
        return json.loads(self.project.read_bytes())["nodes"]

    def native(self, program, source, expected_status, expected_crc=None):
        incoming, outgoing = self.folder / "input", self.folder / "output"
        incoming.unlink(missing_ok=True)
        if source is not None:
            incoming.write_bytes(source)
        outgoing.write_bytes(b"untouched")
        execution = run([self.folder / program, incoming.name, outgoing.name], cwd=self.folder,
                        capture_output=True, timeout=10)
        self.assertEqual(execution.returncode, expected_status, execution)
        if expected_crc is None:
            self.assertEqual(outgoing.read_bytes(), b"untouched")
        else:
            self.assertEqual(int(outgoing.read_text()) & 0xffffffff, expected_crc)
        self.assertEqual(incoming.read_bytes() if incoming.exists() else None, source)

    def test_two_buffer_bounds_produce_the_same_order_sensitive_result(self):
        self.seed()
        baseline = self.snapshot()
        symbol = "checksum"
        self.success("build", output=symbol)
        cases = (b"", b"x", bytes([0, 255]), b"abc", b"1234", bytes(range(256)))
        for data in cases:
            self.native(symbol, data, 0, crc32(data))
        self.native(symbol, None, 74)
        fold = baseline[str(self.fold)]
        self.refuse("invalid_fold_buffer_limit", revision=1, edits=[
            dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=0)),
        ])
        self.success("apply", revision=1, edits=[
            dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=4096)),
        ])
        self.assertEqual(self.snapshot(), baseline | {str(self.fold): dict(fold, max_buffer_bytes=4096)})
        self.success("build", output="large_buffer")
        for data in cases:
            self.native("large_buffer", data, 0, crc32(data))

    def test_fold_without_other_buffer_operations_links_and_counts_as_a_read(self):
        e = GraphEdits()
        path = e.node("parameter", name="file", ty="path")
        state, byte = e.parameters(["state", "byte"])
        update = e.binary("add", e.read(state), e.read(byte))
        fold = e.node("fold_file", path=e.read(path), initial=e.integer(1),
                      state=state, byte=byte, update=update, max_buffer_bytes=1)
        entry = e.function("checksum", [path], fold)
        e.requests.append(dict(op="set_entry", entry=entry))
        e.node("requirement", statement="Test a fold with no other runtime buffer",
               targets=[entry], inputs=["input"], exit_code=7, files=dict(setup=dict(input=[2, 4])))
        e.commit(self.binary, self.project)
        self.refuse("file_effect_not_allowed", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="File reads are disallowed", retained=True,
            targets=[entry], allowed_file_effects=[],
        ))])
        self.success("deliver", revision=1, output="small", edits=[])
        data = self.folder / "data"
        data.write_bytes(bytes([2, 4]))
        result = run([self.folder / "small", data], timeout=5)
        self.assertEqual(result.returncode, 7)

    def test_fold_charges_the_existing_budget_before_later_output(self):
        self.seed(twice=True)
        def example(statement, content, status, expected):
            return dict(kind="requirement", statement=statement, retained=True, targets=[self.entry],
                        inputs=["input", "output"], exit_code=status,
                        files=dict(setup=dict(input=content, output="untouched"),
                                   expect=dict(input=content, output=expected)))

        content = b"abc"
        observed = crc32(content + content)
        value = observed if observed < 2**31 else observed - 2**32
        requirements = [
            dict(kind="requirement", statement="Share seven read bytes across folds", retained=True,
                 targets=[self.entry], file_read_limits=[dict(max_bytes=7, scope="per_invocation")]),
            dict(kind="requirement", statement="Read input and write output", retained=True, targets=[self.entry],
                 allowed_file_effects=[dict(effect="read", argument=0), dict(effect="write", argument=1)]),
            example("Pass when both folds fit", "abc", 0, str(value)),
            example("Fail before touching output", "abcd", 65, "untouched"),
        ]
        result = self.success("deliver", revision=1, output="limited", edits=[
            dict(op="insert", node=requirement) for requirement in requirements
        ])
        self.assertEqual(result["artifact"]["status"], "published")
        self.assertEqual(len(result["verified_requirements"]), 2)
        self.native("limited", content, 0, observed)
        self.native("limited", b"abcd", 65)

    def test_host_profile_pins_the_fold_buffer_and_publishes_the_reviewed_artifact(self):
        self.seed()
        self.success("apply", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="Keep the result for empty files", retained=True,
            targets=[self.entry], inputs=["input", "output"], exit_code=0,
            files=dict(setup=dict(input=""), expect=dict(output="0")),
        ))])
        before = self.project.read_bytes()
        git(self.folder, "init", "--quiet")
        git(self.folder, "add", "--", self.project.name)
        git(self.folder, "commit", "--quiet", "-m", "Approve the checksum behavior")
        baseline = git(self.folder, "rev-parse", "HEAD").stdout.strip()
        configuration = self.folder / "release.json"
        request = dict(revision=2, edits=[], output="deployment")

        def configure(cap, artifact="executable"):
            fields = dict(format=1, artifact=artifact, preserve_from=baseline, max_fold_buffer_bytes=cap)
            configuration.write_text(json.dumps(fields), encoding="utf-8")

        def reject(code, **extra):
            response, result = self.request("deliver", **request, **extra)
            self.assertTrue(response["isError"], result)
            self.assertEqual(result["diagnostics"][0]["code"], code, result)
            self.assertEqual(self.project.read_bytes(), before)
            self.assertFalse((self.folder / "deployment").exists())

        with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(configuration)}):
            configure(0)
            reject("invalid_release_policy", dry_run=True)
            configure(1, "dylib")
            reject("invalid_release_policy", dry_run=True)
            configure(3)
            whole = self.success("deliver", **request, dry_run=True)
            configure(1)
            reject("release_preflight_changed", expected_preflight_sha256=whole["preflight_sha256"])
            reject("release_policy_conflict", dry_run=True, max_fold_buffer_bytes=3)
            bounded = self.success("deliver", **request, dry_run=True)
            self.assertNotEqual(whole["artifact"]["sha256"], bounded["artifact"]["sha256"])
            self.assertEqual(len(bounded["verified_requirements"]), 1)
            published = self.success("deliver", **request, expected_preflight_sha256=bounded["preflight_sha256"])
            self.assertEqual(published["artifact"]["status"], "published")
            self.assertEqual(published["artifact"]["sha256"], bounded["artifact"]["sha256"])
            self.assertEqual(published["max_fold_buffer_bytes"], 1)
            self.assertEqual(self.project.read_bytes(), before)
            fold = self.snapshot()[str(self.fold)]
            affected = self.success("deliver", revision=2, output="next_deployment", dry_run=True, edits=[
                dict(op="replace", id=self.fold, node=dict(fold, max_buffer_bytes=4)),
            ])
            self.assertEqual(affected["preservation"]["checks"]["old_examples"]["passed"], 1, affected)
        self.assertEqual(self.project.read_bytes(), before)
        self.native("deployment", b"123456789", 0, crc32(b"123456789"))

    def test_update_scope_rejects_recursion_captures_and_forbidden_calls(self):
        self.seed()
        nodes = self.snapshot()
        e = GraphEdits(1, self.next_id)
        recursion = [e.read(param) for param in nodes[str(self.step)]["params"]]
        replace = dict(op="replace", id=nodes[str(self.step)]["result"],
                       node=dict(kind="call", function=self.step, args=recursion))
        self.refuse("invalid_fold_update", revision=1, edits=[*e.requests[1:], replace])
        e = GraphEdits(1, self.next_id)
        body = nodes[str(self.step)]["body"]
        loop = e.node("while", condition=e.node("bool", value=True), body=e.node("block", statements=[]))
        self.refuse("invalid_fold_update", revision=1, edits=[*e.requests[1:],
            dict(op="replace", id=body, node=dict(kind="block", statements=[*nodes[str(body)]["statements"], loop])),
        ])
        argument = nodes[str(self.update)]["args"][0]
        self.refuse("binding_out_of_scope", revision=1, edits=[
            dict(op="replace", id=argument, node=dict(kind="read", binding=self.input)),
        ])
        self.refuse("forbidden_call", revision=1, edits=[dict(op="insert", node=dict(
            kind="requirement", statement="Do not call the update", retained=True, targets=[self.step],
            forbid_calls=dict(modules=[self.module]),
        ))])


if __name__ == "__main__":
    unittest.main()
