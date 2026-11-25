"""Exercise constrained call construction, ambiguity and unobserved candidates."""
import json
from pathlib import Path
import tempfile
import unittest

from api_migration import GraphEdits, ROOT
from literal_repair_replay import call


class CallSynthesisTests(unittest.TestCase):
    binary = ROOT / "target/release/coctra"

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.graph = Path(directory.name)/"application.spg.json"
        self.edits = GraphEdits()

    def prepare(self, candidate="negative", cases=(0,), retained=True):
        e = self.edits
        x, = e.parameters(("x",))
        identity = e.function("identity", [x], e.read(x))
        y, = e.parameters(("x",))
        if candidate == "loop":
            loop = e.node("while", condition=e.node("bool",value=True), body=e.node("block",statements=[]))
            second = e.node("function", name="wait_forever", params=[y], returns="i32",
                            body=e.node("block",statements=[loop]), result=e.read(y))
        else:
            second = e.function("negate", [y], e.binary("subtract",e.integer(0),e.read(y)))
        unsupported, = e.parameters(("x",))
        incomplete = e.function("unfinished", [unsupported], e.node("hole",ty="i32"))
        library = e.node("module",name="math",functions=[identity,second,incomplete],
                         exports=[identity,second,incomplete])
        arg, = e.parameters(("x",))
        hole = e.node("hole",ty="i32")
        target = e.function("published", [arg], hole)
        e.node("module",name="client",functions=[target],exports=[target])
        examples = [e.node("requirement", statement="Check the published entry", targets=[target],
                           retained=retained, inputs=[input_], expected_result=input_)
                    for input_ in cases]
        first_observation = e.node("requirement",statement="Identity at 17",targets=[identity],
                                   inputs=[17],expected_result=17)
        if candidate!="loop":
            e.node("requirement",statement="Negate at 17",targets=[second],
                   inputs=[17],expected_result=-17)
        e.commit(self.binary,self.graph)
        return target,library,identity,second,hole,examples,first_observation,arg

    def apply(self, revision, *edits):
        return call(self.binary,self.graph,"apply",dict(revision=revision,edits=edits))

    def test_uses_a_saved_disagreement_to_finish_after_one_answer(self):
        target,library,identity,negative,hole,initial,from_example,param = self.prepare()
        solve = dict(op="complete_call",function=target,library=library)
        before = self.graph.read_bytes()
        reply,result = self.apply(1,solve)
        self.assertTrue(reply["isError"],result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"ambiguous_synthesis")
        self.assertEqual(diagnostic["call_synthesis"],{
            "candidate_count":2,"passing":[identity,negative],"inconclusive":[],
            "separating_example":{
                "from_requirement":from_example,"input_count":1,
                "returns":[dict(function=identity,actual=17),dict(function=negative,actual=-17)],
            },
        })
        self.assertEqual(self.graph.read_bytes(),before)
        reply,added = self.apply(1,dict(op="derive_example",from_requirement=from_example,
                                      function=target,statement="Use negative polarity",inputs=[dict(from_input=0)],
                                      expected_result=-17,retained=True))
        self.assertFalse(reply["isError"],added)
        reply,finished = self.apply(2,solve)
        self.assertFalse(reply["isError"],finished)
        self.assertEqual(finished["completed_call"],dict(function=target,hole=hole,callee=negative,native_trials=2))
        self.assertTrue(set(initial).issubset(finished["verified_requirements"]))
        self.assertIn(added["inserted"][0]["id"],finished["verified_requirements"])
        state = json.loads(self.graph.read_bytes())["nodes"]
        expression = state[str(hole)]
        self.assertEqual(expression["function"],negative)
        operand, = expression["args"]
        self.assertEqual(state[str(operand)],dict(kind="read",binding=param))

    def test_refuses_to_choose_when_a_candidate_does_not_return(self):
        target,library,identity,waiting,*_ = self.prepare(candidate="loop",cases=(0,1,2))
        before = self.graph.read_bytes()
        reply,result = self.apply(1,dict(op="complete_call",function=target,library=library))
        self.assertTrue(reply["isError"],result)
        diagnostic, = result["diagnostics"]
        self.assertEqual(diagnostic["code"],"synthesis_inconclusive")
        self.assertEqual(diagnostic["call_synthesis"]["inconclusive"],[waiting])
        self.assertEqual(diagnostic["call_synthesis"]["passing"],[identity])
        self.assertEqual(self.graph.read_bytes(),before)

    def test_requires_retained_direct_examples(self):
        target,library,*_ = self.prepare(retained=False)
        before = self.graph.read_bytes()
        reply,result = self.apply(1,dict(op="complete_call",function=target,library=library))
        self.assertTrue(reply["isError"],result)
        self.assertEqual(result["diagnostics"][0]["code"],"missing_synthesis_examples")
        self.assertEqual(self.graph.read_bytes(),before)
