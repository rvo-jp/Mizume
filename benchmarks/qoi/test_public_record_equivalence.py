"""Check logical public records and confirm typed counterexamples through native execution."""

import os
from pathlib import Path
from shutil import which
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.qoi.qoi_module_proofs import checkpoint
from benchmarks.qoi.qoi_record_proof import checked


@unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"), "requires Z3")
class PublicRecordEquivalenceTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_field_order_is_independent_of_public_values_and_counterexamples(self):
        with TemporaryDirectory() as work:
            graph = Path(work).resolve() / "records.spg.json"
            e = GraphEdits()
            first = e.node("record_field",name="first",ty="i32")
            last = e.node("record_field",name="last",ty="i32")
            size = e.node("record_field",name="size",ty="size")
            active = e.node("record_field",name="active",ty="bool")
            fields = [first,size,last,active]
            record = e.node("record_type",name="Data",fields=fields)
            unit = e.node("record_type",name="Unit",fields=[])
            source = e.node("parameter",name="source",ty=dict(record=record))
            empty = e.node("parameter",name="unit",ty=dict(record=unit))

            def get(field):
                return e.node("record_get",value=e.read(source),field=field)

            result = e.node("let",name="result",ty=dict(record=record),value=e.read(source))
            read = {field:get(field) for field in fields}
            branch_record = e.node("record_value",record=record,
                fields=[dict(field=field,value=read[field]) for field in fields])
            update = e.node("set",binding=result,value=branch_record)
            cutoff = e.node("size",value="18446744073709551614")
            guard = e.binary("and",get(active),e.binary("size_less_than",cutoff,get(size)))
            branch = e.node("if",condition=guard,then_block=e.node("block",statements=[update]),
                            else_block=e.node("block",statements=[]))
            function = e.node("function",name="compute",params=[source,empty],returns=dict(record=record),
                              body=e.node("block",statements=[result,branch]),result=e.read(result))
            e.node("module",name="api",functions=[function],exports=[function])
            ordinary = dict(record=record,fields={first:1,last:2,active:True,size:dict(size=7)})
            e.node("requirement",statement="Keep an ordinary example",targets=[function],
                   inputs=[ordinary,dict(record=unit,fields={})],expected_result=ordinary,retained=True)
            e.commit(self.binary,graph)
            git(graph.parent,"init","--quiet")
            approved = checkpoint(graph,"Approve the public record result")

            reorder = dict(op="replace",id=record,node=dict(kind="record_type",name="Data",
                                                          fields=[active,last,size,first]))
            retained = dict(op="insert",node=dict(kind="requirement",statement="Keep the logical record result",
                            targets=[function],preserve_result_from=approved,retained=True))
            accepted = checked(self.binary,graph,"apply",dict(revision=1,verify=True,edits=[reorder,retained]))
            self.assertEqual(len(accepted["verified_result_equivalence"]),1)

            wrong = dict(read)
            wrong[first],wrong[last] = wrong[last],wrong[first]
            replace = dict(op="replace",id=branch_record,node=dict(kind="record_value",record=record,
                           fields=[dict(field=field,value=wrong[field]) for field in fields]))
            original = graph.read_bytes()
            reply, refused = call(self.binary,graph,"apply",dict(revision=2,verify=True,edits=[replace]))
            self.assertTrue(reply["isError"],refused)
            self.assertEqual(graph.read_bytes(),original)
            [diagnostic] = refused["diagnostics"]
            self.assertEqual(diagnostic["code"],"result_equivalence_failed")
            witness = diagnostic["result_equivalence"]
            before,after = witness["baseline_result"],witness["candidate_result"]
            self.assertEqual(witness["inputs"],[before,dict(record=unit,fields={})])
            self.assertEqual(before["fields"][str(size)],dict(size="18446744073709551615"))
            self.assertTrue(before["fields"][str(active)])
            self.assertNotEqual(before["fields"][str(first)],before["fields"][str(last)])
            self.assertEqual(after["fields"][str(first)],before["fields"][str(last)])
            self.assertEqual(after["fields"][str(last)],before["fields"][str(first)])
            self.assertEqual(after["fields"][str(size)],before["fields"][str(size)])

    def test_identical_packed_terms_can_project_different_public_fields(self):
        with TemporaryDirectory() as work:
            graph = Path(work).resolve() / "records.spg.json"
            e = GraphEdits()
            first = e.node("record_field", name="first", ty="i32")
            last = e.node("record_field", name="last", ty="i32")
            record = e.node("record_type", name="Data", fields=[first, last])
            one, two = e.integer(1), e.integer(2)
            fields = [dict(field=first, value=one), dict(field=last, value=two)]
            result = e.node("record_value", record=record, fields=fields)
            function = e.node("function", name="compute", params=[], returns=dict(record=record),
                              body=e.node("block", statements=[]), result=result)
            e.node("module", name="api", functions=[function], exports=[function])
            e.commit(self.binary, graph)
            git(graph.parent, "init", "--quiet")
            approved = checkpoint(graph, "Approve both logical values")

            edits = [
                dict(op="replace", id=record, node=dict(kind="record_type", name="Data", fields=[last, first])),
                dict(op="replace", id=result, node=dict(kind="record_value", record=record,
                      fields=[dict(field=last, value=one), dict(field=first, value=two)])),
            ]
            checked(self.binary, graph, "apply", dict(revision=1, edits=edits))
            args = dict(section="equivalence", base_commit=approved, target=function)
            with patch.dict(os.environ, {"MIZUME_Z3":str(graph.with_name("missing-z3"))}):
                unresolved = checked(self.binary, graph, "review", args)
            self.assertEqual(unresolved["equivalence"], dict(status="inconclusive", reason="solver_unavailable"))
            witness = checked(self.binary, graph, "review", args)["equivalence"]
            self.assertEqual(witness["status"], "different")
            self.assertEqual(witness["baseline_result"]["fields"], {str(first):1, str(last):2})
            self.assertEqual(witness["candidate_result"]["fields"], {str(first):2, str(last):1})

    def test_added_logical_fields_change_the_signature(self):
        with TemporaryDirectory() as work:
            graph = Path(work).resolve() / "empty.spg.json"
            e = GraphEdits()
            unit = e.node("record_type",name="Unit",fields=[])
            entry = e.node("parameter",name="value",ty=dict(record=unit))
            function = e.node("function",name="identity",params=[entry],returns=dict(record=unit),
                              body=e.node("block",statements=[]),result=e.read(entry))
            e.node("module",name="api",exports=[function],functions=[function])
            e.commit(self.binary,graph)
            git(graph.parent,"init","--quiet")
            approved = checkpoint(graph,"Approve the empty data schema")
            args = dict(section="equivalence",base_commit=approved,target=function)
            initial = checked(self.binary,graph,"review",args)
            self.assertEqual(initial["equivalence"],{"status":"equivalent"})
            edits = [
                dict(op="insert",node=dict(kind="record_field",name="version",ty="i32")),
                dict(op="replace",id=unit,node=dict(kind="record_type",name="Unit",fields=[e.next_id])),
            ]
            checked(self.binary,graph,"apply",dict(revision=1,edits=edits))
            report = checked(self.binary,graph,"review",args)
            self.assertEqual(report["equivalence"],dict(status="unsupported",side="candidate",node=function,
                                                        reason="different_signature"))
