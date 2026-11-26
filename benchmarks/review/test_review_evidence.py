"""Use observations from an explicitly approved Git snapshot."""

from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import library_name
from benchmarks.recovery.draft_recovery import exchange
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


class ReviewEvidenceTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_attested_baseline_reuses_only_eligible_approved_rows(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            project = root / "nested project"
            project.mkdir()
            graph = project / "program.spg.json"
            e = GraphEdits()
            value = e.integer(3)
            function = e.function("answer", [], value)
            e.node("module", name="api", functions=[function], exports=[function])
            boundary = e.node("c_export", function=function, symbol="answer", arity=0)
            pure = e.node("requirement", statement="Return three", targets=[function],
                          retained=True, expected_result=3)
            c_entry = e.node("requirement", statement="A C caller sees three", targets=[boundary],
                             retained=True, expected_result=3)
            e.node("requirement", statement="Unretained example", targets=[function], expected_result=3)
            e.commit(self.binary, graph)
            source = graph.read_bytes()
            evidence = project / "baseline evidence.json"
            git(root, "init", "--quiet")

            def commit(message):
                git(project, "add", graph.name, evidence.name)
                git(project, "commit", "--quiet", "-m", message)
                return git(project, "rev-parse", "HEAD").decode().strip()

            reply, verified = call(self.binary, graph, "verify", {"summary":True,"export_baseline_evidence":True})
            self.assertFalse(reply["isError"],verified)
            manifest = verified["baseline_evidence"]
            self.assertEqual(manifest["passed"],[pure])
            evidence.write_text(json.dumps(manifest))
            pin = commit("approve the observed baseline")
            evidence.write_text(json.dumps(dict(manifest,passed=[c_entry])))
            bad = commit("a C boundary is ineligible")
            evidence.write_text(json.dumps(dict(manifest,graph_sha256="0" * 64)))
            stale = commit("data for another approved graph")
            compiler = dict(manifest["compiler"],mizume_sha256="0" * 64)
            evidence.write_text(json.dumps(dict(manifest,compiler=compiler)))
            mismatched_compiler = commit("data for another Mizume executable")
            evidence.write_text(json.dumps(dict(manifest, compiler=dict(compiler, target="unrelated-target"))))
            mismatched_target = commit("data recorded on a different native target")
            evidence.write_text(json.dumps(dict(manifest, compiler=dict(compiler, mizume_sha256="malformed"))))
            malformed_compiler = commit("data with an invalid toolchain digest")
            evidence.write_text("Working file is not an approved observation")

            before = json.loads(source)["nodes"][str(pure)]
            changes = [dict(op="set_requirement_retained",id=pure,retained=False),
                       dict(op="replace",id=pure,node=dict(before,statement="Keep returning three"))]
            reply, applied = call(self.binary,graph,"apply",dict(revision=1,edits=changes))
            self.assertFalse(reply["isError"],applied)
            inputs = dict(base_commit=pin,section="prior_examples",example_scope="affected",compare_baseline=True)
            reply, reviewed = call(self.binary,graph,"review",dict(inputs,baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"],reviewed)
            row, = reviewed["items"]
            self.assertEqual(row["id"],pure)
            self.assertTrue(row["baseline_recorded"])
            self.assertTrue(row["baseline_shared"])
            self.assertEqual(row["comparison"],"passes_in_both")

            requested_upgrade = dict(inputs, base_commit=mismatched_compiler, baseline_evidence=evidence.name,
                                     allow_toolchain_change=True)
            reply, upgraded = call(self.binary, graph, "review", requested_upgrade)
            self.assertFalse(reply["isError"], upgraded)
            self.assertTrue(upgraded["baseline_evidence"]["toolchain_changed"])
            [new_observation] = upgraded["items"]
            self.assertTrue(new_observation["baseline_recorded"])
            self.assertNotIn("baseline_shared", new_observation)
            self.assertEqual(new_observation["observation"]["actual"], 3)
            for rejected in (mismatched_target, malformed_compiler, stale):
                request = dict(requested_upgrade, base_commit=rejected)
                reply, error = call(self.binary, graph, "review", request)
                self.assertTrue(reply["isError"], error)
                self.assertEqual(error["diagnostics"][0]["code"], "invalid_baseline_evidence")

            _, results, replies = exchange(self.binary,graph,[
                ("review",dict(inputs,baseline_evidence=evidence.name)),
                ("review",dict(inputs,reuse=True)),
            ])
            self.assertTrue(all(not result["result"]["isError"] for result in results),replies)
            self.assertTrue(replies[0]["items"][0]["baseline_recorded"])
            self.assertNotIn("baseline_recorded",replies[1]["items"][0])
            self.assertEqual(replies[1]["reused_native_examples"],dict(baseline=0,candidate=0))

            wrong = dict(op="replace",id=value,node=dict(kind="i32",value=4))
            reply, changed = call(self.binary,graph,"apply",dict(revision=2,edits=[wrong]))
            self.assertFalse(reply["isError"],changed)
            reply, review = call(self.binary,graph,"review",dict(inputs,baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"],review)
            rows = {row["id"]:row for row in review["items"]}
            self.assertTrue(rows[pure]["baseline_recorded"])
            self.assertNotIn("baseline_shared",rows[pure])
            self.assertNotIn("baseline_recorded",rows[c_entry])
            self.assertEqual(rows[pure]["comparison"],"regression")
            self.assertEqual(rows[c_entry]["comparison"],"regression")
            self.assertEqual(rows[pure]["observation"]["actual"],4)
            self.assertEqual(rows[pure]["baseline"]["observation"]["actual"],3)

            for rejected in (bad,stale,mismatched_compiler,"HEAD"):
                request = dict(inputs,base_commit=rejected,baseline_evidence=evidence.name)
                reply, error = call(self.binary,graph,"review",request)
                self.assertTrue(reply["isError"],error)
                self.assertEqual(error["diagnostics"][0]["code"],"invalid_baseline_evidence")
            reply, error = call(self.binary,graph,"review",dict(inputs,baseline_evidence=f"../{evidence.name}"))
            self.assertTrue(reply["isError"],error)
            self.assertEqual(error["diagnostics"][0]["code"],"invalid_baseline_evidence")

    def test_recorded_c_result_can_outlive_the_old_pinned_archive(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            archives = root / "archives"
            archives.mkdir()

            def archive(value):
                source = root / "dependency.c"
                object_file = root / "dependency.o"
                library = root / f"dependency-{value}.a"
                source.write_text(f"#include <stdint.h>\nint32_t dependency(void) {{ return {value}; }}\n")
                run(["clang", "-fPIC", "-c", source, "-o", object_file], check=True,
                    capture_output=True, timeout=20)
                run(["ar", "rcs", library, object_file], check=True, capture_output=True, timeout=20)
                digest = sha256(library.read_bytes()).hexdigest()
                library.rename(archives / f"{digest}.a")
                return digest

            old_digest, next_digest = archive(3), archive(4)
            graph = root / "program.spg.json"
            evidence = root / "library-evidence.json"
            edit = GraphEdits()
            imported = edit.node("c_import", symbol="dependency", archive=old_digest,
                                 signature=dict(params=[], returns="i32"))
            invoke = edit.node("unsafe_c_call", **{"import": imported, "args": []})
            function = edit.function("answer", [], invoke)
            edit.node("module", name="api", functions=[function], exports=[function])
            boundary = edit.node("c_export", function=function, symbol="answer", arity=0)
            example = edit.node("requirement", statement="The approved C caller sees three",
                                targets=[boundary], retained=True, expected_result=3)
            edit.commit(self.binary, graph)
            git(root, "init", "--quiet")

            def checkpoint(message):
                git(root, "add", graph.name, evidence.name)
                git(root, "commit", "--quiet", "-m", message)
                return git(root, "rev-parse", "HEAD").decode().strip()

            with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives)}):
                reply, exported = call(self.binary, graph, "verify", dict(
                    strict=True, summary=True, export_library_evidence=True))
                self.assertFalse(reply["isError"], exported)
                manifest = exported["baseline_evidence"]
                self.assertEqual(manifest["format"], 3)
                self.assertEqual(manifest["passed"], [])
                self.assertEqual(manifest["library"]["passed"], [example])
                self.assertRegex(manifest["library"]["sha256"], r"^[a-f0-9]{64}$")
                evidence.write_text(json.dumps(manifest))
                approved = checkpoint("Approve the C observation with its library hash")

                invalid = dict(manifest, library=dict(manifest["library"], passed=[function]))
                evidence.write_text(json.dumps(invalid))
                malformed = checkpoint("Use an ineligible ID in the library observations")

                state = json.loads(graph.read_bytes())
                changed = dict(op="replace", id=imported,
                               node=dict(state["nodes"][str(imported)], archive=next_digest))
                reply, applied = call(self.binary, graph, "apply", dict(revision=1, edits=[changed]))
                self.assertFalse(reply["isError"], applied)
                (archives / f"{old_digest}.a").rename(root / "old-archive.a")

                query = dict(base_commit=approved, section="prior_examples", compare_baseline=True,
                             example_scope="affected")
                reply, live = call(self.binary, graph, "review", query)
                self.assertFalse(reply["isError"], live)
                [row] = live["items"]
                self.assertEqual(row["comparison"], "baseline_unchecked")
                self.assertEqual(row["observation"]["actual"], 4)

                recorded = dict(query, baseline_evidence=evidence.name)
                reply, verified = call(self.binary, graph, "review", recorded)
                self.assertFalse(reply["isError"], verified)
                [row] = verified["items"]
                self.assertEqual(verified["baseline_evidence"]["library_sha256"], manifest["library"]["sha256"])
                self.assertTrue(row["baseline_recorded"])
                self.assertNotIn("baseline_shared", row)
                self.assertEqual(row["comparison"], "regression")
                self.assertEqual(row["baseline"]["observation"]["c_export"], boundary)
                self.assertEqual(row["baseline"]["observation"]["actual"], 3)
                self.assertEqual(row["observation"]["actual"], 4)

                reply, refused = call(self.binary, graph, "review", dict(recorded, base_commit=malformed))
                self.assertTrue(reply["isError"], refused)
                self.assertEqual(refused["diagnostics"][0]["code"], "invalid_baseline_evidence")

                (archives / f"{next_digest}.a").rename(root / "next-archive.a")
                reply, unavailable = call(self.binary, graph, "review", recorded)
                self.assertFalse(reply["isError"], unavailable)
                [row] = unavailable["items"]
                self.assertTrue(row["baseline_recorded"])
                self.assertEqual(row["comparison"], "candidate_unchecked")

    def test_publication_records_the_published_library_and_final_snapshot(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "program.spg.json"
            name = library_name("published")
            edit = GraphEdits()
            value = edit.integer(3)
            function = edit.function("answer", [], value)
            edit.node("module", name="api", functions=[function], exports=[function])
            boundary = edit.node("c_export", function=function, symbol="answer", arity=0)
            edit.commit(self.binary, graph)
            run([self.binary, "track-ids", graph], check=True, capture_output=True, timeout=10)
            original = graph.read_bytes()
            state = json.loads(original)
            requirement = dict(kind="requirement", targets=[boundary], retained=True,
                               statement="The published C result is three", expected_result=3)
            request = dict(revision=state["revision"], output=name, artifact="dylib",
                           edits=[dict(op="insert", node=requirement)], export_library_evidence=True)
            ineligible = dict(request, edits=[dict(op="insert", node=dict(requirement, retained=False))])
            reply, refused = call(self.binary, graph, "deliver", ineligible)
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_baseline_evidence")
            self.assertEqual(graph.read_bytes(), original)
            self.assertFalse((root / name).exists())

            reply, published = call(self.binary, graph, "deliver", request)
            self.assertFalse(reply["isError"], published)
            self.assertEqual(published["artifact"]["status"], "published")
            manifest = published["baseline_evidence"]
            self.assertEqual(manifest["library"]["passed"], [state["next_id"]])
            self.assertEqual(manifest["library"]["sha256"], sha256((root / name).read_bytes()).hexdigest())
            self.assertEqual(published["revision"], state["revision"] + 1)

            unchanged = graph.read_bytes()
            repeated = dict(request, revision=published["revision"], edits=[])
            reply, refused = call(self.binary, graph, "deliver", repeated)
            self.assertTrue(reply["isError"], refused)
            self.assertNotIn("baseline_evidence", refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "output_exists")
            self.assertEqual(graph.read_bytes(), unchanged)

            alternate = library_name("reissued")
            reply, reissued = call(self.binary, graph, "deliver", dict(repeated, output=alternate))
            self.assertFalse(reply["isError"], reissued)
            self.assertEqual(reissued["baseline_evidence"]["graph_sha256"], manifest["graph_sha256"])
            self.assertEqual(reissued["baseline_evidence"]["library"]["sha256"],
                             sha256((root / alternate).read_bytes()).hexdigest())
            self.assertNotEqual(reissued["baseline_evidence"]["library"]["sha256"],
                                manifest["library"]["sha256"])
            self.assertEqual(graph.read_bytes(), unchanged)

            evidence = root / "approved.json"
            evidence.write_text(json.dumps(manifest))
            git(root, "init", "--quiet")
            git(root, "add", graph.name, evidence.name)
            git(root, "commit", "--quiet", "-m", "Approve the published release")
            approved = git(root, "rev-parse", "HEAD").decode().strip()
            evidence.write_text("unapproved edits in the working tree")
            release = dict(repeated, output=library_name("approved"), baseline_evidence=evidence.name)
            reply, refused = call(self.binary, graph, "deliver", release)
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_arguments")
            reply, refused = call(self.binary, graph, "deliver", dict(
                release, preserve_from=approved, baseline_evidence="missing.json"))
            self.assertTrue(reply["isError"], refused)
            self.assertEqual(refused["diagnostics"][0]["code"], "invalid_baseline_evidence")
            self.assertFalse((root / release["output"]).exists())
            self.assertEqual(graph.read_bytes(), unchanged)
            reply, released = call(self.binary, graph, "deliver", dict(release, preserve_from=approved))
            self.assertFalse(reply["isError"], released)
            self.assertEqual(released["preservation"]["baseline_evidence"],
                             {"file": evidence.name, "used": 0, "library_sha256": manifest["library"]["sha256"]})
            self.assertEqual(graph.read_bytes(), unchanged)

            wrong = dict(op="replace", id=value, node=dict(kind="i32", value=4))
            reply, changed = call(self.binary, graph, "apply", dict(revision=published["revision"], edits=[wrong]))
            self.assertFalse(reply["isError"], changed)
            reply, comparison = call(self.binary, graph, "review", dict(
                base_commit=approved, section="prior_examples", compare_baseline=True,
                example_scope="affected", baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"], comparison)
            [row] = comparison["items"]
            self.assertTrue(row["baseline_recorded"])
            self.assertEqual(row["comparison"], "regression")

    def test_recorded_outputs_cover_only_explicit_byte_assertions(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            graph = root / "program.spg.json"
            edit = GraphEdits()
            buffer = edit.node("parameter", name="buffer", ty="byte_output")
            initial = edit.integer(17)
            store = edit.node("view_write_byte", view=edit.read(buffer),
                              index=edit.node("size", value=0), value=initial)
            assigned = edit.node("let", name="assigned", ty="bool", value=store)
            body = edit.node("block", statements=[assigned])
            function = edit.node("function", name="fill", params=[buffer], returns="i32",
                                 body=body, result=edit.integer(1))
            edit.node("module", name="api", functions=[function], exports=[function])
            export = edit.node("c_export", function=function, symbol="fill",
                               signature=dict(params=["mutable_bytes"], returns="i32"))
            checked = edit.node("requirement", statement="The caller sees the approved byte", targets=[export],
                                retained=True, inputs=[{"output": {"initial": [0], "expected": [17]}}],
                                expected_result=1)
            unobserved = edit.node("requirement", statement="Check only the returned count", targets=[export],
                                   retained=True, inputs=[{"output": {"initial": [0]}}], expected_result=1)
            edit.commit(self.binary, graph)
            reply, result = call(self.binary, graph, "verify", dict(export_library_evidence=True))
            self.assertFalse(reply["isError"], result)
            manifest = result["baseline_evidence"]
            self.assertEqual(manifest["library"]["passed"], [checked])
            evidence = root / "approved.json"
            evidence.write_text(json.dumps(manifest))
            git(root, "init", "--quiet")
            git(root, "add", graph.name, evidence.name)
            git(root, "commit", "--quiet", "-m", "Approve the observed output byte")
            approved = git(root, "rev-parse", "HEAD").decode().strip()
            reply, applied = call(self.binary, graph, "apply", dict(
                revision=1, edits=[dict(op="replace", id=initial, node=dict(kind="i32", value=42))]))
            self.assertFalse(reply["isError"], applied)
            reply, reviewed = call(self.binary, graph, "review", dict(
                base_commit=approved, section="prior_examples", compare_baseline=True,
                example_scope="affected", baseline_evidence=evidence.name))
            self.assertFalse(reply["isError"], reviewed)
            rows = {row["id"]: row for row in reviewed["items"]}
            case = rows[checked]
            old = case["baseline"]["observation"]
            self.assertEqual(case["comparison"], "regression", case)
            self.assertTrue(case["baseline_recorded"])
            self.assertEqual(old["actual"], case["observation"]["actual"])
            self.assertEqual(old["outputs"], [{"argument": 0, "bytes": 1}])
            self.assertEqual(case["observation"]["outputs"][0]["first_difference"],
                             {"index": 0, "expected": 17, "actual": 42})
            self.assertNotIn("baseline_recorded", rows[unobserved])
            self.assertEqual(rows[unobserved]["comparison"], "passes_in_both")
