"""Compare proposals against the same native release policy and committed revision."""

from ctypes import CDLL
from hashlib import sha256
import json
import os
from pathlib import Path
from select import select
from shlex import quote
from shutil import which
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.support import GraphEdits, call, git, initialized_executable, regression_binary, rpc_requests
from benchmarks.migration.release_analysis import seed
from benchmarks.migration.retained_preflight import approved, confirmation, pinned_proposal, project


class ReleasePreflightTests(unittest.TestCase):
    binary = regression_binary()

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

            def deliver(edits, preview, **options):
                return call(self.binary, graph, "deliver", dict(
                    revision=1, output=output.name, edits=edits, dry_run=preview, **options))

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
                            accepted = report
                sha = accepted["preflight_sha256"]
                expected = dict(expected_preflight_sha256=sha)
                changed = [*candidate("add"), dict(op="insert", node=dict(
                    kind="requirement", statement="A new unreviewed requirement", targets=[entry]))]
                fixed_policy = policy.read_bytes()
                for name, edits, contents in (("program", changed, fixed_policy),
                                               ("policy", candidate("add"), fixed_policy + b"\n")):
                    with self.subTest(changed=name):
                        policy.write_bytes(contents)
                        response, mismatched = deliver(edits, False, **expected)
                        self.assertTrue(response["isError"], mismatched)
                        self.assertEqual(mismatched["diagnostics"][0]["code"], "release_preflight_changed")
                        self.assertEqual(graph.read_bytes(), before)
                        self.assertFalse(output.exists())
                policy.write_bytes(fixed_policy)
                response, report = deliver(candidate("add"), False, **expected)
            self.assertFalse(response["isError"], report)
            self.assertEqual(report["revision"], 2)
            self.assertEqual(report["artifact"]["status"], "published")
            digest = sha256(output.read_bytes()).hexdigest()
            self.assertEqual(report["native_probe"]["artifact_sha256"], digest)
            self.assertEqual(accepted["artifact"]["sha256"], digest)
            self.assertEqual(report["artifact"]["sha256"], digest)
            self.assertEqual(report["preflight_sha256"], sha)
            self.assertEqual(run([output, "2"], cwd=root, timeout=10).returncode, 19)

    def test_tracked_allocations_replay_the_reviewed_preview_across_processes(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            run([self.binary, "track-ids", graph], check=True, capture_output=True, timeout=20)
            original = graph.read_bytes()
            base_graph = json.loads(original)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve a tracked baseline")
            base = git(root, "rev-parse", "HEAD").stdout.strip()
            policy = root / "release.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=base)))
            destination = root / "product"

            statement = "Retain the exit code for the new invocation"
            requirement = dict(kind="requirement", statement=statement, retained=True,
                               targets=[base_graph["entry"]], exit_code=17)
            original_edits = [dict(op="insert", node=requirement)]

            def deliver(**args):
                request = dict(revision=base_graph["revision"], output=destination.name, edits=original_edits)
                request.update(args)
                return call(self.binary, graph, "deliver", request)

            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                response, preview = deliver(dry_run=True)
                self.assertFalse(response["isError"], preview)
                response, independent = deliver(dry_run=True)
                self.assertFalse(response["isError"], independent)
                nonce = preview["preflight_allocation_nonce"]
                self.assertNotEqual(nonce, independent["preflight_allocation_nonce"])
                self.assertNotEqual(preview["preflight_sha256"], independent["preflight_sha256"])
                self.assertEqual(preview["artifact"]["sha256"], independent["artifact"]["sha256"])

                expected = dict(expected_preflight_sha256=preview["preflight_sha256"])
                changed = dict(op="insert", node=dict(requirement, statement=statement + "."))
                cases = [
                    ("release_preflight_allocation_required", expected),
                    ("release_preflight_changed", dict(expected,
                        preflight_allocation_nonce=nonce, output="unreviewed-name")),
                    ("release_preflight_changed", dict(expected,
                        preflight_allocation_nonce=independent["preflight_allocation_nonce"])),
                    ("release_preflight_changed", dict(expected,
                        preflight_allocation_nonce=nonce, edits=[changed])),
                    ("invalid_arguments", dict(preflight_allocation_nonce=nonce)),
                ]
                for code, arguments in cases:
                    with self.subTest(code=code, arguments=arguments):
                        failure, report = deliver(**arguments)
                        self.assertTrue(failure["isError"], report)
                        self.assertEqual(report["diagnostics"][0]["code"], code)
                        self.assertEqual(graph.read_bytes(), original)
                        self.assertFalse(destination.exists())
                        self.assertFalse((root / "unreviewed-name").exists())

                response, released = deliver(**expected, preflight_allocation_nonce=nonce)
                self.assertFalse(response["isError"], released)
            self.assertEqual(released["revision"], preview["candidate_revision"])
            self.assertEqual(released["preflight_sha256"], preview["preflight_sha256"])
            self.assertEqual(sha256(destination.read_bytes()).hexdigest(), preview["artifact"]["sha256"])
            saved = json.loads(graph.read_bytes())
            inserted = str(base_graph["next_id"])
            self.assertEqual(saved["nodes"][inserted], requirement)
            self.assertEqual(set(saved["tracked_ids"]["origins"]), {inserted})
            self.assertEqual(run([destination], timeout=5).returncode, 17)

    def test_a_new_output_cannot_reuse_a_retained_approval(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            original = graph.read_bytes()
            entry = json.loads(original)["entry"]
            args = dict(revision=1, dry_run=True, retain_preflight=True, edits=[
                dict(op="insert", node=dict(kind="requirement",
                    statement="Review the candidate by output name", targets=[entry]))])
            with project(self.binary, graph, approved(root)) as call:
                first, _ = call(dict(args, output="first-product"))
                second, _ = call(dict(args, output="second-product"))
                self.assertEqual(first["artifact"]["sha256"], second["artifact"]["sha256"])
                self.assertNotEqual(first["preflight_sha256"], second["preflight_sha256"])
                call(confirmation(first), code="preflight_not_retained")
                self.assertEqual(graph.read_bytes(), original)
                self.assertFalse((root / "first-product").exists())
                self.assertFalse((root / "second-product").exists())
                release, _ = call(confirmation(second))
            output = root / "second-product"
            self.assertEqual(release["revision"], 2)
            self.assertEqual(release["artifact"]["output"], str(output))
            self.assertEqual(sha256(output.read_bytes()).hexdigest(), second["artifact"]["sha256"])
            self.assertEqual(run([output], timeout=5).returncode, 17)
            self.assertFalse((root / "first-product").exists())

    def test_preflight_can_bind_an_existing_revision_using_only_a_pinned_baseline(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve the executable")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            policy = root / "approved.json"
            policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline)))
            original = graph.read_bytes()
            output = root / "verified"
            request = dict(revision=1, edits=[], output=output.name)
            with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
                response, preview = call(self.binary, graph, "deliver", dict(request, dry_run=True))
                self.assertFalse(response["isError"], preview)
                self.assertEqual((preview["revision"], preview["candidate_revision"]), (1, 1))
                self.assertFalse(output.exists())
                supplied = dict(request, expected_preflight_sha256=preview["preflight_sha256"])
                response, refusal = call(self.binary, graph, "deliver", dict(supplied, dry_run=True))
                self.assertTrue(response["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"], "invalid_arguments")
                os.environ.pop("MIZUME_RELEASE_POLICY")
                response, refusal = call(self.binary, graph, "deliver", supplied)
                self.assertTrue(response["isError"], refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"], "invalid_arguments")
                self.assertFalse(output.exists())
                os.environ["MIZUME_RELEASE_POLICY"] = str(policy)
                response, release = call(self.binary, graph, "deliver", supplied)
            self.assertFalse(response["isError"], release)
            self.assertEqual(release["revision"], 1)
            self.assertEqual(release["artifact"]["sha256"], sha256(output.read_bytes()).hexdigest())
            self.assertEqual(preview["artifact"]["sha256"], release["artifact"]["sha256"])
            self.assertEqual(graph.read_bytes(), original)

    def test_retained_approval_keeps_checked_history_and_plan_without_reading_them_again(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "project"
            cases, filename = seed(self.binary, root, "executable", 1)
            graph = root / filename
            original = graph.read_bytes()
            baseline = cases["approved"][0]["preserve_from"]
            approvals, edits = pinned_proposal(self.binary, graph, baseline)
            policy = approved(root, **approvals)
            policy_bytes = policy.read_bytes()
            initial = json.loads(original)
            foreign = GraphEdits(initial["revision"], initial["next_id"])
            foreign.node("c_import", symbol="fixture_import", signature=dict(params=[], returns="i32"))
            foreign.commit(self.binary, graph)
            git(root, "add", graph.name)
            git(root, "commit", "-qm", "A baseline with external native code")
            foreign_baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            graph.write_bytes(original)

            executable = root / "with-history"
            arguments = dict(revision=1, edits=edits, output=executable.name,
                             dry_run=True, retain_preflight=True)
            no_history = root / "deny-history"
            toolchain = root / "tools"
            toolchain.mkdir()
            git_wrapper = toolchain / "git"
            git_wrapper.write_text('#!/bin/sh\n[ -e deny-history ] && exit 91\n'
                                   f'exec {quote(which("git"))} "$@"\n')
            git_wrapper.chmod(0o755)
            path = os.pathsep.join((str(toolchain), os.environ["PATH"]))
            with project(self.binary, graph, policy, PATH=path) as exchange:
                exchange(dict(arguments, edits=[]), code="planned_requirements_unmet")
                approved(root, **{**approvals, "preserve_from": foreign_baseline})
                exchange(arguments, code="preflight_retention_unavailable")
                policy.write_bytes(policy_bytes)
                preview, _ = exchange(arguments)
                self.assertTrue(preview["retained_preflight"])
                self.assertEqual(preview["preservation"]["base_commit"], baseline)
                self.assertEqual(preview["preservation"]["checks"]["baseline_comparison"]["passes_in_both"], 1)
                self.assertEqual(preview["planned_requirements"]["plan_commit"], approvals["plan_from"])
                self.assertEqual(preview["planned_requirements"]["satisfied"], 2)
                self.assertEqual(graph.read_bytes(), original)
                self.assertFalse(executable.exists())
                approved(root, **{**approvals, "preserve_from": foreign_baseline})
                exchange(confirmation(preview), code="release_policy_changed")
                policy.write_bytes(policy_bytes)
                no_history.touch()
                replay = dict(revision=1, edits=edits, output=executable.name,
                              expected_preflight_sha256=preview["preflight_sha256"])
                exchange(replay, code="invalid_repair_history")
                self.assertFalse(executable.exists())
                self.assertEqual(graph.read_bytes(), original)
                released, _ = exchange(confirmation(preview))
            self.assertEqual(released["revision"], 2)
            self.assertEqual(released["preservation"], preview["preservation"])
            self.assertEqual(released["planned_requirements"], preview["planned_requirements"])
            self.assertEqual(sha256(executable.read_bytes()).hexdigest(), preview["artifact"]["sha256"])
            self.assertEqual(run([executable], timeout=5).returncode, 7)

    def test_retained_shared_library_keeps_the_verified_artifact_and_observation(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "project"
            cases, filename = seed(self.binary, root, "dylib", 1)
            graph = root / filename
            original = graph.read_bytes()
            baseline = cases["approved"][0]["preserve_from"]
            approvals, edits = pinned_proposal(self.binary, graph, baseline)
            policy = approved(root, artifact="dylib", **approvals)
            destination = root / cases["approved"][0]["output"]
            request = dict(revision=1, edits=edits, output=destination.name, dry_run=True,
                           retain_preflight=True, export_library_evidence=True)
            with project(self.binary, graph, policy) as exchange:
                preview, _ = exchange(request)
                self.assertTrue(preview["retained_preflight"])
                self.assertEqual(preview["planned_requirements"]["satisfied"], 2)
                self.assertEqual(preview["preservation"]["checks"]["baseline_comparison"]["passes_in_both"], 1)
                self.assertEqual(graph.read_bytes(), original)
                self.assertFalse(destination.exists())
                published, _ = exchange(confirmation(preview))
            self.assertEqual(published["baseline_evidence"], preview["baseline_evidence"])
            self.assertEqual(published["artifact"]["sha256"], preview["artifact"]["sha256"])
            self.assertEqual(sha256(destination.read_bytes()).hexdigest(), published["artifact"]["sha256"])
            self.assertEqual(CDLL(str(destination)).result(), 7)
            self.assertEqual(json.loads(graph.read_bytes())["revision"], 2)

    def test_preflight_does_not_overwrite_a_git_checkout_in_an_open_session(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = initialized_executable(self.binary, root)
            git(root, "init", "--quiet")
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Approve the executable")
            baseline = git(root, "rev-parse", "HEAD").stdout.strip()
            entry = json.loads(graph.read_bytes())["entry"]

            def append_intent(text):
                return [dict(op="insert", node=dict(kind="requirement", statement=text, targets=[entry]))]

            response, change = call(self.binary, graph, "apply", dict(revision=1, edits=append_intent("Other branch")))
            self.assertFalse(response["isError"], change)
            other = graph.read_bytes()
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Save the other branch")
            alternate = git(root, "rev-parse", "HEAD").stdout.strip()
            git(root, "checkout", "--quiet", "--detach", baseline)
            response, change = call(self.binary, graph, "apply", dict(revision=1, edits=append_intent("Session branch")))
            self.assertFalse(response["isError"], change)
            git(root, "add", graph.name)
            git(root, "commit", "--quiet", "-m", "Save a different graph at the same revision")
            self.assertEqual(json.loads(other)["revision"], change["revision"])
            response, inspected = call(self.binary, graph, "overview", {"include_snapshot_sha256": True})
            self.assertFalse(response["isError"], inspected)
            self.assertEqual(inspected["revision"], change["revision"])
            snapshot = inspected["snapshot_sha256"]
            self.assertRegex(snapshot, r"^[0-9a-f]{64}$")
            approval = root / "approved.json"
            approval.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline)))
            env = dict(os.environ, MIZUME_RELEASE_POLICY=str(approval))
            args = dict(revision=change["revision"], edits=append_intent("Candidate"), output="verified")
            with Popen([self.binary, "mcp", graph], stdin=PIPE, stdout=PIPE, cwd=root, env=env, bufsize=0) as session:
                def receive():
                    self.assertTrue(select([session.stdout], [], [], 20)[0], "MCP response timed out")
                    return json.loads(session.stdout.readline())

                session.stdin.write(rpc_requests([("deliver", dict(args, dry_run=True, retain_preflight=True))]))
                self.assertEqual(receive()["id"], 1)
                preview = receive()["result"]
                self.assertFalse(preview["isError"], preview)
                preview_body = json.loads(preview["content"][0]["text"])
                self.assertTrue(preview_body["retained_preflight"])
                sha = preview_body["preflight_sha256"]
                same_contents = root / "replacement.spg.json"
                same_contents.write_bytes(graph.read_bytes())
                same_contents.replace(graph)
                replay = dict(jsonrpc="2.0", id=3, method="tools/call", params=dict(
                    name="deliver", arguments=dict(args, dry_run=True)))
                session.stdin.write(json.dumps(replay).encode() + b"\n")
                repeated = receive()["result"]
                self.assertFalse(repeated["isError"], repeated)
                self.assertEqual(json.loads(repeated["content"][0]["text"])["preflight_sha256"], sha)
                git(root, "checkout", "--quiet", "--detach", alternate)
                self.assertEqual(graph.read_bytes(), other)
                for index, (tool, arguments, code) in enumerate((
                    ("deliver", dict(args, expected_preflight_sha256=sha), "release_preflight_changed"),
                    ("deliver", dict(args, edits=[]), "saved_snapshot_changed"),
                    ("apply", dict(revision=args["revision"], edits=args["edits"]), "saved_snapshot_changed"),
                ), start=4):
                    invoke = dict(jsonrpc="2.0", id=index, method="tools/call",
                                  params=dict(name=tool, arguments=arguments))
                    session.stdin.write(json.dumps(invoke).encode() + b"\n")
                    refused = receive()["result"]
                    self.assertTrue(refused["isError"], refused)
                    report = json.loads(refused["content"][0]["text"])
                    self.assertEqual(report["diagnostics"][0]["code"], code)
                    self.assertEqual(graph.read_bytes(), other)
                    self.assertFalse((root / args["output"]).exists())
                refresh = dict(jsonrpc="2.0", id=7, method="tools/call", params=dict(
                    name="overview", arguments=dict(refresh=True, include_snapshot_sha256=True)))
                session.stdin.write(json.dumps(refresh).encode() + b"\n")
                view = receive()["result"]
                self.assertFalse(view["isError"], view)
                current = json.loads(view["content"][0]["text"])
                self.assertEqual(current["revision"], args["revision"])
                self.assertNotEqual(current["snapshot_sha256"], snapshot)
                finish = dict(jsonrpc="2.0", id=8, method="tools/call", params=dict(
                    name="deliver", arguments=dict(publish_preflight_sha256=sha)))
                session.stdin.write(json.dumps(finish).encode() + b"\n")
                refused = receive()["result"]
                self.assertTrue(refused["isError"], refused)
                result = json.loads(refused["content"][0]["text"])
                self.assertEqual(result["diagnostics"][0]["code"], "preflight_not_retained")
                self.assertEqual(graph.read_bytes(), other)
                self.assertFalse((root / args["output"]).exists())
                session.stdin.close()

            requested = dict(revision=args["revision"], edits=args["edits"], snapshot_sha256=snapshot)
            for tool, arguments in (
                ("apply", requested),
                ("deliver", dict(requested, output=args["output"], dry_run=True)),
                ("deliver", dict(requested, output=args["output"])),
            ):
                reopened, refused = call(self.binary, graph, tool, arguments)
                self.assertTrue(reopened["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "stale_snapshot")
                self.assertEqual(graph.read_bytes(), other)
                self.assertFalse((root / args["output"]).exists())

            status, alternate_view = call(self.binary, graph, "overview", {"include_snapshot_sha256": True})
            self.assertFalse(status["isError"], alternate_view)
            alternate_digest = alternate_view["snapshot_sha256"]
            self.assertNotEqual(alternate_digest, snapshot)
            graph.write_text(json.dumps(json.loads(other), sort_keys=True, separators=(",", ":")))
            rewritten = graph.read_bytes()
            self.assertNotEqual(rewritten, other)
            for overrides, code in (
                (dict(snapshot_sha256=alternate_digest, revision=0), "stale_revision"),
                (dict(snapshot_sha256="C" * 64), "invalid_arguments"),
            ):
                status, refused = call(self.binary, graph, "apply", {**requested, **overrides})
                self.assertTrue(status["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], code)
                self.assertEqual(graph.read_bytes(), rewritten)

            guarded = dict(requested, snapshot_sha256=alternate_digest)
            status, presented = call(self.binary, graph, "deliver",
                                     dict(guarded, output=args["output"], dry_run=True))
            self.assertFalse(status["isError"], presented)
            self.assertEqual(presented["artifact"]["status"], "verified")
            self.assertEqual(graph.read_bytes(), rewritten)
            self.assertFalse((root / args["output"]).exists())

            reopened, accepted = call(self.binary, graph, "apply", guarded)
            self.assertFalse(reopened["isError"], accepted)
            self.assertEqual(accepted["revision"], args["revision"] + 1)
            statements = {node["statement"] for node in json.loads(graph.read_bytes())["nodes"].values()
                          if node["kind"] == "requirement"}
            self.assertIn("Other branch", statements)
            self.assertIn("Candidate", statements)

            final_spg = graph.read_bytes()
            status, published_base = call(self.binary, graph, "overview", {"include_snapshot_sha256": True})
            self.assertFalse(status["isError"], published_base)
            status, publication = call(self.binary, graph, "deliver", dict(
                revision=published_base["revision"], snapshot_sha256=published_base["snapshot_sha256"],
                edits=[], output=args["output"]))
            self.assertFalse(status["isError"], publication)
            self.assertEqual(publication["artifact"]["status"], "published")
            self.assertTrue((root / args["output"]).is_file())
            self.assertEqual(graph.read_bytes(), final_spg)
