"""Run approved native acceptance against the exact candidate before release."""

from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from time import sleep
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, library_name
from benchmarks.recovery.literal_repair_replay import call


CHECK_RESULT = """
#include <dlfcn.h>
#include <stdint.h>

int main(int argc, char **argv) {
    if (argc != 2) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    int32_t (*value)(int32_t) = (int32_t (*)(int32_t)) dlsym(image, "value");
    int matched = value && value(5) == 10;
    dlclose(image);
    return matched ? 0 : 23;
}
"""

CHANGE_COPY = """
#include <stdio.h>

int main(int argc, char **argv) {
    if (argc != 2) return 10;
    FILE *artifact = fopen(argv[1], "ab");
    if (!artifact) return 11;
    if (fputc(17, artifact) == EOF || fclose(artifact)) return 12;
    return 0;
}
"""


def initialized_executable(binary, root):
    graph = root / "program.spg.json"
    initial = GraphEdits()
    function = initial.function("report", [], initial.integer(17))
    initial.requests.append(dict(op="set_entry", entry=function))
    initial.node("requirement", statement="Return the defined status", retained=True,
                 targets=[function], inputs=[], exit_code=17)
    initial.commit(binary, graph)
    return graph


def compile_probe(root, name, source):
    path = root / f"{name}.c"
    path.write_text(source)
    executable = root / name
    link = ["-ldl"] if LINUX else []
    run(["clang", "-std=c17", path, *link, "-o", executable], cwd=root,
        check=True, capture_output=True, timeout=10)
    return dict(executable=str(executable), sha256=sha256(executable.read_bytes()).hexdigest())


class NativeReleaseProbeTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_a_new_executable_can_have_a_native_probe_as_its_release_policy(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            probe = compile_probe(root, "check-executable", """
#include <spawn.h>
#include <sys/wait.h>
extern char **environ;
int main(int argc, char **argv) {
    if (argc != 2) return 11;
    char *child_argv[] = {argv[1], 0};
    pid_t child;
    int status;
    if (posix_spawn(&child, argv[1], 0, 0, child_argv, environ)) return 12;
    if (waitpid(child, &status, 0) != child) return 13;
    return WIFEXITED(status) && WEXITSTATUS(status) == 17 ? 0 : 23;
}
""")
            policy = root / "host.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", native_probe=probe)))
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                reply, result = call(self.binary, graph, "deliver", dict(revision=1, edits=[], output="report"))
            self.assertFalse(reply["isError"], result)
            self.assertEqual(result["artifact"]["status"], "published")
            self.assertEqual(result["native_probe"]["artifact_sha256"], sha256((root / "report").read_bytes()).hexdigest())

    def test_a_timed_out_probe_also_stops_subprocesses_in_its_group(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            saved = graph.read_bytes()
            marker = root / "descendant-still-running"
            started = root / "descendant-started"
            trigger = root / "check-for-survivor"
            probe = compile_probe(root, "probe-timeout", f"""
#define _POSIX_C_SOURCE 200809L
#include <stdio.h>
#include <time.h>
#include <unistd.h>

int main(void) {{
    pid_t child = fork();
    if (child < 0) return 11;
    if (!child) {{
        FILE *created = fopen({json.dumps(str(started))}, "wb");
        if (!created || fclose(created)) _exit(12);
        const struct timespec delay = {{0, 10000000}};
        for (unsigned waits = 0; access({json.dumps(str(trigger))}, F_OK) != 0; waits++) {{
            if (waits == 500) _exit(13);
            nanosleep(&delay, 0);
        }}
        FILE *file = fopen({json.dumps(str(marker))}, "wb");
        if (file) fclose(file);
        _exit(0);
    }}
    for (;;) pause();
}}
""")
            policy = root / "host.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", native_probe=probe)))
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy),
                                         "MIZUME_NATIVE_TIMEOUT_MS": "2000"}):
                reply, result = call(self.binary, graph, "deliver", dict(revision=1, edits=[], output="with-probe"))
            self.assertTrue(reply["isError"], result)
            [diagnostic] = result["diagnostics"]
            self.assertEqual(diagnostic["code"], "release_probe_failed")
            self.assertEqual(diagnostic["release_probe_execution"], {"status": "timed_out"})
            self.assertTrue(started.exists())
            self.assertEqual(graph.read_bytes(), saved)
            self.assertFalse((root / "with-probe").exists())
            # A surviving child would respond after Mizume reports the timeout.
            trigger.touch()
            sleep(1.5)
            self.assertFalse(marker.exists())

    def test_release_policy_runs_the_probe_and_publishes_the_bytes_it_checked(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "candidate.spg.json"
            initial = GraphEdits()
            argument, = initial.parameters(["n"])
            factor = initial.integer(2)
            body = initial.binary("multiply", initial.read(argument), factor)
            function = initial.function("value", [argument], body)
            boundary = initial.node("c_export", symbol="value", function=function, arity=1)
            initial.node("module", name="api", functions=[function], exports=[function])
            initial.node("requirement", statement="Keep zero", retained=True, targets=[boundary],
                         inputs=[0], expected_result=0)
            initial.commit(self.binary, graph)
            git(root, "init", "--quiet")
            git(root, "add", "--", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve previous native result")
            previous = git(root, "rev-parse", "HEAD").stdout.strip()
            saved = graph.read_bytes()
            change = dict(op="replace", id=factor, node=dict(kind="i32", value=3))
            frozen = dict(revision=1, edits=[change], artifact="dylib")

            reply, accepted = call(self.binary, graph, "deliver", dict(frozen, output=library_name("without-probe")))
            self.assertFalse(reply["isError"], accepted)
            self.assertEqual(accepted["artifact"]["status"], "published")
            graph.write_bytes(saved)

            approved = compile_probe(root, "inspect-value", CHECK_RESULT)
            writer = compile_probe(root, "modify-artifact", CHANGE_COPY)
            policy = root / "trusted-release.json"
            metadata = dict(format=1, artifact="dylib", preserve_from=previous)

            def reject(probe, edits, expected):
                policy.write_text(json.dumps(dict(metadata, native_probe=probe)))
                name = library_name("not-released")
                reply, refused = call(self.binary, graph, "deliver", dict(
                    revision=1, edits=edits, output=name))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(graph.read_bytes(), saved)
                self.assertFalse((root / name).exists())
                [diagnostic] = refused["diagnostics"]
                self.assertEqual(diagnostic["code"], expected)
                return diagnostic

            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                reject(dict(writer, sha256=approved["sha256"]), [], "release_probe_approval_mismatch")
                reject(writer, [], "release_probe_artifact_changed")
                result = reject(approved, [change], "release_probe_failed")
                self.assertEqual(result["release_probe_execution"], dict(status="exited", code=23))
                policy.write_text(json.dumps(dict(metadata, native_probe=approved)))
                name = library_name("accepted")
                reply, result = call(self.binary, graph, "deliver", dict(revision=1, edits=[], output=name))
                self.assertFalse(reply["isError"], result)
                self.assertEqual(result["artifact"]["status"], "published")
                self.assertEqual(result["native_probe"], dict(
                    probe_sha256=approved["sha256"], artifact_sha256=sha256((root / name).read_bytes()).hexdigest()))
                self.assertEqual(graph.read_bytes(), saved)
