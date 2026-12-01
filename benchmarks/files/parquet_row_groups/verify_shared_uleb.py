"""Check the named dependency once and refuse an unapproved module in both callers."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.parquet_row_groups.compact import Edits, ULEB_PIN
from benchmarks.support import ROOT, call

BASE = "38e93c7d5b2e512643c932613f0c26f6aebdfcf9"
ORIGINAL = ("decimal", "fixed_decimal", "elapsed_time", "civil_dates")


def kernel(compiler, graph, tool, **args):
    reply, result = call(compiler, graph, tool, args)
    if reply["isError"]:
        raise ValueError(result)
    return result


def check(compiler, parquet_work, pmtiles_work):
    with TemporaryDirectory(prefix="mz-uleb-") as folder:
        work = Path(folder)
        old = work/"old_numeric.spg.json"
        old.write_bytes(run(["git","show",f"{BASE}:stdlib/numeric.spg.json"],cwd=ROOT,
                            check=True,capture_output=True,timeout=10).stdout)
        library_bytes = (ROOT/"stdlib/numeric.spg.json").read_bytes()
        current = work/"numeric.spg.json"
        current.write_bytes(library_bytes)

        def pin(path, name):
            return kernel(compiler,path,"overview",view="module_pin",module=name)["sha256"]

        pins = {name: pin(current,name) for name in ORIGINAL}
        assert all(pin(old,name) == digest for name,digest in pins.items())
        assert pin(current,"uleb128") == ULEB_PIN
        checks = kernel(compiler,current,"verify")["function_checks"]
        snapshot = json.loads(library_bytes)
        nodes = snapshot["nodes"]
        module, = (node for node in nodes.values() if node.get("name")=="uleb128" and node["kind"]=="module")
        cases = [check for check in checks
                 if set(nodes[str(check["requirement"])]["targets"]) == set(module["exports"])]
        assert len(cases)==11 and all(case["passed"] for case in cases)
        identifier, member = next((int(key),node) for key,node in nodes.items()
                                  if node["kind"]=="choice_variant" and node["name"]=="noncanonical")
        edit = dict(op="replace",id=identifier,node=dict(member,code=7))
        kernel(compiler,current,"apply",revision=snapshot["revision"],edits=[edit])
        assert pin(current,"uleb128") != ULEB_PIN
        assert all(pin(current,name) == digest for name,digest in pins.items())
        rejections = {}
        for name,directory,component in (
            ("parquet",parquet_work,"inventory.component.json"),
            ("pmtiles",pmtiles_work,"tile.component.json"),
        ):
            assert (directory/"numeric.spg.json").read_bytes()==library_bytes
            base = work/component
            base.write_bytes((directory/component).read_bytes())
            output = name+"-rejected"
            graph = work/(name+".spg.json")
            reply,result = call(compiler,graph,"deliver",dict(revision=0,output=output,edits=[
                dict(op="assemble_component",component=component),
            ]))
            assert reply["isError"] and not graph.exists() and not (work/output).exists(), result
            codes = [item["code"] for item in result["diagnostics"]]
            assert codes==["module_snapshot_changed"], result
            rejections[name]=codes[0]
        return dict(uleb128_pin=ULEB_PIN, prior_module_pins=pins, verified_library_examples=len(cases),
                    declined_changed_dependency=rejections)


def upgrade(compiler, parquet_work, pmtiles_work, work):
    work.mkdir(parents=True)
    source = ROOT/"stdlib/numeric.spg.json"
    replacement = work/"next_numeric.spg.json"
    copyfile(source, replacement)
    model = json.loads(source.read_bytes())
    nodes = {int(key):node for key,node in model["nodes"].items()}
    # The status already marks loop termination. Remove the second flag
    # and its writes while keeping the public result and bound intact.
    function, = (node for node in nodes.values() if node.get("name")=="decode_uleb64")
    body = nodes[function["body"]]["statements"]
    active, = (key for key in body if nodes[key].get("name")=="active")
    status, = (key for key in body if nodes[key].get("name")=="status")
    loop, = (nodes[key] for key in body if nodes[key]["kind"]=="while")
    loop_flag = nodes[loop["condition"]]["left"]
    assert nodes[loop_flag]==dict(kind="read",binding=active)
    choice = nodes[status]["ty"]["choice"]
    truncated, = (key for key in nodes[choice]["variants"] if nodes[key]["name"]=="truncated")
    e = Edits(model["revision"],model["next_id"])
    e.replace(loop_flag,kind="choice_is",value=e.read(status),choice=choice,variant=truncated)
    retired = {active,*(key for key,node in nodes.items() if node["kind"]=="set" and node["binding"]==active)}
    for key,node in nodes.items():
        if node["kind"]=="block" and not retired.isdisjoint(node["statements"]):
            e.replace(key,kind="block",statements=[statement for statement in node["statements"] if statement not in retired])
    for key in sorted(retired|{nodes[key]["value"] for key in retired}):
        e.requests.append(dict(op="remove",id=key))
    kernel(compiler,replacement,"apply",revision=model["revision"],edits=e.requests[1:],verify=True)
    updated_pin = kernel(compiler,replacement,"overview",view="module_pin",module="uleb128")["sha256"]
    assert updated_pin!=ULEB_PIN
    environments = (
        ("parquet",parquet_work,"row-groups.spg.json","parquet-row-groups"),
        ("pmtiles",pmtiles_work,"tile.spg.json","select-pmtiles"),
    )
    upgraded = {}
    for name,base,filename,output in environments:
        stage = work/name
        stage.mkdir()
        graph = stage/filename
        copyfile(base/filename,graph)
        copyfile(source,stage/source.name)
        copyfile(replacement,stage/replacement.name)
        run([compiler,"track-ids",graph],cwd=stage,check=True,capture_output=True,timeout=10)
        for args in (["init","-q"],["add",filename],
                     ["-c","user.name=Mizume verifier","-c","user.email=verifier@mizume.invalid",
                      "commit","-qm","Approve the existing consumer and its examples"]):
            run(["git",*args],cwd=stage,check=True,capture_output=True,timeout=10)
        baseline = run(["git","rev-parse","HEAD"],cwd=stage,check=True,capture_output=True,
                       text=True,timeout=10).stdout.strip()
        before = json.loads(graph.read_bytes())
        previous=os.environ.get("MIZUME_NATIVE_ARCHIVES")
        if (base/"archives").is_dir():
            os.environ["MIZUME_NATIVE_ARCHIVES"]=str(base/"archives")
        try:
            outcome = kernel(compiler,graph,"deliver",revision=before["revision"],
                preserve_from=baseline,output=output,edits=[{
                    "op":"update_module","module":"uleb128",
                    "from":dict(snapshot=source.name,scope="module",sha256=ULEB_PIN),
                    "to":dict(snapshot=replacement.name,scope="module",sha256=updated_pin),
                }])
        finally:
            if previous is None:
                os.environ.pop("MIZUME_NATIVE_ARCHIVES",None)
            else:
                os.environ["MIZUME_NATIVE_ARCHIVES"]=previous
        after = json.loads(graph.read_bytes())
        assert before["entry"]==after["entry"]
        for key,node in before["nodes"].items():
            if node["kind"]=="requirement" or node.get("name") in ("decode_uleb64","read_wire_word"):
                assert key in after["nodes"] and after["nodes"][key]["kind"]==node["kind"]
                if node.get("name")!="decode_uleb64":
                    assert after["nodes"][key]==node
        updated, = outcome["refactorings"]
        upgraded[name]=dict(approved_commit=baseline,artifact=outcome["artifact"]["sha256"],
                           verified_requirements=len(outcome["verified_requirements"]),
                           update=updated["updated_module"])
    return dict(previous_pin=ULEB_PIN,new_pin=updated_pin,upgraded_consumers=upgraded)


if __name__=="__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("compiler","parquet_work","pmtiles_work"):
        parser.add_argument(name,type=lambda item:Path(item).resolve())
    parser.add_argument("--upgrade-to",type=lambda item:Path(item).resolve())
    args=parser.parse_args()
    inputs=args.compiler,args.parquet_work,args.pmtiles_work
    result=check(*inputs)
    if args.upgrade_to:
        result["update_trial"]=upgrade(*inputs,args.upgrade_to)
    print(json.dumps(result,indent=2))
