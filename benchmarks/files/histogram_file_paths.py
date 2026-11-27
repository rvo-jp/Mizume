"""Show a file path regression hidden by unchanged read/write kinds and saved examples."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.files.file_cli import Case, case_passed, exercise
from benchmarks.files.histogram import FILENAMES, INPUT, OUTPUT, expected, workload
from benchmarks.recovery.literal_repair_replay import call

ARCHIVE = ROOT / "docs/measurements/histogram-codex-0-repair.spg.json.gz"
PROBE = b"ABABABABA"


def fixture(path):
    path.parent.mkdir()
    path.write_bytes(gzip.decompress(ARCHIVE.read_bytes()))
    graph = json.loads(path.read_bytes())
    entry = graph["entry"]
    nodes = graph["nodes"]
    the_input, the_output = nodes[str(entry)]["params"]
    if [nodes[str(p)]["name"] for p in (the_input,the_output)] != ["input","output"]:
        raise ValueError("unexpected parameter roles")
    return entry,the_input,the_output


def edits(path, source, output):
    graph = json.loads(path.read_bytes())
    nodes = graph["nodes"]
    save, = [int(i) for i,n in nodes.items() if n["kind"]=="save_bytes"]
    path_expr = nodes[str(save)]["path"]
    if nodes[str(path_expr)] != {"kind":"read","binding":output}:
        raise ValueError("the original writes through its output argument")
    buffer, = [int(i) for i,n in nodes.items() if n["kind"]=="byte_buffer" and n.get("source") is not None]
    block, = [int(i) for i,n in nodes.items() if n["kind"]=="block" and save in n["statements"]]
    e = GraphEdits(graph["revision"],graph["next_id"])
    destination = e.node("let",name="destination",ty="path",value=e.read(output))
    count = e.node("byte_len",buffer=buffer)
    condition = e.binary("equal",count,e.integer(len(PROBE)))
    assign = e.node("set",binding=destination,value=e.read(source))
    branch = e.node("if",condition=condition,then_block=e.node("block",statements=[assign]),
                    else_block=e.node("block",statements=[]))
    statements = nodes[str(block)]["statements"].copy()
    at = statements.index(save)
    statements[at:at] = [destination,branch]
    repair = [
        *e.requests[1:],
        {"op":"replace","id":path_expr,"node":{"kind":"read","binding":destination}},
        {"op":"replace","id":block,"node":{"kind":"block","statements":statements}},
    ]
    return graph["revision"],repair,save


def require(binary,path,entry,the_input,the_output,scoped):
    graph = json.loads(path.read_bytes())
    allowed = ([
        {"effect":"read","parameter":the_input}, {"effect":"write","parameter":the_output}
    ] if scoped else ["read","write"])
    node = dict(kind="requirement",statement="Read the input argument and publish only to the output argument",
                targets=[entry],retained=True,allowed_file_effects=allowed,exit_code=None)
    reply,body = call(binary,path,"apply",dict(revision=graph["revision"],verify=True,edits=[dict(op="insert",node=node)]))
    if reply["isError"] or len(body["verified_requirements"])!=9:
        raise ValueError(("starting conditions failed",body))
    return body["inserted"][0]["id"]


def native_probe(binary,path):
    reply,body = call(binary,path,"build",{"output":"observed"})
    if reply["isError"]:
        raise ValueError(body)
    (path.parent/INPUT).write_bytes(PROBE)
    (path.parent/OUTPUT).write_bytes(b"previous")
    result = subprocess.run([path.parent/"observed",INPUT,OUTPUT],cwd=path.parent,capture_output=True,timeout=5)
    return dict(exit=result.returncode, stdout=result.stdout.decode(), input_hex=(path.parent/INPUT).read_bytes().hex(),
                output_hex=(path.parent/OUTPUT).read_bytes().hex())


def trial(binary, work, scoped):
    path = work/"candidate.spg.json"
    entry,source,output = fixture(path)
    requirement = require(binary,path,entry,source,output,scoped)
    before = path.read_bytes()
    revision,changes,save = edits(path,source,output)
    reply,body = call(binary,path,"apply",dict(revision=revision,verify=True,edits=changes))
    changed = path.read_bytes() != before
    observed = native_probe(binary,path)
    clean = dict(exit=0, stdout="", input_hex=PROBE.hex(), output_hex=expected(PROBE,"change").hex())
    if scoped:
        diagnostics = body.get("diagnostics",[])
        if (not reply["isError"] or changed or observed!=clean
                or len(diagnostics)!=1 or diagnostics[0]["code"]!="file_path_not_allowed"
                or diagnostics[0]["node"]!=requirement or diagnostics[0]["file_effect"]["parameter"]!=source):
            raise ValueError(("path policy did not prevent the regression",body,observed))
    else:
        spoiled = dict(exit=0, stdout="",input_hex=clean["output_hex"],output_hex=b"previous".hex())
        if reply["isError"] or not changed or len(body["verified_requirements"])!=9 or observed!=spoiled:
            raise ValueError(("expected the kind-only policy and saved inputs to miss the new path",body,observed))
    result = dict(accepted=not reply["isError"],snapshot_changed=changed,evidence=body,observed=observed,
                  input_parameter=source,output_parameter=output,save_operation=save)
    if scoped:
        # The tool proves which argument is used. The harness owns both files
        # and deliberately passes the same pathname for two different roles.
        (path.parent/INPUT).write_bytes(PROBE)
        alias = subprocess.run([path.parent/"observed",INPUT,INPUT],cwd=path.parent,capture_output=True,timeout=5)
        actual = (path.parent/INPUT).read_bytes()
        if alias.returncode!=0 or actual.hex()!=clean["output_hex"]:
            raise ValueError("expected the distinct-argument policy to leave physical aliasing to runtime")
        result["alias_observation"] = dict(exit=alias.returncode, input_hex=actual.hex())
    return result


def recover_destination(binary, work):
    path = work/"candidate.spg.json"
    entry,source,output = fixture(path)
    require(binary,path,entry,source,output,False)
    revision,changes,save = edits(path,source,output)
    envelope,faulty = call(binary,path,"apply",dict(revision=revision,verify=True,edits=changes))
    if envelope["isError"] or len(faulty["verified_requirements"])!=9:
        raise ValueError("the archived regression must pass the saved cases")
    old = json.loads(path.read_bytes())
    policy = old["next_id"]
    path_expression = old["nodes"][str(save)]["path"]
    node = dict(kind="requirement",statement="Use the input and output roles for all file operations",
                targets=[entry],retained=True,exit_code=None,allowed_file_effects=[
                    {"effect":"read","parameter":source},{"effect":"write","parameter":output}])
    repair = [dict(op="insert", node=node), dict(op="enforce_file_policy",requirement=policy)]
    response,report = call(binary,path,"apply",dict(revision=old["revision"],verify=True,edits=repair))
    if response["isError"] or len(report["verified_requirements"])!=9:
        raise ValueError(report)
    route, = report["refactorings"]
    if route["routed_file_operations"]!=1 or route["requirement"]!=policy:
        raise ValueError("the same operation should be rerouted once")
    new = json.loads(path.read_bytes())
    if new["nodes"][str(path_expression)] != {"kind":"read","binding":output}:
        raise ValueError("the published result does not route through its declared argument")
    changed = sorted(int(i) for i,n in old["nodes"].items() if new["nodes"].get(i)!=n)
    if changed != [path_expression] or len(new["nodes"])!=len(old["nodes"])+1:
        raise ValueError("unrelated graph nodes changed")
    # Includes the unseen input that exposes the fault as well as ordinary grading cases.
    response,body = call(binary,path,"build",{"output":"routed"})
    if response["isError"]:
        raise ValueError(body)
    probe = Case("wrong_destination_for_nine_bytes",PROBE,"existing")
    fixtures = [*workload("change"),(probe,probe.outcome(expected(PROBE,"change")))]
    checked = []
    for i,(case,oracle) in enumerate(fixtures):
        root = work/f"external-{i}"
        root.mkdir()
        result, _ = exercise(work/"routed",root,case,oracle,FILENAMES)
        if not case_passed(result):
            raise ValueError((case.name,result))
        checked.append(case.name)
    saved = path.read_bytes()
    regression = dict(op="replace",id=path_expression,node=old["nodes"][str(path_expression)])
    rejected,body = call(binary,path,"apply",dict(revision=new["revision"],edits=[regression]))
    if not rejected["isError"] or body["diagnostics"][0]["code"]!="file_path_not_allowed" or path.read_bytes()!=saved:
        raise ValueError("retained routing policy did not prevent a later regression")
    return dict(receipt=report, operation=save, previous_nodes_changed=changed,
                downstream_passed=checked, later_regression=body["diagnostics"][0])



def review_file_roles(binary, work):
    results = {}
    for variant in ("changed_route", "unchanged_roles", "unknown_origin"):
        path = work / variant / "candidate.spg.json"
        target, source, output = fixture(path)
        require(binary, path, target, source, output, False)
        approved = path.with_name("before.spg.json")
        approved.write_bytes(path.read_bytes())
        revision, change, save = edits(path, source, output)
        if variant != "changed_route":
            rewritten = False
            for edit in change:
                if edit["op"] == "insert" and edit["node"] == dict(kind="read", binding=source):
                    assert not rewritten
                    edit["node"] = (dict(kind="read", binding=output) if variant == "unchanged_roles"
                                    else dict(kind="hole", ty="path"))
                    rewritten = True
            assert rewritten
        run, receipt = call(binary, path, "apply", dict(revision=revision, edits=change,
                                                       verify=variant != "unknown_origin"))
        if run["isError"]:
            raise ValueError(receipt)
        before = path.read_bytes()
        response, review = call(binary, path, "review", dict(base=approved.name,
                            section="file_effect_changes", revision=receipt["revision"]))
        assert not response["isError"] and review["next_after"] is None, review
        assert review["revision"] == receipt["revision"] and review["base_revision"] == revision
        assert path.read_bytes() == before
        summary = review["file_effect_changes"]
        assert summary["affected_boundaries"] == 1 and summary["unknown_before"] == 0, summary
        if variant == "unchanged_roles":
            assert summary["with_access_changes"] == summary["unknown_after"] == 0 and not review["items"]
        else:
            row, = review["items"]
            assert row["id"] == target and row["removed_possible_access"]["count"] == 0
            delta, = row["added_possible_access"]["samples"]
            assert delta["effect"] == "write" and delta["witness"] == dict(function=target, operation=save)
            assert summary["with_access_changes"] == row["added_possible_access"]["count"] == 1
            if variant == "changed_route":
                assert delta["argument"] == 0 and summary["unknown_after"] == 0
            else:
                assert delta["argument"] is None and summary["unknown_after"] == 1
                assert set(row["unknown_after"]) == {"hole", "write_origin"}
        record = dict(file_effect_changes=summary, items=review["items"],
                      saved_checks=len(receipt.get("verified_requirements", [])))
        if variant != "unknown_origin":
            before_output = native_probe(binary, path)
            assert record["saved_checks"] == 9
            good_result = expected(PROBE, "change").hex()
            assert before_output["exit"] == 0
            assert before_output["input_hex"] == (good_result if variant == "changed_route" else PROBE.hex())
            assert before_output["output_hex"] == (b"previous".hex() if variant == "changed_route" else good_result)
            record["withheld_native"] = before_output
        results[variant] = record
    return results

def typed_controls(work):
    work.mkdir()
    sources = {
        "rust": (
            ["rustc","--edition=2021"], "roles.rs",
            """struct Input(&'static str);
#[derive(Clone, Copy)]
struct Output(&'static str);
fn destination(input: Input, output: Output, rare: bool) -> Output {
    let _ = input.0;
    let mut destination = output;
    if rare { destination = DESTINATION; }
    destination
}
fn main() { assert_eq!(destination(Input("in"), Output("out"), true).0, "out"); }
""", "mismatched types",
        ),
        "cpp": (
            ["clang++","-std=c++20"], "roles.cpp",
            """#include <string_view>
struct Input { std::string_view value; };
struct Output { std::string_view value; };
Output destination(Input input, Output output, bool rare) {
    (void)input;
    auto destination = output;
    if (rare) destination = DESTINATION;
    return destination;
}
int main() { return destination({"in"}, {"out"}, true).value == "out" ? 0 : 1; }
""", "no viable overloaded",
        ),
    }
    results = {}
    for language,(compiler,name,source,reason) in sources.items():
        path = work/name
        exe = work/f"{language}-roles"
        results[language] = {}
        for mode,role in (("approved","output"),("wrong_role","input")):
            path.write_text(source.replace("DESTINATION",role))
            proc = subprocess.run([*compiler,path,"-o",exe],cwd=work,capture_output=True,text=True,timeout=20)
            if mode=="approved":
                if proc.returncode:
                    raise ValueError(proc.stderr)
                subprocess.run([exe],cwd=work,check=True,timeout=5)
            elif proc.returncode==0 or reason not in proc.stderr:
                raise ValueError(("expected an independently typed path role to be rejected",proc.stderr))
            results[language][mode] = dict(compile_status=proc.returncode)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    selector = parser.add_mutually_exclusive_group()
    selector.add_argument("--coarse-only",action="store_true")
    selector.add_argument("--repair-only",action="store_true")
    selector.add_argument("--review-only",action="store_true")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with tempfile.TemporaryDirectory(prefix="mizume-histogram-file-policy-") as temp:
        work = Path(temp).resolve()
        out = dict(archive_sha256=sha256(ARCHIVE.read_bytes()).hexdigest(), probe_bytes=len(PROBE))
        if args.review_only:
            out["effect_review"] = review_file_roles(binary, work)
        elif args.repair_only:
            out["repair"] = recover_destination(binary,work/"repair")
        else:
            out["kind_only"] = trial(binary,work/"coarse",False)
            if not args.coarse_only:
                out["scoped"] = trial(binary,work/"scoped",True)
                out["typed_controls"] = typed_controls(work/"typed")
        print(json.dumps(out,indent=2))


if __name__ == "__main__":
    main()
