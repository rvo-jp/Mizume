"""Observe retained scalar examples through a separately approved record implementation."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.recovery.literal_repair_replay import call


class ReferenceRecordTests(unittest.TestCase):
    binary = ROOT / "target/release/mizume"

    def test_observation_preserves_old_output_and_checks_candidate_independently(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            git(root, "init", "--quiet")
            graph = root / "candidate.spg.json"
            reference = root / "approved.spg.json"
            e = GraphEdits()
            num, = e.parameters(["number"])
            out = e.node("parameter", name="output", ty="byte_output")

            def write_byte(edits, output, byte):
                value = edits.node("view_write_byte",view=edits.read(output),
                                   index=edits.node("size",value=0),value=edits.integer(byte))
                effect = edits.node("let",name="wrote",ty="bool",value=value)
                return edits.node("block",statements=[effect])

            old = e.node("function",name="old",params=[num,out],body=write_byte(e,out,7),
                         returns="i32",result=e.read(num))
            fixture = e.node("requirement",statement="Old status and byte",targets=[old],retained=True,
                             inputs=[4,dict(output=dict(initial=[0],expected=[7]))],expected_result=4)

            def detail(edits, name, observations):
                fields = {field:edits.node("record_field",name=field,ty=ty) for field,ty in observations}
                record = edits.node("record_type",name="Details",fields=list(fields.values()))
                n, = edits.parameters(["number"])
                buffer = edits.node("parameter",name="output",ty="byte_output")
                extra = edits.integer(13)
                status = edits.read(n)
                values = dict(status=status,extra=extra,flag=edits.node("bool",value=True))
                result = edits.node("record_value",record=record,
                                    fields=[dict(field=identifier,value=values[field])
                                            for field,identifier in fields.items()])
                body = write_byte(edits,buffer,7)
                function = edits.node("function",name=name,params=[n,buffer],body=body,
                                      returns=dict(record=record),result=result)
                return function,record,fields,extra,body

            target, record, fields, extra, _ = detail(e,"new",[("extra","i32"),("status","i32"),("flag","bool")])
            packet = e.node("parameter",name="packet",ty=dict(record=record))
            status = e.node("record_get",value=e.read(packet),field=fields["status"])
            nominal = e.function("nominal",[packet],status)
            e.node("requirement",statement="Nominal record argument",targets=[nominal],retained=True,
                   inputs=[dict(record=record,fields={str(fields[name]):value for name,value in
                                                     (("extra",13),("status",4),("flag",True))})],expected_result=4)
            e.node("module",name="entries",functions=[old,target,nominal],exports=[old,target,nominal])
            e.commit(self.binary,graph)
            baseline = graph.read_bytes()

            r = GraphEdits()
            origin, _, observed, _, body = detail(r,"reference",[("status","i32"),("flag","bool"),("extra","i32")])
            r.node("module",name="reference",functions=[origin],exports=[origin])
            r.commit(self.binary,reference)

            def approve(message):
                git(root,"add",reference.name)
                git(root,"commit","--quiet","-m",message)
                return git(root,"rev-parse","HEAD").decode().strip()

            approval = approve("Approve independent details")
            damaged = json.loads(reference.read_bytes())
            nodes = damaged["nodes"]
            wrote = nodes[str(nodes[str(body)]["statements"][0])]
            byte_literal = nodes[str(wrote["value"])]["value"]
            nodes[str(byte_literal)]["value"] = 8
            reference.write_text(json.dumps(damaged))
            wrong_output = approve("An incompatible reference writes a different byte")
            reference.write_text("Invalid working file")

            edit = {"op":"inherit_reference_examples","source_entry":old,"function":target,
                    "reference_commit":approval,"reference_snapshot":reference.name,
                    "reference_function":origin,"legacy_field":observed["status"],
                    "reference_fields":[dict(reference_field=observed[name],field=identifier)
                                        for name,identifier in fields.items()],
                    "statement":"New fields match the approved observations"}
            for variant, expected_code in (
                (dict(edit,reference_commit="HEAD"),"invalid_reference_snapshot"),
                (dict(edit,reference_snapshot="../approved.spg.json"),"invalid_reference_snapshot"),
                (dict(edit,source_entry=nominal),"invalid_reference_example"),
                (dict(edit,legacy_field=observed["flag"]),"invalid_reference_example"),
                (dict(edit,reference_fields=edit["reference_fields"][:-1]),"invalid_reference_field"),
                (dict(edit,reference_commit=wrong_output),"reference_observation_mismatch"),
            ):
                result, refusal = call(self.binary,graph,"apply",dict(revision=1,edits=[variant]))
                self.assertTrue(result["isError"],refusal)
                self.assertEqual(refusal["diagnostics"][0]["code"],expected_code)
                self.assertEqual(graph.read_bytes(),baseline)

            wrong_candidate = dict(op="replace",id=extra,node=dict(kind="i32",value=14))
            result, refusal = call(self.binary,graph,"apply",dict(revision=1,edits=[wrong_candidate,edit],verify=True))
            self.assertTrue(result["isError"],refusal)
            self.assertEqual(refusal["diagnostics"][0]["code"],"function_example_failed")
            self.assertEqual(graph.read_bytes(),baseline)

            result, accepted = call(self.binary,graph,"apply",dict(revision=1,edits=[edit,edit],verify=True))
            self.assertFalse(result["isError"],accepted)
            first, second = accepted["refactorings"]
            self.assertEqual(first,dict(edit=0,reference_commit=approval,reference_function=origin,fixture_source=old,
                                        observed_examples=1,inherited_examples=1))
            self.assertEqual(second,dict(first,edit=1,inherited_examples=0))
            old_fixture, _, new_fixture = accepted["verified_requirements"]
            self.assertEqual(old_fixture,fixture)
            saved = json.loads(graph.read_bytes())["nodes"][str(new_fixture)]
            self.assertEqual(saved["inputs"],json.loads(baseline)["nodes"][str(fixture)]["inputs"])
            self.assertEqual(saved["expected_result"],dict(record=record,fields={
                str(fields["status"]):4,str(fields["extra"]):13,str(fields["flag"]):True}))
