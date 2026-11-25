"""Exercise pinned static C archives through native verification and review."""

from hashlib import sha256
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from api_migration import GraphEdits, ROOT, run
from draft_recovery import exchange
from literal_repair_replay import call


class NativeArchiveTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def test_pin_selects_the_archive_and_isolates_native_examples(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            assets = root / "archives"
            assets.mkdir()

            def library(extra):
                source, obj, archive = (root / f"host-{extra}.{suffix}" for suffix in ("c", "o", "a"))
                source.write_text("#include <stdint.h>\n"
                                  f"int32_t host_count(int32_t value) {{ static int calls; return value + ++calls + {extra}; }}\n")
                for command in (["clang","-std=c17","-O2","-c",source,"-o",obj],["ar","-rcs",archive,obj]):
                    code, _, error, _ = run(command,root,30)
                    self.assertEqual(code,0,error)
                digest = sha256(archive.read_bytes()).hexdigest()
                archive.rename(assets / f"{digest}.a")
                return digest

            first, second = library(0), library(1)
            graph = root / "program.spg.json"
            e = GraphEdits()
            signature = dict(params=["i32"],returns="i32")
            imported = dict(kind="c_import",symbol="host_count",signature=signature,archive=first)
            binding = e.node(**imported)
            parameter, = e.parameters(["value"])
            result = e.node("unsafe_c_call", **{"import":binding,"args":[e.read(parameter)]})
            wrapper = e.function("counter", [parameter], result)
            e.node("c_export",symbol="counter",function=wrapper,signature=signature)
            e.node("module",name="api",functions=[wrapper],exports=[wrapper])
            requirements = [e.node("requirement",statement=f"First call on input {n}", targets=[wrapper],
                                   expected_result=n+1,inputs=[n],retained=True) for n in (0,5)]
            e.commit(self.binary,graph)
            baseline = graph.with_name("baseline.spg.json")
            original = graph.read_bytes()
            baseline.write_bytes(original)

            env = {"COCTRA_NATIVE_ARCHIVES":str(assets)}
            with patch.dict(os.environ,env):
                _, events, reports = exchange(self.binary,graph,[("verify",dict(reuse=True))]*2)
                self.assertTrue(all(not e["result"]["isError"] for e in events),reports)
                self.assertEqual([r["reused_function_checks"] for r in reports],[0,0])
                expected = [(r, value) for r,value in zip(requirements,(1,6),strict=True)]
                for report in reports:
                    checked = report["function_checks"]
                    self.assertTrue(all(row["passed"] for row in checked),report)
                    self.assertEqual([(r["requirement"],r["actual"]) for r in checked],expected)
                reply, linked = call(self.binary,graph,"build",dict(artifact="dylib",output="linked.dylib"))
                self.assertFalse(reply["isError"],linked)
                self.assertTrue((root/"linked.dylib").is_file())

                for change, diagnostic in ((dict(symbol="missing_count"),"missing_native_symbol"),
                                           (dict(archive="../host.a"),"invalid_archive_digest")):
                    edit = dict(op="replace",id=binding,node={**imported,**change})
                    reply, report = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
                    self.assertTrue(reply["isError"],report)
                    self.assertEqual(report["diagnostics"][0]["code"],diagnostic)
                    self.assertEqual(graph.read_bytes(),original)

                asset = assets / f"{first}.a"
                content = asset.read_bytes()
                asset.write_bytes(content+b"changed")
                reply, invalid = call(self.binary,graph,"verify",{})
                self.assertTrue(reply["isError"],invalid)
                self.assertEqual(invalid["diagnostics"][0]["code"],"native_archive_digest_mismatch")
                asset.write_bytes(content)

                edit = dict(op="replace",id=binding,node=dict(imported,archive=second))
                reply, refused = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[edit]))
                self.assertTrue(reply["isError"],refused)
                self.assertEqual({d["node"] for d in refused["diagnostics"]},set(requirements))
                self.assertEqual(graph.read_bytes(),original)
                reply, committed = call(self.binary,graph,"apply",dict(revision=1,edits=[edit]))
                self.assertFalse(reply["isError"],committed)
                reply, reviewed = call(self.binary,graph,"review",dict(base=baseline.name,section="prior_summary",
                                       example_scope="affected",compare_baseline=True))
                self.assertFalse(reply["isError"],reviewed)
                self.assertEqual(reviewed["baseline_comparison"]["regression"],2)
                self.assertEqual([row["baseline"]["observation"]["actual"] for row in reviewed["items"]],[1,6])
                self.assertEqual([row["observation"]["actual"] for row in reviewed["items"]],[2,7])

            with patch.dict(os.environ,{"COCTRA_NATIVE_ARCHIVES":"relative"}):
                reply, unavailable = call(self.binary,graph,"verify",{})
                self.assertTrue(reply["isError"],unavailable)
                self.assertEqual(unavailable["diagnostics"][0]["code"],"native_archives_unavailable")
