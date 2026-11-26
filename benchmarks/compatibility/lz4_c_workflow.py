"""Carry a saved LZ4 prefix contract into an additional C ABI entry point."""
import argparse
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from time import monotonic
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.compatibility.lz4_partial_contract import GUARD, encode, plaintexts
from benchmarks.native.native_example_batch_trials import semantic_snapshot
from benchmarks.provenance.simdutf_observations import run
from benchmarks.review.review_calibration import graph_query


PREFIX = 64
SIZES = (16, 32, PREFIX, 128)
PLANNED_LENGTH = 48
HOST = "host_decode_prefix"
API = "decode_prefix"
FIXED = "decode_head"
SIGNATURE = dict(params=["const_bytes", "i32", "mutable_bytes"], returns="i32")
DIRECT_SIGNATURE = dict(params=["const_char_bytes", "i32", "mutable_char_bytes"], returns="i32")

ADAPTER = r'''
#include <limits.h>
#include "lz4.h"
#if LZ4_VERSION_NUMBER != 11000
#error "Expected LZ4 1.10.0 headers"
#endif

int32_t host_decode_prefix(const void *source, size_t bytes, int32_t requested,
                           void *output, size_t capacity) {
    if (bytes > INT_MAX || capacity > INT_MAX || requested < 0 || (size_t)requested > capacity)
        return -1;
    if (requested == 0) return 0;
    return LZ4_decompress_safe_partial(source, output, (int)bytes, requested, (int)capacity);
}
'''

CPP = r'''
#include "host.h"
extern "C" int32_t decode_prefix(const void *data, size_t bytes, int32_t requested,
                                 void *output, size_t capacity) {
    return host_decode_prefix(data, bytes, requested, output, capacity);
}
extern "C" int32_t decode_head(const void *data, size_t bytes, void *output, size_t capacity) {
    return decode_prefix(data, bytes, FIXED_BYTES, output, capacity);
}
'''

RUST = r'''
use std::ffi::c_void;
unsafe extern "C" {
    fn host_decode_prefix(data: *const c_void, bytes: usize, requested: i32,
                          output: *mut c_void, capacity: usize) -> i32;
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn decode_prefix(data: *const c_void, bytes: usize, requested: i32,
                                       output: *mut c_void, capacity: usize) -> i32 {
    unsafe { host_decode_prefix(data, bytes, requested, output, capacity) }
}
#[unsafe(no_mangle)]
pub unsafe extern "C" fn decode_head(data: *const c_void, bytes: usize,
                                     output: *mut c_void, capacity: usize) -> i32 {
    unsafe { decode_prefix(data, bytes, FIXED_BYTES, output, capacity) }
}
'''


def inputs(library_path):
    api = ctypes.CDLL(str(library_path))
    api.LZ4_versionNumber.argtypes = ()
    api.LZ4_versionNumber.restype = ctypes.c_int
    if api.LZ4_versionNumber() != 11000:
        raise ValueError("the recorded workload requires LZ4 1.10.0")
    api.LZ4_compressBound.argtypes = (ctypes.c_int,)
    api.LZ4_compressBound.restype = ctypes.c_int
    api.LZ4_compress_default.argtypes = (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    api.LZ4_compress_default.restype = ctypes.c_int
    return [(encode(api, data), data) for _, data in plaintexts() if len(data) >= max(SIZES)]


def observe(path, blocks, fixed, lengths=SIZES, fixed_length=PREFIX):
    library = ctypes.CDLL(str(path))
    raw = [ctypes.c_void_p, ctypes.c_size_t]
    prefix = getattr(library, API)
    prefix.argtypes = (*raw, ctypes.c_int32, *raw)
    prefix.restype = ctypes.c_int32
    if fixed:
        head = getattr(library, FIXED)
        head.argtypes = (*raw, *raw)
        head.restype = ctypes.c_int32
    checks = {API: [], FIXED: []}
    for compressed, plaintext in blocks:
        for requested in lengths:
            for name in (API, FIXED) if fixed and requested == fixed_length else (API,):
                guard = len(GUARD)
                output = ctypes.create_string_buffer(GUARD + b"\0" * requested + GUARD)
                start = [compressed, len(compressed)]
                end = [ctypes.byref(output, guard), requested]
                written = prefix(*start, requested, *end) if name == API else head(*start, *end)
                actual = output.raw[:guard + requested + guard]
                if actual[:guard] != GUARD or actual[-guard:] != GUARD:
                    raise ValueError("a consumer's surrounding capacity was changed")
                checks[name].append(written == requested and actual[guard:-guard] == plaintext[:requested])
    return {name: {"passed": sum(values), "failed": len(values) - sum(values)}
            for name, values in checks.items() if values}


def direct_decoder(edits, binding, params):
    data, requested, out = params

    def length(parameter):
        return edits.node("view_len",view=edits.read(parameter))

    def too_wide(parameter):
        return edits.binary("size_less_than",edits.node("size",value=2**31-1),length(parameter))

    width_check = edits.binary("or",too_wide(data),too_wide(out))
    capacity = edits.node("size_low_i32",value=length(out))
    invalid_size = edits.binary("or",edits.binary("less_than",edits.read(requested),edits.integer(0)),
                               edits.binary("less_than",capacity,edits.read(requested)))
    invalid = edits.binary("or",width_check,invalid_size)
    result = edits.node("let",name="result",ty="i32",value=edits.integer(-1))
    call_lz4 = edits.node("unsafe_c_call", **{"import":binding,"args":[edits.read(param) for param in params]})
    empty = edits.node("set",binding=result,value=edits.integer(0))
    decode = edits.node("set",binding=result,value=call_lz4)
    valid = edits.node("if",condition=edits.binary("equal",edits.read(requested),edits.integer(0)),
                       then_block=edits.node("block",statements=[empty]),else_block=edits.node("block",statements=[decode]))
    choose = edits.node("if",condition=invalid,then_block=edits.node("block",statements=[]),
                        else_block=edits.node("block",statements=[valid]))
    return edits.node("function",name=API,params=params,returns="i32",result=edits.read(result),
                      body=edits.node("block",statements=[result,choose]))


def prepare_graph(binary, project, blocks, direct=False, from_header=False):
    e = GraphEdits()
    imported = dict(kind="c_import", symbol=HOST, signature=SIGNATURE)
    if direct:
        imported = dict(kind="c_import",symbol="LZ4_decompress_safe_partial",signature=DIRECT_SIGNATURE,
                        layout={"on_overflow":-1,"arguments":[
                            {"part":"address","parameter":0},
                            {"part":"address","parameter":2},
                            {"part":"length","parameter":0,"encoding":"i32"},
                            {"part":"value","parameter":1},
                            {"part":"length","parameter":2,"encoding":"i32"},
                        ]})
    binding = e.node(**imported)
    binding_sizes = None
    if from_header:
        manual = e.requests[-1]
        prepared = dict(op="import_c_header",header="upstream.h",imports=[{
            "symbol":imported["symbol"],"on_overflow":-1,"arguments":[
                {"kind":"bytes","address":0,"length":2},
                {"kind":"value","parameter":3},
                {"kind":"bytes","address":1,"length":4},
            ],
        }])
        e.requests[-1] = prepared
        binding_sizes = {name:len(json.dumps(edit,separators=(",",":")).encode())
                         for name,edit in (("manual",manual),("from_header",prepared))}
    params = [e.node("parameter", name=name, ty=ty) for name,ty in
              (("input", "byte_view"), ("requested", "i32"), ("output", "byte_output"))]
    if direct:
        target = direct_decoder(e,binding,params)
    else:
        target = e.function(API, params, e.node("unsafe_c_call", **{"import":binding,"args":[e.read(p) for p in params]}))
    e.node("module", name="api", functions=[target], exports=[target])
    boundary = e.node("c_export", symbol=API, function=target, signature=SIGNATURE)
    for number, (compressed, plaintext) in enumerate(blocks, 1):
        for requested in SIZES:
            e.node("requirement", statement=f"Block {number} prefix of {requested} bytes", targets=[boundary], retained=True,
                   inputs=[list(compressed), requested, {"output":{"initial":[0] * requested,
                                                    "expected":list(plaintext[:requested])}}], expected_result=requested)
    graph = project / "codec.spg.json"
    e.commit(binary, graph)
    if from_header and json.loads(graph.read_bytes())["nodes"][str(binding)] != imported:
        raise ValueError("Clang-derived layout must match the direct declaration")
    graph_query(binary, graph, "build", dict(artifact="c_import_header", output="lz4-import.h" if direct else "host.h"))
    return graph, imported, binding, binding_sizes


def planned_examples(blocks):
    compressed, plaintext = blocks[0]
    return {
        name: {"export": API, "source": list(compressed), "length": length,
               "prefix": list(plaintext[:length])}
        for name, length in (("approved", PLANNED_LENGTH), ("weakened", PREFIX // 2))
    }


def graph_example(fixture, boundary):
    length = fixture["length"]
    return dict(kind="requirement", statement="Verify the approved prefix case", targets=[boundary],
                inputs=[fixture["source"], length, {"output":{"initial":[0] * length,
                                                               "expected":fixture["prefix"]}}],
                expected_result=length, retained=True)


def plan_decision(accepted, stage, approved_behavior, approved_condition):
    return dict(accepted=accepted, stage=stage, approved_behavior=approved_behavior,
                approved_condition=approved_condition)


def check_planned_release(binary, project, graph, old_release, boundary, blocks):
    fixtures = planned_examples(blocks)
    original = json.loads(graph.read_bytes())
    proposal = GraphEdits(original["revision"], original["next_id"])
    case = proposal.node(**graph_example(fixtures["approved"], boundary))
    proposal.commit(binary, graph)
    git(project, "add", "--", graph.name)
    git(project, "commit", "--quiet", "-m", "Approve a new prefix test for the next release")
    approval = git(project, "rev-parse", "HEAD").stdout.strip()
    planned = graph.read_bytes()
    revision = original["revision"] + 1
    unprotect = dict(op="set_requirement_retained", id=case, retained=False)
    mutations = {
        "missing": [unprotect, dict(op="remove", id=case)],
        "weakened": [unprotect, dict(op="replace", id=case, node=graph_example(fixtures["weakened"], boundary))],
    }
    arguments = dict(revision=revision, artifact="dylib", preserve_from=old_release)
    decisions = {}
    independent = {}
    without_approval = {}
    for name, edits in mutations.items():
        # Produce a shadow artifact with the same candidate and the previous
        # release gate. Independent consumers never read the proposed examples.
        output = project / f"{name}-without-plan.dylib"
        previous, _ = graph_query(binary, graph, "deliver", dict(arguments, edits=edits, output=output.name))
        behavior = observe(output, blocks[:1], False, [PLANNED_LENGTH])[API]["passed"] == 1
        if (previous["artifact"]["status"] != "published"
                or (case in previous["verified_requirements"]) != (name == "weakened") or not behavior):
            raise ValueError(f"the prior-only gate should accept the {name} example with correct native behavior")
        without_approval[name] = plan_decision(True, "release", behavior, False)

        # The publishing job supplies the same approval regardless of what the
        # candidate used to get a local artifact. It need not edit the submission.
        submitted = graph.read_bytes()
        for route, saved, candidate_revision, edits_to_publish in (
            ("committed", submitted, previous["revision"], []),
            ("atomic", planned, revision, edits),
        ):
            graph.write_bytes(saved)
            output = project / f"{name}-{route}.dylib"
            request = dict(arguments, revision=candidate_revision, edits=edits_to_publish,
                           plan_from=approval, output=output.name)
            reply, refused = call(binary, graph, "deliver", request)
            first, = refused["diagnostics"]
            report = first["planned_requirements"]
            (item,) = report["items"]
            want = "missing" if name == "missing" else "revised"
            if (not reply["isError"] or first["code"] != "planned_requirements_unmet"
                    or report["stage"] != "plan" or report[want] != 1
                    or (item["id"], item["status"]) != (case, want)
                    or graph.read_bytes() != saved or output.exists()):
                raise ValueError(f"the {route} gate should reject the {name} example before building")
            if route == "committed":
                independent[name] = plan_decision(False, "plan", behavior, False)
        decisions[name] = plan_decision(False, "plan", behavior, False)
    accepted, _ = graph_query(binary, graph, "deliver",
                              dict(arguments, plan_from=approval, output="with-plan.dylib", edits=[]))
    evidence = accepted["planned_requirements"]
    # The saved forwarding rule is one condition in addition to the native examples.
    behavior = observe(project / "with-plan.dylib", blocks[:1], False, [PLANNED_LENGTH])[API]["passed"] == 1
    if (accepted["artifact"]["status"] != "published" or case not in accepted["verified_requirements"]
            or evidence["satisfied"] != len(accepted["verified_requirements"]) + 1 or not behavior
            or accepted["revision"] != revision or graph.read_bytes() != planned):
        raise ValueError("the approved new example must be verified and match the independent C client")
    decisions["approved"] = plan_decision(True, "release", behavior, True)
    independent["approved"] = decisions["approved"]
    return approval, {"planned_input":PLANNED_LENGTH,"accepted_checks":evidence["satisfied"],
            "accepted_native_examples":len(accepted["verified_requirements"]),"omission_detected":True,
            "decisions":decisions,"independent_release":independent,"without_approval":without_approval}


def mizume(binary, project, graph, imported, binding, digest, blocks):
    pin = dict(op="replace", id=binding, node=dict(imported, archive=digest))
    first, _ = graph_query(binary, graph, "deliver", dict(revision=1, artifact="dylib", output="first.dylib", edits=[pin]))
    if first["artifact"]["status"] != "published" or len(first["verified_requirements"]) != len(blocks)*len(SIZES):
        raise ValueError("the original C library did not pass its saved cases")
    baseline_results = observe(project / "first.dylib", blocks, fixed=False)
    git(project, "init", "--quiet")
    git(project, "add", "--", graph.name)
    git(project, "commit", "--quiet", "-m", "Approve the variable LZ4 prefix API")
    baseline = git(project, "rev-parse", "HEAD").stdout.strip()
    variant = dict(op="bind_c_argument", symbol=API, variant=FIXED, argument=1, value=PREFIX, inherit_examples=True,
                   retain_delegation="Decode the first 64 bytes using the same decoder")
    second, _ = graph_query(binary, graph, "deliver", dict(revision=2, artifact="dylib", output="second.dylib",
                            preserve_from=baseline, edits=[variant]))
    if (second["artifact"]["status"] != "published" or second["refactorings"][0]["inherited_examples"] != len(blocks)
            or second["preservation"]["checks"]["c_abi"]["preserved"] != 1
            or len(second["verified_requirements"]) != len(blocks)*(len(SIZES)+1)):
        raise ValueError("the new C library did not inherit the selected cases")
    compatible_results = observe(project / "second.dylib", blocks, fixed=True)
    original = graph.read_bytes()
    nodes = json.loads(original)["nodes"]
    boundary = second["inserted"][0]["id"]
    wrapper = nodes[str(nodes[str(boundary)]["function"])]
    literal = nodes[str(wrapper["result"])]["args"][1]
    if nodes[str(literal)] != {"kind":"i32","value":PREFIX}:
        raise ValueError("the fixed position is not the middle C parameter")
    fault = dict(op="replace", id=literal, node=dict(kind="i32",value=PREFIX//2))
    reply, refusal = call(binary, graph, "apply", dict(revision=second["revision"], edits=[fault]))
    if (not reply["isError"] or refusal["diagnostics"][0]["code"] != "delegation_mismatch"
            or graph.read_bytes() != original):
        raise ValueError("the changed length should be rejected before native verification")

    aliases = GraphEdits(second["revision"], json.loads(original)["next_id"])
    first, second_half = (aliases.integer(PREFIX // 2) for _ in range(2))
    combined = aliases.binary("add", first, second_half)
    predefined = aliases.node("let", name="header_length", ty="i32", value=combined)
    aliased_input = aliases.node("let", name="data", ty="byte_view", value=aliases.read(wrapper["params"][0]))
    first_argument = nodes[str(wrapper["result"])]["args"][0]
    extra = [dict(op="replace", id=wrapper["body"], node=dict(kind="block", statements=[predefined, aliased_input])),
             dict(op="replace", id=literal, node=dict(kind="read", binding=predefined)),
             dict(op="replace", id=first_argument, node=dict(kind="read", binding=aliased_input))]
    alias_filename = "with-constant.dylib"
    refactored, _ = graph_query(binary, graph, "deliver", dict(revision=second["revision"], artifact="dylib",
                                output=alias_filename, preserve_from=baseline, edits=[*aliases.requests[1:], *extra]))
    if (refactored["artifact"]["status"] != "published"
            or observe(project / alias_filename, blocks, fixed=True) != compatible_results
            or refactored["verified_requirements"] != second["verified_requirements"]):
        raise ValueError("the local aliases must preserve the native C contracts")
    refactored_graph = graph.read_bytes()
    fault = dict(op="replace", id=second_half, node=dict(kind="i32", value=0))
    reply, refused = call(binary, graph, "apply", dict(revision=refactored["revision"], edits=[fault]))
    if (not reply["isError"] or refused["diagnostics"][0]["code"] != "delegation_mismatch"
            or graph.read_bytes() != refactored_graph):
        raise ValueError("a changed constant component must still fail static forwarding")
    old_boundary, = [int(identifier) for identifier, node in nodes.items() if node.get("symbol") == API]
    approval, plan = check_planned_release(binary, project, graph, baseline, old_boundary, blocks)
    revision = check_approved_revision(binary, project, graph, approval, boundary, second_half, blocks)
    return {"original":baseline_results,"published":compatible_results,"verified_retained_and_new":len(second["verified_requirements"]),
            "cases_inherited":len(blocks),"edits_for_migration":1,"fixed_argument":1,"static_rejection":refusal["diagnostics"][0]["code"],
            "equivalent_local_bindings":{"verified": len(refactored["verified_requirements"]),
                                         "changed_component": refused["diagnostics"][0]["code"]},
            "release_acceptance_plan":plan,"approved_revision":revision}


def check_approved_revision(binary, project, graph, old, fixed, constant, blocks):
    def checkpoint(message):
        git(project, "add", "--", graph.name)
        git(project, "commit", "--quiet", "-m", message)
        return git(project, "rev-parse", "HEAD").stdout.strip()

    snapshot = semantic_snapshot(graph)
    changed = dict(op="replace", id=constant, node=dict(kind="i32", value=0))
    new_length = PREFIX // 2
    edits = [changed]
    revisions = []
    for identifier, node in snapshot["nodes"].items():
        if node.get("retained") and node.get("targets") == [fixed]:
            if "delegation" in node:
                replacement = dict(node, statement="Decode the first 32 bytes using the same decoder",
                                   delegation=dict(node["delegation"], value=new_length))
            else:
                incoming, output = node["inputs"]
                fixture = output["output"]
                wanted = list(fixture["expected"][:new_length]) + fixture["initial"][new_length:]
                replacement = dict(node, expected_result=new_length, inputs=[
                    incoming, {"output": dict(fixture, expected=wanted)},
                ])
            identifier = int(identifier)
            revisions.append(identifier)
            edits.extend([dict(op="set_requirement_retained", id=identifier, retained=False),
                          dict(op="replace", id=identifier, node=replacement)])
    planned, _ = graph_query(binary, graph, "apply", dict(revision=snapshot["revision"], edits=edits))
    plan = checkpoint("Approve only the new fixed prefix behavior")
    before = graph.read_bytes()
    args = dict(revision=planned["revision"], artifact="dylib", preserve_from=old, plan_from=plan, edits=[])
    reply, result = call(binary, graph, "deliver", dict(args, output="unapproved.dylib"))
    if (not reply["isError"] or result["diagnostics"][0]["code"] != "release_preservation_failed"
            or result["diagnostics"][0]["release_preservation"]["checks"]["baseline_comparison"]["regression"] != len(blocks)
            or graph.read_bytes() != before or (project / "unapproved.dylib").exists()):
        raise ValueError("the protected old fixed prefix should still need precise approval")
    release = "fixed-32.dylib"
    accepted, _ = graph_query(binary, graph, "deliver", dict(args, output=release, revise_requirements=revisions))
    preservation = accepted["preservation"]
    native = observe(project / release, blocks, True, fixed_length=new_length)
    if (accepted["artifact"]["status"] != "published" or preservation["approved_revisions"] != sorted(revisions)
            or accepted["revision"] != planned["revision"] or graph.read_bytes() != before
            or len(revisions) != len(blocks) + 1 or preservation["checks"]["c_abi"]["preserved"] != 2
            or native != {API:{"passed":len(blocks)*len(SIZES),"failed":0},FIXED:{"passed":len(blocks),"failed":0}}):
        raise ValueError("the approved revision should preserve both C declarations and the other behavior")
    scoped_release = "fixed-32-scoped.dylib"
    scoped, _ = graph_query(binary, graph, "deliver", dict(args, output=scoped_release,
                            revise_requirements_for=fixed, receipt="summary"))
    scope = scoped["preservation"]["approved_revision_scope"]
    if (scope != {"target":fixed, "count":len(revisions), "sample_ids":sorted(revisions)[:4]}
            or scoped["artifact"]["status"] != "published" or graph.read_bytes() != before
            or observe(project / scoped_release, blocks, True, fixed_length=new_length) != native):
        raise ValueError("target-scoped approval must produce the same release")
    selectors = {"explicit": {"revise_requirements": revisions}, "scope": {"revise_requirements_for": fixed}}
    selection_bytes = {mode:len(json.dumps(selector, separators=(",", ":")).encode())
                       for mode, selector in selectors.items()}
    return {"before_length":PREFIX,"after_length":new_length,"approved_conditions":len(revisions),
            "preserved_public_symbols":2,"independent_native":native,
            "scoped_approval":{"selection_bytes":selection_bytes,"receipt":scope},
            "decisions":{
                "unapproved":dict(accepted=False, stage="preservation", old_fixed_failures=len(blocks)),
                "approved":dict(accepted=True, stage="release", independent_native=native),
            }}


def control(arm, root, header, archive, blocks):
    spec, suffix = (RUST, "rs") if arm == "rust" else (CPP, "cpp")
    source = root / f"control.{suffix}"
    results = {}
    for name, requested in (("published", PREFIX), ("changed", PREFIX // 2)):
        source.write_text(spec.replace("FIXED_BYTES", str(requested)))
        artifact = root / f"{arm}-{name}.dylib"
        lowered = root / f"{arm}-{name}.ll"
        if arm == "rust":
            run("rustc", "--edition=2024", "-O", "--crate-type=cdylib", source,
                "-C", f"link-arg={archive}", "-o", artifact)
            run("rustc", "--edition=2024", "--crate-type=cdylib", "--emit=llvm-ir", source, "-o", lowered)
        else:
            run("clang++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror", "-dynamiclib", "-I", header.parent,
                source, archive, "-o", artifact)
            run("clang++", "-std=c++17", "-S", "-emit-llvm", "-I", header.parent, source, "-o", lowered)
        # A deliberate strong baseline for this wrapper shape. The constants
        # are read from the compiled C call, not the source fixture generator.
        lowered_text = lowered.read_text()
        section, = re.findall(r"(?m)^define[^\n]*@decode_head\([^\n]*\{\n(.*?)^\}", lowered_text, re.DOTALL)
        (arguments,) = re.findall(r"\bcall\s+i32\s+@decode_prefix\(([^)]*)\)", section)
        middle = arguments.split(",")[2].strip().split()
        if middle[0] != "i32" or int(middle[-1]) != requested:
            raise ValueError("the source control's middle argument was not observed in LLVM IR")
        results[name] = {"native":observe(artifact, blocks, fixed=True),
                         "static_argument_matches_approval":int(middle[-1]) == PREFIX}
        if name == "published":
            results[name]["release_acceptance_plan"] = check_source_plan(arm, root, artifact, blocks)
    results["approved_revision"] = check_source_revision(
        root / f"{arm}-fixtures", root / f"{arm}-changed.dylib", blocks)
    return results


def check_source_revision(project, artifact, blocks):
    path = project / "release-profile.json"

    def checkpoint(length):
        profile = {"variable_lengths": list(SIZES), "fixed_length": length}
        path.write_text(json.dumps(profile))
        git(project, "add", "--", path.name)
        git(project, "commit", "--quiet", "-m", f"Approve the {length}-byte prefix profile")
        commit = git(project, "rev-parse", "HEAD").stdout.strip()
        return json.loads(git(project, "show", f"{commit}:{path.name}").stdout)

    baseline = checkpoint(PREFIX)
    approved = checkpoint(PREFIX // 2)
    if approved["variable_lengths"] != baseline["variable_lengths"]:
        raise ValueError("a fixed-prefix revision must preserve the variable API")
    decisions = {}
    for name, profile in (("unapproved", baseline), ("approved", approved)):
        native = observe(artifact, blocks, fixed=True, lengths=profile["variable_lengths"],
                         fixed_length=profile["fixed_length"])
        failures = native[FIXED]["failed"]
        if native[API]["failed"] or failures != (len(blocks) if name == "unapproved" else 0):
            raise ValueError(f"the source release policy misclassified the {name} fixed-prefix change")
        decisions[name] = (dict(accepted=False, stage="preservation", old_fixed_failures=failures)
                           if failures else dict(accepted=True, stage="release", independent_native=native))
    return decisions


def check_source_plan(arm, root, artifact, blocks):
    project = root / f"{arm}-fixtures"
    project.mkdir()
    git(project, "init", "--quiet")
    fixtures = planned_examples(blocks)
    path = project / "fixtures.json"
    path.write_text(json.dumps([fixtures["approved"]]))
    git(project, "add", "--", path.name)
    git(project, "commit", "--quiet", "-m", "Approve the same prefix test in the source control")
    commit = git(project, "rev-parse", "HEAD").stdout.strip()
    approved = json.loads(git(project, "show", f"{commit}:{path.name}").stdout)

    decisions = {}
    for name, candidate in (("approved", approved), ("missing", []), ("weakened", [fixtures["weakened"]])):
        path.write_text(json.dumps(candidate))
        saved = json.loads(path.read_text())
        matches = saved == approved
        if matches:
            case, = saved
            if observe(artifact, [(bytes(case["source"]), bytes(case["prefix"]))],
                       False, [case["length"]])[API]["passed"] != 1:
                raise ValueError("the source gate accepted a failing native case")
        # Check the originally required behavior independently of this gate and
        # the submitted fixture, including for scenarios the gate rejected.
        behavior = observe(artifact, blocks[:1], False, [PLANNED_LENGTH])[API]["passed"] == 1
        if not behavior or matches != (name == "approved"):
            raise ValueError(f"the shared source-language release check misclassified {name}")
        decisions[name] = plan_decision(matches, "release" if matches else "plan", behavior, matches)
    # If the publisher selects no approved manifest, the previously run
    # public-interface cases make all three already-built variants eligible.
    without_approval = {name:plan_decision(True,"release",decisions[name]["approved_behavior"],False)
                        for name in ("missing","weakened")}
    return {"planned_input":PLANNED_LENGTH,"accepted_native_examples":1,"omission_detected":True,
            "decisions":decisions,"independent_release":decisions,"without_approval":without_approval}


def compare_wait(before, after, graph):
    binaries = {"polling": before, "exit_notification": after}
    trials = []
    expected = None
    for i in range(5):
        order = list(binaries) if i % 2 == 0 else list(reversed(binaries))
        durations = {}
        for mode in order:
            start = monotonic()
            report, _ = graph_query(binaries[mode], graph, "verify", {})
            durations[mode] = round(monotonic() - start, 6)
            if expected is None:
                expected = report
            if report != expected or not all(case["passed"] for case in report["function_checks"]):
                raise ValueError("the execution wait modes produced different verification results")
        trials.append({"order": order, "seconds": durations})
    return {
        "binaries": {mode: sha256(path.read_bytes()).hexdigest() for mode, path in binaries.items()},
        "verified_c_examples": len(expected["function_checks"]),
        "verification_sha256": sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest(),
        "trials": trials,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="an installed LZ4 1.10.0 prefix with include/ and lib/")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--compare-native-wait", type=Path, metavar="BEFORE",
                        help="compare two wait implementations on the same pinned verification")
    parser.add_argument("--direct-import",action="store_true",
                        help="build the graph directly against the released liblz4 with generated C arguments")
    parser.add_argument("--from-header",action="store_true",
                        help="derive the direct declaration from the installed header and supplied argument roles")
    args = parser.parse_args()
    direct = args.direct_import or args.from_header
    binary = args.binary.resolve()
    include = args.prefix.resolve() / "include"
    library = args.prefix.resolve() / "lib"
    blocks = inputs(library / "liblz4.dylib")
    with TemporaryDirectory(prefix="mizume-lz4-c-") as folder:
        root = Path(folder).resolve()
        project = root / "mizume"
        assets = root / "archives"
        project.mkdir()
        assets.mkdir()
        if args.from_header:
            shutil.copyfile(include / "lz4.h", project / "upstream.h")
        graph, imported, binding, binding_sizes = prepare_graph(binary,project,blocks,direct,args.from_header)
        header = project / "host.h"
        if direct:
            control_header = root / "control-header"
            control_header.mkdir()
            prepare_graph(binary,control_header,[])
            header = control_header / "host.h"
            for compiler, standard, language in (("clang","c17","c"),("clang++","c++17","c++")):
                run(compiler,f"-std={standard}","-fsyntax-only","-x",language,
                    "-include",include / "lz4.h","-include",project / "lz4-import.h",os.devnull)
        adapter, obj, archive = (root / f"shim.{suffix}" for suffix in ("c", "o", "a"))
        adapter.write_text(ADAPTER)
        static_library = library / "liblz4.a"
        run("clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror", "-I", include,
            "-include", header, "-c", adapter, "-o", obj)
        run("libtool", "-static", "-D", "-o", archive, obj, static_library)
        digest = sha256(archive.read_bytes()).hexdigest()
        installed = assets / f"{digest}.a"
        archive.rename(installed)
        graph_digest = digest
        if direct:
            graph_digest = sha256(static_library.read_bytes()).hexdigest()
            shutil.copyfile(static_library,assets / f"{graph_digest}.a")
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(assets)}):
            graph_result = mizume(binary, project, graph, imported, binding, graph_digest, blocks)
            if args.compare_native_wait:
                measured = compare_wait(args.compare_native_wait.resolve(), binary, graph)
                print(json.dumps(measured, indent=2, sort_keys=True))
                return
        controls = {arm: control(arm, root, header, installed, blocks) for arm in ("rust", "cpp")}
        positive = {API:{"passed":len(blocks)*len(SIZES),"failed":0},FIXED:{"passed":len(blocks),"failed":0}}
        negative = {**positive,FIXED:{"passed":0,"failed":len(blocks)}}
        if graph_result["original"] != {API:positive[API]} or graph_result["published"] != positive or any(
                report["published"]["native"] != positive or not report["published"]["static_argument_matches_approval"]
                or report["changed"] != {"native":negative,"static_argument_matches_approval":False}
                for report in controls.values()):
            raise ValueError("the independent C clients gave unexpected results")
        if any(report["published"]["release_acceptance_plan"][field]
               != graph_result["release_acceptance_plan"][field] for report in controls.values()
               for field in ("decisions","independent_release","without_approval")):
            raise ValueError("the release gates disagree on which candidates are eligible")
        if any(report["approved_revision"] != graph_result["approved_revision"]["decisions"]
               for report in controls.values()):
            raise ValueError("the release gates disagree on the scope of the approved revision")
        result = {"release":"v1.10.0","blocks":len(blocks),"prefix_lengths":SIZES,
                  "mizume_sha256":sha256(binary.read_bytes()).hexdigest(),
                  "upstream_archive_sha256":sha256(static_library.read_bytes()).hexdigest(),
                  "pinned_archive_sha256":graph_digest,"mizume":graph_result,"source_controls":controls}
        if direct:
            result.update(direct_import=True,source_control_archive_sha256=digest)
        if binding_sizes:
            result["binding_edit_bytes"] = binding_sizes
        print(json.dumps(result,indent=2,sort_keys=True))


if __name__ == "__main__":
    main()
