"""Test reachable file operations, retained policies, and incomplete SPG slices through MCP."""
import json
import tempfile
from pathlib import Path
import unittest

from api_migration import GraphEdits, ROOT
from literal_repair_replay import call


class FileEffectTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.graph = Path(work.name)/"effects.spg.json"

    def tool(self, name, **args):
        response, body = call(self.binary, self.graph, name, args)
        return response["isError"], body

    def success(self, name, **args):
        failed, body = self.tool(name, **args)
        self.assertFalse(failed, body)
        return body

    def test_retained_policy_checks_indirect_file_writes(self):
        e = GraphEdits()
        path = e.node("parameter", name="path", ty="path")
        read_file = e.node("byte_buffer", name="input", source=e.read(path))
        reader = e.node("function", name="reader", params=[path], returns="i32",
                        body=e.node("block", statements=[read_file]), result=e.node("byte_len", buffer=read_file))
        output = e.node("parameter", name="path", ty="path")
        data = e.node("byte_buffer", name="output")
        save = e.node("save_bytes", buffer=data, path=e.read(output))
        writer = e.node("function", name="writer", params=[output], returns="i32",
                        body=e.node("block", statements=[data,save]), result=e.integer(0))
        facade_path = e.node("parameter", name="path", ty="path")
        arg = e.read(facade_path)
        forwarded = e.node("call", function=reader, args=[arg])
        facade = e.function("facade", [facade_path], forwarded)
        e.node("module", name="files", functions=[reader,writer,facade], exports=[facade])
        e.requests.append(dict(op="set_entry", entry=facade))
        assurance = e.node("requirement", statement="The façade may read and preserves its inputs",
                           retained=True, targets=[facade], allowed_file_effects=["read"])
        native = e.node("requirement", statement="Report input length", targets=[facade], exit_code=3,
                        inputs=["data"], files={"setup":{"data":"ABC"},"expect":{"data":"ABC"}})
        e.commit(self.binary,self.graph)

        overview = self.success("overview", include_file_effects=True, names=["facade"])["roots"]
        self.assertEqual(overview[0]["file_effects"], {"read":{"function":reader,"operation":read_file,
                                                              "first_call":forwarded}})
        writes = self.success("overview", file_effect="write")["roots"]
        self.assertEqual([row["id"] for row in writes], [writer])
        self.assertEqual(writes[0]["file_effects"], {"write":{"function":writer,"operation":save}})
        verified = self.success("verify")
        self.assertEqual(verified["structural"], [assurance])
        self.assertTrue(any(row["requirement"]==native and row["passed"] for row in verified["checks"]))

        baseline = self.graph.read_bytes()
        failed, body = self.tool("apply", revision=1, edits=[
            dict(op="replace", id=forwarded, node={"kind":"call","function":writer,"args":[arg]}),
        ])
        self.assertTrue(failed)
        diagnostic, = body["diagnostics"]
        self.assertEqual(diagnostic["code"], "file_effect_not_allowed")
        self.assertEqual(diagnostic["node"], assurance)
        self.assertEqual(diagnostic["file_effect"], {
            "target":facade, "effect":"write",
            "witness":{"function":writer,"operation":save,"first_call":forwarded},
        })
        self.assertEqual(self.graph.read_bytes(), baseline)

        # Keep the recursive call in a branch that the native fixture does not take.
        state = json.loads(baseline)
        extra = GraphEdits(1,state["next_id"])
        cyclic = extra.node("call", function=facade, args=[extra.read(path)])
        use = extra.node("let", name="unused", ty="i32", value=cyclic)
        branch = extra.node("if", condition=extra.node("bool", value=False),
                             then_block=extra.node("block", statements=[use]),
                             else_block=extra.node("block", statements=[]))
        reader_body = state["nodes"][str(reader)]["body"]
        self.success("apply", revision=1, verify=True, edits=[
            *extra.requests[1:], dict(op="replace",id=reader_body,
                                     node={"kind":"block","statements":[read_file,branch]}),
        ])
        reads = self.success("overview", file_effect="read")["roots"]
        self.assertEqual([row["id"] for row in reads], [reader,facade])
        self.assertEqual(reads[1]["file_effects"], overview[0]["file_effects"])

    def test_hole_status_propagates_and_resolves_without_weakening_policy(self):
        e = GraphEdits()
        hole = e.node("hole", ty="i32")
        pending_function = e.function("pending", [], hole)
        first_hop = e.node("call", function=pending_function, args=[])
        outer = e.function("outer", [], first_hop)
        assurance = e.node("requirement", statement="The outer function may use neither file effect",
                           retained=True, targets=[outer], allowed_file_effects=[])
        e.commit(self.binary,self.graph)
        verification = self.success("verify")
        self.assertNotIn("structural", verification)
        witness = {"function":pending_function,"operation":hole,"first_call":first_hop}
        self.assertEqual(verification["pending_file_effects"],
                         [{"requirement":assurance, "target":outer, "witness":witness}])
        projected = self.success("overview", names=["outer"], include_file_effects=True)["roots"]
        self.assertEqual(projected[0]["file_effects"], {"pending":witness})
        self.assertEqual(self.success("verify", summary=True)["pending_file_effect_count"], 1)
        self.success("apply",revision=1,edits=[{"op":"replace","id":hole,"node":{"kind":"i32","value":0}}])
        now = self.success("verify")
        self.assertNotIn("pending_file_effects", now)
        self.assertEqual(now["structural"], [assurance])
