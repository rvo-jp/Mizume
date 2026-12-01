"""Exercise allocation identity, Git branch merge, and transactional refusals."""
import json
import os
from pathlib import Path
import shlex
from shutil import which
import subprocess
import tempfile
import unittest

from benchmarks.support import GraphEdits, call, regression_binary
from benchmarks.recovery.history_recovery_trials import git


class BranchMergeTests(unittest.TestCase):
    binary = regression_binary()

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name)
        self.graph = self.project / "solution.spg.json"
        graph = GraphEdits()
        self.value = graph.integer(3)
        self.model = graph.function("model", [], self.value)
        answer = self.stable = graph.function("stable", [], graph.integer(5))
        self.module = graph.node("module", name="api", functions=[self.model, answer], exports=[self.model, answer])
        self.requirement = graph.node("requirement", statement="Stable remains five", targets=[answer],
                                      retained=True, expected_result=5)
        graph.commit(self.binary, self.graph)
        self.cli("track-ids", self.graph)
        git(self.project, "init", "-b", "main", "--quiet")
        git(self.project, "config", "merge.mizume.driver", f"{shlex.quote(str(self.binary))} merge-driver %O %A %B %P")
        git(self.project, "config", "merge.mizume.recursive", "binary")
        (self.project / ".gitattributes").write_text("*.spg.json merge=mizume\n")
        git(self.project, "add", ".gitattributes")
        self.commit("base")
        git(self.project, "branch", "right")

    def cli(self, *args):
        out = subprocess.check_output([self.binary, *args], cwd=self.project, timeout=30)
        return json.loads(out)

    def state(self):
        return json.loads(self.graph.read_bytes())

    def apply(self, *edits):
        reply, body = call(self.binary, self.graph, "apply", dict(revision=self.state()["revision"], edits=edits))
        self.assertFalse(reply["isError"], body)
        return body

    def commit(self, message):
        git(self.project, "add", "--", self.graph.relative_to(self.project).as_posix())
        git(self.project, "commit", "--quiet", "-m", message)
        return git(self.project, "rev-parse", "HEAD").strip()

    def new_function(self, label, target, expected, retained=True):
        state = self.state()
        exports = state["nodes"][str(self.module)]
        e = GraphEdits(state["revision"], state["next_id"])
        result = e.node("call", function=target, args=[])
        wrapper = e.function(label, [], result)
        requirement = e.node("requirement", statement=label, targets=[wrapper],
                             retained=retained, expected_result=expected)
        self.apply(*e.requests[1:], dict(op="replace", id=self.module, node=dict(
            exports, functions=[*exports["functions"], wrapper], exports=[*exports["exports"], wrapper])))
        return wrapper, requirement

    def merge(self):
        return git(self.project, "merge", "--no-ff", "--no-edit", "right").decode()

    def test_c_argument_binding_report_uses_approved_ids_after_relocation(self):
        state = self.state()
        e = GraphEdits(state["revision"], state["next_id"])
        main_functions = [e.function(f"main_only_{number}", [], e.integer(number)) for number in range(5)]
        e.node("module", name="main_added", functions=main_functions, exports=main_functions)
        self.apply(*e.requests[1:])
        self.commit("Allocate independently on main")

        git(self.project, "checkout", "--quiet", "right")
        state = self.state()
        e = GraphEdits(state["revision"], state["next_id"])
        first, second = e.parameters(["first", "second"])
        chosen = e.function("ordered", [first, second], e.binary("subtract", e.read(first), e.read(second)))
        export = e.node("c_export", symbol="ordered", function=chosen, arity=2)
        e.node("module", name="right_added", functions=[chosen], exports=[chosen])
        self.apply(*e.requests[1:])
        approved = self.commit("Approve source argument order on right").decode()

        git(self.project, "checkout", "--quiet", "main")
        self.merge()
        args = dict(base_commit=approved, section="prior_c_abi")
        reply, before = call(self.binary, self.graph, "review", args)
        self.assertFalse(reply["isError"], before)
        self.assertFalse(before["items"])

        nodes = self.state()["nodes"]
        relocated, implementation = next((int(key), node) for key, node in nodes.items()
                                        if node.get("kind") == "function" and node.get("name") == "ordered")
        candidate_export = next(int(key) for key, node in nodes.items()
                                if node.get("kind") == "c_export" and node.get("symbol") == "ordered")
        new_first, new_second = implementation["params"]
        self.assertNotEqual(new_first, first)
        self.assertNotEqual(candidate_export, export)
        self.apply(dict(op="replace", id=relocated, node=dict(implementation, params=[new_second, new_first])))

        reply, review = call(self.binary, self.graph, "review", args)
        self.assertFalse(reply["isError"], review)
        change, = review["items"]
        self.assertEqual((change["base_id"], change["id"], change["current_id"]),
                         (export, candidate_export, candidate_export))
        self.assertEqual(change["changed_arguments"], 2)
        self.assertEqual(change["arguments"], [
            dict(argument=0, part="value", base_parameter=first, current_parameter=new_second),
            dict(argument=1, part="value", base_parameter=second, current_parameter=new_first),
        ])

    def scoped_forwarders(self):
        state = self.state()
        e = GraphEdits(state["revision"], state["next_id"])
        apis = []
        for label, default in (("primary", 3), ("secondary", 5)):
            argument, delta = e.parameters(("input", "delta"))
            replacement = e.function(f"new_{label}", [argument, delta],
                                     e.binary("add", e.read(argument), e.read(delta)))
            argument, = e.parameters(("input",))
            forwarded = e.node("call", function=replacement, args=[e.read(argument), e.integer(default)])
            legacy = e.function(f"old_{label}", [argument], forwarded)
            apis.append((legacy, replacement, default))
        public = [function for legacy, replacement, _ in apis for function in (legacy, replacement)]
        e.node("module", name="services", functions=public, exports=public)
        fallback_call = e.node("call", function=apis[0][0], args=[e.integer(7)])
        fallback = e.function("fallback", [], fallback_call)
        consumers = e.node("module", name="consumers", functions=[fallback], exports=[fallback])
        self.apply(*e.requests[1:])
        self.commit("Publish compatible old and new service entry points")
        git(self.project, "branch", "-f", "right", "main")
        return apis, consumers, fallback, fallback_call

    def restrict_uses(self, apis, consumers, fallback, approved=True):
        state = self.state()
        e = GraphEdits(state["revision"], state["next_id"])
        policies, scopes = [], []
        for index, (legacy, replacement, default) in enumerate(apis):
            if approved:
                policies.append(e.node("requirement", statement="Old service keeps its default",
                                       targets=[legacy], retained=True,
                                       delegation=dict(function=replacement, default=default)))
            exceptions = [fallback] if index == 0 else []
            scopes.append(e.node("requirement", statement="Use the new service from consumers",
                                 targets=[legacy], retained=True,
                                 forbid_calls=dict(modules=[consumers], except_callers=exceptions)))
        self.apply(*e.requests[1:])
        self.commit("Restrict new consumers while keeping the existing exception")
        return policies, scopes

    def add_stale_consumers(self, apis, consumers, start, count):
        state = self.state()
        e = GraphEdits(state["revision"], state["next_id"])
        callers = []
        for index in range(start, start + count):
            legacy, _, default = apis[index % len(apis)]
            argument = e.integer(index)
            site = e.node("call", function=legacy, args=[argument])
            function = e.function(f"consumer_{index}", [], site)
            e.node("requirement", statement="Preserve an independently developed consumer",
                   targets=[function], expected_result=index + default, retained=True)
            callers.append((function, site, argument))
        old = state["nodes"][str(consumers)]
        added = [function for function, _, _ in callers]
        self.apply(*e.requests[1:], dict(op="replace", id=consumers,
                                       node=dict(old, functions=[*old["functions"], *added],
                                                 exports=[*old["exports"], *added])))
        self.commit("Add new consumers using the old entry points")
        return callers

    def test_merge_replays_approved_migrations_for_all_stale_calls(self):
        apis, consumers, fallback, fallback_call = self.scoped_forwarders()
        policies, scopes = self.restrict_uses(apis, consumers, fallback)
        git(self.project, "checkout", "--quiet", "right")
        callers = self.add_stale_consumers(apis, consumers, 0, 19)
        before_merge = self.state()
        git(self.project, "checkout", "--quiet", "main")
        receipt, = (json.loads(line) for line in self.merge().splitlines() if line.startswith("{"))
        self.assertEqual(receipt["call_scope_replay"], dict(
            requirements=scopes, updated_calls=19, forwarding_requirements=policies))
        self.assertEqual(receipt["verified_requirements"], 20)
        merged = self.state()
        nodes = merged["nodes"]
        self.assertEqual(nodes[str(fallback_call)], before_merge["nodes"][str(fallback_call)])

        def origin_key(value):
            return value["transaction"], value["allocated_as"]

        by_origin = {origin_key(value): int(key) for key, value in merged["tracked_ids"]["origins"].items()}
        for index, (_, site, arg) in enumerate(callers):
            _, replacement, default = apis[index % len(apis)]
            call_origin = before_merge["tracked_ids"]["origins"][str(site)]
            arg_origin = before_merge["tracked_ids"]["origins"][str(arg)]
            repaired = nodes[str(by_origin[origin_key(call_origin)])]
            prior, new = repaired["args"]
            self.assertEqual((repaired["function"], prior), (replacement, by_origin[origin_key(arg_origin)]))
            self.assertEqual(nodes[str(new)], dict(kind="i32", value=default))

        git(self.project, "checkout", "--quiet", "right")
        self.add_stale_consumers(apis, consumers, 19, 1)
        git(self.project, "checkout", "--quiet", "main")
        receipt, = (json.loads(line) for line in self.merge().splitlines() if line.startswith("{"))
        self.assertEqual(receipt["call_scope_replay"], dict(
            requirements=[scopes[1]], updated_calls=1, forwarding_requirements=[policies[1]]))
        self.assertEqual(receipt["verified_requirements"], 21)

    def test_merge_refuses_a_stale_call_without_a_parent_forwarding_contract(self):
        apis, consumers, fallback, _ = self.scoped_forwarders()
        self.restrict_uses(apis, consumers, fallback, approved=False)
        saved = self.graph.read_bytes()
        git(self.project, "checkout", "--quiet", "right")
        self.add_stale_consumers(apis, consumers, 0, 1)
        legacy, replacement, default = apis[0]
        self.apply(dict(op="insert", node=dict(
            kind="requirement", statement="Old service keeps its default",
            targets=[legacy], retained=True, delegation=dict(function=replacement, default=default))))
        self.commit("Keep the old forwarding independently of the migration decision")
        git(self.project, "checkout", "--quiet", "main")
        with self.assertRaises(subprocess.CalledProcessError) as refused:
            self.merge()
        self.assertIn(b"no_equivalent_scope_repair", refused.exception.output)
        self.assertEqual(self.graph.read_bytes(), saved)

    def retain_product(self, save_example=True, postcondition=False):
        state = self.state()
        e = GraphEdits(state["revision"],state["next_id"])
        argument, = e.parameters(["input"])
        left,right = e.integer(0),e.integer(0)
        product = e.binary("multiply",e.read(argument),e.binary("multiply",left,right))
        function = e.function("scaled",[argument],product)
        module = e.node("module",name="scaling",functions=[function],exports=[function])
        if save_example:
            e.node("requirement",statement="Keep the neutral test input",targets=[function],
                   retained=True,inputs=[0],expected_result=0)
        if postcondition:
            ignored, value = e.parameters(("input","output"))
            check = e.binary("equal",e.read(value),e.integer(0))
            predicate = e.node("function",name="zero_result",params=[ignored,value],returns="bool",
                               body=e.node("block",statements=[]),result=check)
            e.node("module",name="spec",functions=[predicate],exports=[predicate])
        self.apply(*e.requests[1:])
        approved = self.commit("Approve a zero scaling factor").decode()
        rule = dict(kind="requirement",statement="Keep every scaled result",retained=True)
        if postcondition:
            rule.update(targets=[function],postcondition=dict(commit=approved,predicate=predicate))
        else:
            rule.update(targets=[module],preserve_result_from=approved)
        self.apply(dict(op="insert",node=rule))
        self.commit("Require the approved scale for every input")
        git(self.project,"branch","-f","right","main")
        return left,right,function

    def checked_scale(self, literal, value, receipt="verified_result_equivalence"):
        edit = dict(op="replace",id=literal,node=dict(kind="i32",value=value))
        reply,result = call(self.binary,self.graph,"apply",
                            dict(revision=self.state()["revision"],verify=True,edits=[edit]))
        self.assertFalse(reply["isError"],result)
        self.assertEqual(len(result[receipt]),1)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_merge_refuses_combined_regression_and_requires_the_project_path(self):
        parent = self.project/"project files"
        parent.mkdir()
        new_graph = parent/"approved project.spg.json"
        git(self.project,"mv",self.graph.name,new_graph.relative_to(self.project).as_posix())
        self.graph = new_graph
        self.commit("Move the snapshot to a nested project directory")
        left,right,function = self.retain_product()
        self.checked_scale(left,1)
        local = self.commit("Change the left factor while the right is zero")
        git(self.project,"checkout","--quiet","right")
        self.checked_scale(right,1)
        self.commit("Change the right factor while the left is zero")
        git(self.project,"checkout","--quiet","main")
        saved = self.graph.read_bytes()

        driver = f"{shlex.quote(str(self.binary))} merge-driver %O %A %B"
        git(self.project,"config","merge.mizume.driver",driver)
        with self.assertRaises(subprocess.CalledProcessError) as missing:
            self.merge()
        self.assertIn(b"merge_missing_project_path",missing.exception.output)
        self.assertEqual(self.graph.read_bytes(),saved)
        git(self.project,"merge","--abort")

        git(self.project,"config","merge.mizume.driver",driver+" %P")
        with self.assertRaises(subprocess.CalledProcessError) as refused:
            self.merge()
        [report] = [json.loads(line) for line in refused.exception.output.splitlines() if line.startswith(b"{")]
        [diagnostic] = report["diagnostics"]
        self.assertEqual(diagnostic["code"],"result_equivalence_failed")
        witness = diagnostic["result_equivalence"]
        self.assertEqual(witness["function"],function)
        self.assertEqual(witness["baseline_result"],0)
        self.assertEqual(witness["candidate_result"],witness["inputs"][0])
        self.assertNotEqual(witness["candidate_result"],0)
        self.assertEqual(self.graph.read_bytes(),saved)
        self.assertEqual(git(self.project,"rev-parse","HEAD").strip(),local)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_merge_keeps_independent_changes_and_checks_the_approved_scope(self):
        self.apply(dict(op="set_requirement_retained",id=self.requirement,retained=False),
                   dict(op="remove",id=self.requirement))
        left,_,_ = self.retain_product(save_example=False)
        self.checked_scale(left,1)
        self.commit("Approve the left factor")
        git(self.project,"checkout","--quiet","right")
        self.checked_scale(self.value,11)
        self.commit("Revise an independent function")
        git(self.project,"checkout","--quiet","main")
        output = self.merge()
        [receipt] = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        self.assertEqual(receipt["verified_result_equivalence"],1)
        self.assertEqual(receipt["verified_requirements"],0)
        self.assertEqual(self.state()["nodes"][str(left)]["value"],1)
        self.assertEqual(self.state()["nodes"][str(self.value)]["value"],11)

    @unittest.skipUnless(os.environ.get("MIZUME_Z3") or which("z3"),"requires Z3")
    def test_merge_rejects_a_violation_of_the_approved_postcondition(self):
        left,right,function = self.retain_product(postcondition=True)
        self.checked_scale(left,1,receipt="verified_postconditions")
        self.commit("Change the left factor while the right is zero")
        git(self.project,"checkout","--quiet","right")
        self.checked_scale(right,1,receipt="verified_postconditions")
        self.commit("Change the right factor while the left is zero")
        git(self.project,"checkout","--quiet","main")
        saved = self.graph.read_bytes()
        with self.assertRaises(subprocess.CalledProcessError) as refused:
            self.merge()
        [report] = [json.loads(line) for line in refused.exception.output.splitlines() if line.startswith(b"{")]
        [diagnostic] = report["diagnostics"]
        self.assertEqual(diagnostic["code"],"postcondition_failed")
        witness = diagnostic["postcondition"]
        self.assertEqual(witness["function"],function)
        self.assertEqual(witness["result"],witness["inputs"][0])
        self.assertNotEqual(witness["result"],0)
        self.assertEqual(self.graph.read_bytes(),saved)

    def test_merge_rejects_call_added_independently_of_its_scope_rule(self):
        rule = dict(kind="requirement",statement="Do not call the old model from this module",
                    targets=[self.model],forbid_calls=dict(modules=[self.module]),retained=True)
        self.apply(dict(op="insert",node=rule))
        self.commit("keep an independent API restriction")
        before = self.graph.read_bytes()
        git(self.project,"checkout","--quiet","right")
        self.new_function("continued_use",self.model,3)
        self.commit("add a caller in the other branch")
        git(self.project,"checkout","--quiet","main")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.merge()
        self.assertIn(b"forbidden_call",error.exception.output)
        self.assertEqual(self.graph.read_bytes(),before)

    def test_merging_renumbered_record_input_rebinds_its_type_and_fields(self):
        for index in range(2):
            self.new_function(f"left_{index}", self.model, 3)
        self.commit("add left functions")
        git(self.project, "checkout", "--quiet", "right")
        state = self.state()
        module = state["nodes"][str(self.module)]
        edits = GraphEdits(state["revision"], state["next_id"])
        field = edits.node("record_field", name="label", ty="i32")
        record = edits.node("record_type", name="Options", fields=[field])
        argument = edits.node("parameter", name="options", ty={"record":record})
        value = edits.node("record_get", value=edits.read(argument), field=field)
        public = edits.function("label", [argument], value)
        edits.node("requirement", statement="Keep the supplied label", targets=[public], retained=True,
                   inputs=[{"record":record,"fields":{str(field):17}}], expected_result=17)
        self.apply(*edits.requests[1:], dict(op="replace", id=self.module, node=dict(
            module, functions=[*module["functions"],public], exports=[*module["exports"],public])))
        self.commit("add a record argument and its retained input")
        git(self.project, "checkout", "--quiet", "main")
        output = self.merge()
        receipt, = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        self.assertEqual(receipt["verified_requirements"], 4)
        nodes = self.state()["nodes"]
        preserved, = [node for node in nodes.values() if node.get("statement") == "Keep the supplied label"]
        migrated_record = preserved["inputs"][0]["record"]
        self.assertNotEqual(migrated_record, record)
        migrated_field, = nodes[str(migrated_record)]["fields"]
        self.assertNotEqual(migrated_field, field)
        self.assertEqual(preserved["inputs"][0]["fields"], {str(migrated_field):17})

    def shared_obsolete(self, retained=False):
        function, requirement = self.new_function("obsolete",self.model,3,retained=retained)
        self.commit("define obsolete helper")
        git(self.project,"branch","-f","right","main")
        return function,requirement

    def retire(self, function, requirement, release=False):
        nodes = self.state()["nodes"]
        scope = nodes[str(self.module)]
        wrapper = nodes[str(function)]
        edits = []
        if release:
            edits.append(dict(op="set_requirement_retained",id=requirement,retained=False))
        new_scope = dict(scope,functions=[id for id in scope["functions"] if id!=function],
                         exports=[id for id in scope["exports"] if id!=function])
        edits.append(dict(op="replace",id=self.module,node=new_scope))
        edits.extend(dict(op="remove",id=id) for id in (function,wrapper["body"],wrapper["result"],requirement))
        self.apply(*edits)
        self.commit("retire obsolete helper")

    def test_removal_combines_with_independent_addition_to_the_same_module(self):
        obsolete, old_case = self.shared_obsolete()
        added,_ = self.new_function("new_api",self.model,3)
        self.commit("add a separate function")
        git(self.project,"checkout","--quiet","right")
        self.retire(obsolete,old_case)
        git(self.project,"checkout","--quiet","main")
        output = self.merge()
        receipt, = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        self.assertEqual(receipt["removed_nodes"],4)
        self.assertEqual(receipt["verified_requirements"],2)
        state = self.state()
        self.assertNotIn(str(obsolete),state["nodes"])
        self.assertNotIn(str(old_case),state["tracked_ids"]["origins"])
        self.assertIn(added,state["nodes"][str(self.module)]["exports"])

    def test_does_not_delete_a_target_of_an_incoming_call(self):
        obsolete, old_case = self.shared_obsolete()
        self.retire(obsolete,old_case)
        before = self.graph.read_bytes()
        git(self.project,"checkout","--quiet","right")
        self.new_function("new_consumer",obsolete,3)
        self.commit("use the existing helper")
        git(self.project,"checkout","--quiet","main")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.merge()
        self.assertIn(b"merge_removed_reference",error.exception.output)
        self.assertEqual(self.graph.read_bytes(),before)

    def test_removal_conflicts_with_a_branch_editing_the_implementation(self):
        obsolete, old_case = self.shared_obsolete()
        before = self.state()
        self.retire(obsolete,old_case)
        saved = self.graph.read_bytes()
        git(self.project,"checkout","--quiet","right")
        result = before["nodes"][str(obsolete)]["result"]
        self.apply(dict(op="replace",id=result,node=dict(kind="call",function=self.stable,args=[])),
                   dict(op="replace",id=old_case,node=dict(before["nodes"][str(old_case)],expected_result=5)))
        self.commit("change the existing helper")
        git(self.project,"checkout","--quiet","main")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.merge()
        self.assertIn(b"merge_delete_conflict",error.exception.output)
        self.assertEqual(self.graph.read_bytes(),saved)

    def test_does_not_automatically_merge_retirement_of_a_retained_requirement(self):
        obsolete, old_case = self.shared_obsolete(retained=True)
        self.new_function("unrelated",self.model,3)
        self.commit("unrelated addition")
        saved = self.graph.read_bytes()
        git(self.project,"checkout","--quiet","right")
        self.retire(obsolete,old_case,release=True)
        git(self.project,"checkout","--quiet","main")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.merge()
        self.assertIn(b"merge_retained_requirement",error.exception.output)
        self.assertEqual(self.graph.read_bytes(),saved)

    def test_renumbered_policy_continues_to_govern_the_added_public_function(self):
        for i in range(3):
            self.new_function(f"left_{i}",self.model,3)
        self.commit("Add independent public functions")
        git(self.project,"checkout","--quiet","right")
        state = self.state()
        module = state["nodes"][str(self.module)]
        e = GraphEdits(state["revision"],state["next_id"])
        seed = e.node("parameter",name="seed",ty="i32")
        a,b = e.integer(0),e.integer(0)
        formula = e.binary("multiply",a,e.binary("add",e.read(seed),b))
        original = e.function("right_compatible",[seed],formula)
        e.node("requirement",statement="At seed zero this result stays zero",retained=True,
               targets=[original],inputs=[0],expected_result=0)
        statement = "Preserve the old result when choosing between otherwise acceptable repairs"
        initial_policy = e.node("requirement",statement=statement,retained=True,preserve_reference=True,
                                targets=[original])
        self.apply(*e.requests[1:],dict(op="replace",id=self.module,node=dict(
            module,functions=[*module["functions"],original],exports=[*module["exports"],original])))
        self.commit("Add a public function with its compatibility policy")
        git(self.project,"checkout","--quiet","main")
        self.merge()
        state = self.state()["nodes"]
        (function,node), = [(int(id),node) for id,node in state.items() if node.get("name")=="right_compatible"]
        (policy,requirement), = [(int(id),node) for id,node in state.items() if node.get("preserve_reference")]
        self.assertNotEqual(function,original)
        self.assertNotEqual(policy,initial_policy)
        self.assertEqual(requirement["targets"],[function])
        product = state[str(node["result"])]
        summed = state[str(product["right"])]
        left,right = product["left"],summed["right"]
        self.apply(*(dict(op="replace",id=id,node=dict(kind="i32",value=1)) for id in (left,right)))
        self.commit("Introduce a reportable failure after the merge")
        reply, receipt = call(self.binary,self.graph,"recover",{})
        self.assertFalse(reply["isError"],receipt)
        self.assertEqual(receipt["reference_policies"],[policy])
        self.assertEqual(receipt["snapshot_repair"]["node"],left)
        retained = self.state()["nodes"][str(receipt["snapshot_repair"]["retained_example"])]
        self.assertEqual(retained["targets"],[function])
        self.assertEqual(retained["statement"],statement)

    def test_duplicate_recovery_authorities_prevent_automatic_branch_merge(self):
        policy = dict(kind="requirement",retained=True,preserve_reference=True,targets=[self.stable])
        self.apply(dict(op="insert",node=dict(policy,statement="Preserve the old contract here")))
        self.commit("Retain a compatibility policy")
        before = self.graph.read_bytes()
        git(self.project,"checkout","--quiet","right")
        self.apply(dict(op="insert",node=dict(policy,statement="Keep the observed results across releases")))
        self.commit("Retain an independently allocated policy for the same function")
        git(self.project,"checkout","--quiet","main")
        with self.assertRaises(subprocess.CalledProcessError) as error:
            self.merge()
        self.assertIn(b"duplicate_reference_policy",error.exception.output)
        self.assertEqual(self.graph.read_bytes(),before)

    def test_two_merges_follow_prior_incoming_id_after_renumbering(self):
        before = self.graph.read_bytes()
        self.assertEqual(self.cli("track-ids", self.graph), {"revision":2})
        self.assertEqual(self.graph.read_bytes(), before)
        retained = self.state()["nodes"][str(self.requirement)]
        _, left = self.new_function("left", self.model, 3)
        self.commit("left wrapper")
        git(self.project, "checkout", "--quiet", "right")
        original_right, right = self.new_function("right", self.model, 3)
        self.assertEqual(left, right)
        origin = self.state()["tracked_ids"]["origins"][str(original_right)]
        right_head = self.commit("right wrapper")
        git(self.project, "checkout", "--quiet", "main")
        self.merge()
        self.assertEqual(git(self.project, "rev-parse", "HEAD^2").strip(), right_head)
        integrated = self.state()
        matching, = [int(id) for id, key in integrated["tracked_ids"]["origins"].items() if key == origin]
        self.assertNotEqual(matching, original_right)
        self.assertEqual(integrated["nodes"][str(matching)]["name"], "right")
        self.assertEqual(integrated["nodes"][str(self.requirement)], retained)
        copied = self.project / "other.spg.json"
        copied.write_bytes(git(self.project, "show", f"right:{self.graph.name}"))
        reply, diagnostic = call(self.binary, self.graph, "apply", dict(
            revision=integrated["revision"], edits=[dict(op="repair_from_snapshot", reference=copied.name)]))
        self.assertTrue(reply["isError"])
        self.assertEqual(diagnostic["diagnostics"][0]["code"], "invalid_repair_reference")

        git(self.project, "checkout", "--quiet", "right")
        self.new_function("right_again", original_right, 3)
        later = self.commit("reuse previously published wrapper")
        git(self.project, "checkout", "--quiet", "main")
        self.merge()
        self.assertEqual(git(self.project, "rev-parse", "HEAD^2").strip(), later)
        current = self.state()
        node, = [n for n in current["nodes"].values() if n.get("name") == "right_again"]
        self.assertEqual(current["nodes"][str(node["result"])]["function"], matching)
        self.assertEqual(current["tracked_ids"]["origins"][str(matching)], origin)
        reply, result = call(self.binary, self.graph, "verify", {})
        self.assertFalse(reply["isError"])
        self.assertEqual(len(result["function_checks"]), 4)
        self.assertTrue(all(case["passed"] for case in result["function_checks"]))

    def test_native_cross_branch_regression_preserves_local_snapshot(self):
        self.apply(dict(op="replace", id=self.value, node=dict(kind="i32", value=7)))
        old = self.graph.read_bytes()
        local = self.commit("change model")
        git(self.project, "checkout", "--quiet", "right")
        self.new_function("consumer", self.model, 3)
        right = self.commit("retain published consumer")
        for ref in ("main", "right"):
            git(self.project, "checkout", "--quiet", ref)
            reply, result = call(self.binary, self.graph, "verify", {})
            self.assertFalse(reply["isError"])
            self.assertTrue(all(case["passed"] for case in result["function_checks"]))
        git(self.project, "checkout", "--quiet", "main")
        with self.assertRaises(subprocess.CalledProcessError) as returned:
            self.merge()
        self.assertIn(b"function_example_failed", returned.exception.output)
        self.assertEqual(self.graph.read_bytes(), old)
        self.assertEqual(git(self.project, "rev-parse", "HEAD").strip(), local)
        self.assertEqual(git(self.project, "rev-parse", "MERGE_HEAD").strip(), right)
        self.assertTrue(git(self.project, "ls-files", "--unmerged", self.graph.name))
        git(self.project, "merge", "--abort")

    def test_review_links_moved_native_examples_to_their_incoming_commit(self):
        local, local_case = self.new_function("local", self.model, 3)
        self.commit("Add local API")
        git(self.project, "checkout", "--quiet", "right")
        original, original_case = self.new_function("remote", self.model, 3)
        right_head = self.commit("Add remote API").decode()
        self.assertEqual((local, local_case), (original, original_case))
        git(self.project, "checkout", "--quiet", "main")

        def review(section, **options):
            reply, report = call(self.binary, self.graph, "review", dict(
                base_commit=right_head, section=section, **options))
            self.assertFalse(reply["isError"], report)
            return report

        divergent = review("prior_examples", compare_baseline=True)
        removed, = divergent["items"]
        self.assertEqual(removed["base_id"], original_case)
        self.assertNotEqual(removed["id"], local_case)
        self.assertEqual(removed["status"], "not_run")
        self.assertEqual(removed["baseline"]["observation"]["function"], original)
        self.assertEqual(removed["comparison"], "candidate_unchecked")
        self.assertEqual(divergent["changes"], dict(added=4, removed=4, updated=1, entry_changed=False))
        reply, incompatible = call(self.binary,self.graph,"review",dict(
            base_commit=right_head,section="equivalence",target=local))
        self.assertTrue(reply["isError"],incompatible)
        self.assertEqual(incompatible["diagnostics"][0]["code"],"invalid_equivalence_target")

        self.merge()
        unchanged = review("requirement_changes")
        self.assertEqual(unchanged["relocated_nodes"], 4)
        self.assertEqual(unchanged["items"], [{"id": local_case, "change": "added", "after": {
            "native_example": True, "retained": True,
        }}])
        self.retire(local, local_case, release=True)
        unchanged = review("requirement_changes")
        self.assertEqual(unchanged["relocated_nodes"], 4)
        self.assertEqual(unchanged["changes"], dict(added=0, removed=0, updated=0, entry_changed=False))
        self.assertEqual(unchanged["items"], [])

        nodes = self.state()["nodes"]
        (current, wrapper), = [(int(id), node) for id, node in nodes.items() if node.get("name") == "remote"]
        (current_case, case), = [(int(id), node) for id, node in nodes.items()
                                 if node.get("kind") == "requirement" and node["targets"] == [current]]
        self.apply(dict(op="replace", id=wrapper["result"], node=dict(kind="call", function=self.stable, args=[])),
                   dict(op="set_requirement_retained", id=current_case, retained=False),
                   dict(op="replace", id=current_case, node=dict(case, expected_result=5)))
        changed, = review("requirement_changes")["items"]
        self.assertEqual((changed["id"], changed["base_id"]), (current_case, original_case))
        self.assertEqual(changed["changed_fields"], ["expected_result"])
        paired, = review("prior_examples", compare_baseline=True)["items"]
        self.assertEqual((paired["id"], paired["base_id"]), (current_case, original_case))
        self.assertEqual(paired["comparison"], "regression")
        self.assertEqual(paired["observation"]["function"], current)
        self.assertEqual(paired["baseline"]["observation"]["function"], original)
        self.assertEqual((paired["baseline"]["observation"]["actual"], paired["observation"]["actual"]), (3, 5))
        proof = review("equivalence",target=current)
        self.assertEqual((proof["base_target"],proof["target"]),(original,current))
        if proof["equivalence"]["status"] != "inconclusive":
            self.assertEqual(proof["equivalence"],dict(status="different",inputs=[],baseline_result=3,candidate_result=5))

    def test_moved_record_types_keep_their_references_in_functions_and_values(self):
        self.new_function("local", self.model, 3)
        self.commit("allocate on the local branch")
        git(self.project, "checkout", "--quiet", "right")
        state = self.state()
        module = state["nodes"][str(self.module)]
        e = GraphEdits(state["revision"], state["next_id"])
        field = e.node("record_field", name="reason", ty="i32")
        record = e.node("record_type", name="Details", fields=[field])
        ty = {"record":record}
        value = e.node("record_value", record=record, fields=[{"field":field,"value":e.integer(5)}])
        make = e.node("function", name="details", params=[], returns=ty, result=value,
                      body=e.node("block", statements=[]))
        param = e.node("parameter", name="report", ty=ty)
        project = e.function("status", [param], e.node("record_get", value=e.read(param), field=field))
        facade = e.function("legacy", [], e.node("call",function=project,
                            args=[e.node("call",function=make,args=[])]))
        e.node("requirement", statement="Preserve the legacy status", targets=[facade], expected_result=5, retained=True)
        e.node("requirement", statement="Preserve the reason code", targets=[make],
               expected_result={"record":record,"fields":{str(field):5}}, retained=True)
        self.apply(*e.requests[1:], dict(op="replace", id=self.module, node=dict(module,
            functions=[*module["functions"], make, project, facade], exports=[*module["exports"], make, facade])))
        right_head = self.commit("add a record and a scalar facade").decode()
        git(self.project, "checkout", "--quiet", "main")
        self.merge()
        nodes = self.state()["nodes"]
        (moved, declaration), = [(int(id), node) for id, node in nodes.items() if node.get("name") == "Details"]
        self.assertNotEqual(moved, record)
        self.assertNotEqual(declaration["fields"], [field])
        (detail_id,detail), = [(int(id),node) for id,node in nodes.items() if node.get("name") == "details"]
        self.assertEqual(detail["returns"], {"record":moved})
        self.assertEqual(nodes[str(detail["result"])]["fields"][0]["field"], declaration["fields"][0])
        expected, = [node["expected_result"] for node in nodes.values()
                     if node.get("statement") == "Preserve the reason code"]
        self.assertEqual(expected, {"record":moved,"fields":{str(declaration["fields"][0]):5}})
        reply, review = call(self.binary, self.graph, "review", {"base_commit":right_head,"section":"requirement_changes"})
        self.assertFalse(reply["isError"], review)
        added, = review["items"]
        self.assertEqual(added["change"], "added")
        if os.environ.get("MIZUME_Z3") or which("z3"):
            args = dict(base_commit=right_head,section="equivalence",target=detail_id)
            reply, proof = call(self.binary,self.graph,"review",args)
            self.assertFalse(reply["isError"],proof)
            self.assertEqual((proof["base_target"],proof["target"]),(make,detail_id))
            self.assertEqual(proof["equivalence"],dict(status="equivalent"))
            (field_value,) = nodes[str(detail["result"])]["fields"]
            self.apply(dict(op="replace",id=field_value["value"],node=dict(kind="i32",value=7)))
            reply, proof = call(self.binary,self.graph,"review",args)
            self.assertFalse(reply["isError"],proof)
            witness = proof["equivalence"]
            self.assertEqual(witness["status"],"different")
            self.assertEqual(witness["baseline_result"],expected)
            self.assertEqual(witness["candidate_result"],{"record":moved,"fields":{str(declaration["fields"][0]):7}})

    def test_parameter_scoped_file_requirement_uses_the_remapped_argument(self):
        self.new_function("local", self.model, 3)
        self.commit("local function and example")
        git(self.project, "checkout", "--quiet", "right")
        state = self.state()
        api = state["nodes"][str(self.module)]
        e = GraphEdits(state["revision"], state["next_id"])
        destination = e.node("parameter", name="destination", ty="path")
        data = e.node("byte_buffer", name="bytes")
        save = e.node("save_bytes", buffer=data, path=e.read(destination))
        wrapper = e.node("function", name="write", params=[destination], returns="i32",
                         body=e.node("block", statements=[data,save]), result=e.integer(0))
        original_policy = e.node("requirement", statement="Preserve the selected role", targets=[wrapper], retained=True,
                                 allowed_file_effects=[dict(effect="write",parameter=destination)])
        self.apply(*e.requests[1:], dict(op="replace", id=self.module,
                                        node=dict(api, functions=[*api["functions"],wrapper])))
        historical = self.commit("add a parameter-scoped contract").decode()
        git(self.project, "checkout", "--quiet", "main")
        self.merge()
        nodes = self.state()["nodes"]
        (current_policy, policy), = [(int(id), n) for id, n in nodes.items()
                                     if n.get("statement") == "Preserve the selected role"]
        function = nodes[str(policy["targets"][0])]
        param, = function["params"]
        self.assertNotEqual(param,destination)
        self.assertEqual(policy["allowed_file_effects"],[dict(effect="write",parameter=param)])
        self.apply(dict(op="set_requirement_retained", id=current_policy, retained=False),
                   dict(op="remove", id=current_policy))
        reply, review = call(self.binary, self.graph, "review", dict(base_commit=historical, section="prior_rules"))
        self.assertFalse(reply["isError"], review)
        self.assertEqual(review["items"], [{"id": original_policy, "status": "passed"}])

    def test_direct_driver_refuses_unrelated_lineage_and_detects_conflicting_node(self):
        base = self.project / "base"
        base.write_bytes(self.graph.read_bytes())
        self.apply(dict(op="replace", id=self.value, node=dict(kind="i32", value=7)))
        before = self.graph.read_bytes()
        right = self.project / "right"
        remote = json.loads(base.read_bytes())
        remote["revision"] += 1
        remote["nodes"][str(self.value)]["value"] = 8
        right.write_text(json.dumps(remote))
        for replace_lineage, expected in ((False,"branch_merge_conflict"), (True,"incompatible_merge_lineage")):
            with self.subTest(replace_lineage=replace_lineage):
                if replace_lineage:
                    remote["tracked_ids"]["lineage"] = "A" * 22
                    right.write_text(json.dumps(remote))
                with self.assertRaises(subprocess.CalledProcessError) as returned:
                    self.cli("merge-driver", base, self.graph, right)
                self.assertEqual(json.loads(returned.exception.output)["diagnostics"][0]["code"], expected)
                self.assertEqual(self.graph.read_bytes(), before)

    def test_load_rejects_missing_or_duplicate_allocation_identities(self):
        self.new_function("wrapper", self.model, 3)
        before = self.state()
        damaged = self.project / "damaged.spg.json"
        for invalid in ("missing", "duplicate"):
            with self.subTest(invalid=invalid):
                state = json.loads(json.dumps(before))
                origins = state["tracked_ids"]["origins"]
                first, second, *_ = origins
                if invalid == "missing":
                    del origins[first]
                else:
                    origins[second] = origins[first]
                damaged.write_text(json.dumps(state))
                with self.assertRaises(subprocess.CalledProcessError) as returned:
                    self.cli("track-ids", damaged)
                self.assertEqual(json.loads(returned.exception.output)["diagnostics"][0]["code"], "load_failed")
