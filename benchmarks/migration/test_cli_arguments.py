"""Ensure a command line's declared parser participates in validation and release."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import GraphEdits, call, regression_binary


class CommandLineArgumentsTests(unittest.TestCase):
    binary = regression_binary()

    def test_retains_parsing_and_checks_the_returned_payload_type_and_effects(self):
        with TemporaryDirectory() as tmp:
            graph = Path(tmp) / "inputs.spg.json"
            e = GraphEdits()
            length = e.node("record_field",name="length",ty="size")
            record = e.node("record_type",name="Argument",fields=[length])
            ty = {"record":record}
            success = e.node("sum_variant",name="parsed",payload=ty)
            rejected = e.node("sum_variant",name="rejected")
            choice = e.node("sum_type",name="Parsed",variants=[success,rejected])
            result_type = {"sum":choice}
            text = e.node("parameter",name="text",ty="byte_view")
            raw = e.read(text)
            width = e.node("view_len",view=raw)
            value = e.node("record_value",record=record,fields=[dict(field=length,value=width)])
            parsed = e.node("sum_value",sum=choice,variant=success,payload=value)
            local = e.node("let",name="result",ty=result_type,value=parsed)
            parser_body = e.node("block",statements=[local])
            returned = e.read(local)
            parser = e.node("function",name="parse",params=[text],returns=result_type,
                            body=parser_body,result=returned)
            arg = e.node("parameter",name="arg",ty=ty)
            count = e.node("record_get",value=e.read(arg),field=length)
            entry = e.function("entry",[arg],e.node("size_low_i32",value=count))
            e.requests.append(dict(op="set_entry",entry=entry))
            parse = dict(parameter=arg,function=parser,success=success)
            cli = dict(kind="command_line",entry=entry,help="Use INPUT\n",parsers=[parse])
            spec = e.node(**cli)
            e.node("requirement",statement="The declared parser is part of the entry",targets=[entry],
                   retained=True,argv=["word"],exit_code=4,streams=dict(stdout="",stderr=""))
            e.commit(self.binary,graph)
            reply, verified = call(self.binary,graph,"verify",dict(strict=True,summary=True))
            self.assertFalse(reply["isError"],verified)
            self.assertEqual(verified["native_checks"],1)
            baseline = graph.read_bytes()

            edits = GraphEdits(revision=1,next_id=e.next_id)
            buffer = edits.node("byte_buffer",name="effect")
            write = edits.node("write_stream",stream="stdout",buffer=buffer)
            new_body = dict(kind="block",statements=[local,buffer,write])
            cases = [
                ("invalid_argument_parser",[dict(op="replace",id=spec,
                   node=cli | {"parsers":[parse | {"success":rejected}]})]),
                ("invalid_argument_parser",[dict(op="replace",id=spec,node=cli | {"parsers":[parse,parse]})]),
                ("invalid_argument_parser",[*edits.requests[1:],dict(op="replace",id=parser_body,node=new_body)]),
                ("unfilled_hole",[dict(op="replace",id=returned,node=dict(kind="hole",ty=result_type))]),
                ("acceptance_failed",[dict(op="replace",id=width,node=dict(kind="size",value=3)),dict(op="remove",id=raw)]),
            ]
            for code, edits in cases:
                with self.subTest(code=code):
                    reply, refused = call(self.binary,graph,"apply",dict(revision=1,verify=True,edits=edits))
                    self.assertTrue(reply["isError"],refused)
                    self.assertIn(code,{diagnostic["code"] for diagnostic in refused["diagnostics"]})
                    self.assertEqual(graph.read_bytes(),baseline)
