"""Compare proposals against the same native release policy and committed revision."""

from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call


class ReleasePreflightTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_preflight_checks_alternatives_before_the_intended_change_is_committed(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "proposal.spg.json"
            initial = GraphEdits()
            parameter, = initial.parameters(["offset"])
            result = initial.integer(17)
            entry = initial.function("report", [parameter], result)
            initial.requests.append(dict(op="set_entry", entry=entry))
            initial.node("requirement", statement="The old default is seventeen", retained=True,
                         targets=[entry], inputs=[0], exit_code=17)
            initial.commit(self.binary, graph)
            before = graph.read_bytes()
            source = root / "probe.c"
            source.write_text("""
#include <spawn.h>
#include <sys/wait.h>
extern char **environ;
int main(int argc, char **argv) {
    if (argc != 2) return 11;
    char offset[] = "2";
    char *child_argv[] = {argv[1], offset, 0};
    pid_t child;
    int status;
    if (posix_spawn(&child, argv[1], 0, 0, child_argv, environ)) return 12;
    if (waitpid(child, &status, 0) != child) return 13;
    return WIFEXITED(status) && WEXITSTATUS(status) == 19 ? 0 : 23;
}
""")
            probe = root / "acceptance"
            run(["clang", "-std=c17", source, "-o", probe], cwd=root,
                check=True, capture_output=True, timeout=10)
            policy = root / "release.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", native_probe=dict(
                executable=str(probe), sha256=sha256(probe.read_bytes()).hexdigest()))))
            output = root / "selected"

            def candidate(operator):
                edit = GraphEdits(revision=1, next_id=initial.next_id)
                left, right = edit.integer(17), edit.read(parameter)
                return [*edit.requests[1:], dict(op="replace", id=result, node=dict(
                    kind="binary", op=operator, left=left, right=right))]

            def deliver(edits, preview):
                return call(self.binary, graph, "deliver", dict(
                    revision=1, output=output.name, edits=edits, dry_run=preview))

            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                for operator in ("add", "subtract"):
                    with self.subTest(operator=operator):
                        response, report = deliver(candidate(operator), True)
                        self.assertEqual(graph.read_bytes(), before)
                        self.assertFalse(output.exists())
                        if operator == "subtract":
                            self.assertTrue(response["isError"], report)
                            self.assertEqual(report["diagnostics"][0]["code"], "release_probe_failed")
                        else:
                            self.assertFalse(response["isError"], report)
                            self.assertEqual(report["artifact"]["status"], "verified")
                            self.assertEqual((report["revision"], report["candidate_revision"]), (1, 2))
                            self.assertEqual(report["native_probe"]["probe_sha256"], sha256(probe.read_bytes()).hexdigest())
                response, report = deliver(candidate("add"), False)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["revision"], 2)
            self.assertEqual(report["artifact"]["status"], "published")
            self.assertEqual(report["native_probe"]["artifact_sha256"], sha256(output.read_bytes()).hexdigest())
            self.assertEqual(run([output, "2"], cwd=root, timeout=10).returncode, 19)
