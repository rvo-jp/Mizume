"""Replay a real SQLite C client across a tracked argument permutation."""

from argparse import ArgumentParser
from ctypes import CDLL, POINTER, c_size_t, c_uint8
from hashlib import sha256
import json
from pathlib import Path
from shutil import copy2
from subprocess import run

from benchmarks.native.foreign_loan_binding import sqlite_consumer
from benchmarks.native.foreign_loan_binding.verify_sqlite import catalog, check, digest, report
from benchmarks.native.linked_c_argument_migration.plan import SYMBOL, fixed_baseline, prepared_edits
from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call

SQLITE_RESEARCH = "010edddc4ed7f99e5ed55d2fbc9ed18985d76d05"
HERE = Path(__file__).resolve().parent


def build(compiler, graph, request, action="build"):
    reply, outcome = call(compiler,graph,action,request)
    if reply["isError"]:
        raise ValueError(outcome)
    return outcome


def git(directory, *args):
    return run(["git","-c","user.name=Mizume verifier","-c","user.email=verifier@mizume.invalid",*args],
               cwd=directory,check=True,capture_output=True,timeout=20).stdout.decode().strip()


def add_internal_caller(compiler, graph):
    snapshot = json.loads(graph.read_text())
    nodes = snapshot["nodes"]
    module_id, module = next((int(key),node) for key,node in nodes.items() if node["kind"]=="module")
    source = next(node["function"] for node in nodes.values()
                  if node.get("kind")=="c_export" and node.get("symbol")==SYMBOL)
    e = GraphEdits(snapshot["revision"],snapshot["next_id"])
    first, second = [e.node("parameter",name=name,ty="byte_view") for name in ("id","name")]
    value = e.node("call",function=source,args=[e.read(first),e.read(second)])
    internal = e.node("function",name="old_internal_use",params=[first,second],returns="size",
                      body=e.node("block",statements=[]),result=value)
    sig = dict(params=["const_u8_bytes","const_u8_bytes"],returns="size")
    boundary = e.node("c_export",symbol="old_internal_use",function=internal,signature=sig)
    inputs = [b"7",b"Park Street"]
    e.node("requirement",statement="Internal use keeps the old logical association.",
           targets=[boundary],retained=True,inputs=list(map(list,inputs)),
           expected_result={"size":str(sqlite_consumer.fingerprint(*inputs))})
    e.requests.append(dict(op="replace",id=module_id,node=dict(module,
        functions=[*module["functions"],internal], exports=[*module["exports"],internal])))
    e.commit(compiler,graph)
    return source,internal


def observe_version(reader, database, reference):
    return len(reference.names),sha256(check(reader,database,"direct",report(catalog(reference)))).hexdigest()


def check_exports(library):
    handles = CDLL(str(library))
    pointer = POINTER(c_uint8)
    for name, value_order in ((SYMBOL+"_v2", (b"Park Street",b"7")),
                               ("old_internal_use", (b"7",b"Park Street"))):
        function = getattr(handles,name)
        function.argtypes = [pointer,c_size_t,pointer,c_size_t]
        function.restype = c_size_t
        a,b = [(c_uint8*len(raw)).from_buffer_copy(raw) for raw in value_order]
        assert function(a,len(a),b,len(b)) == sqlite_consumer.fingerprint(b"7",b"Park Street")


def verify_candidate(compiler, graph, commit, symbol, current_name):
    model, previous = fixed_baseline(graph,commit)
    nodes = {int(key):node for key,node in model["nodes"].items()}
    old = next(node for node in nodes.values() if node["kind"]=="c_export" and node["symbol"]==symbol)
    approved_copy = graph.with_name("approved-"+graph.name)
    approved_copy.write_bytes(previous)
    observed = build(compiler,approved_copy,dict(
        view="public_api",names=[symbol],include_snapshot_sha256=True),"overview")
    assert observed["revision"] == model["revision"], observed
    implementation = nodes[old["function"]]
    order = list(reversed(implementation["params"]))
    failed, _ = prepared_edits(model,symbol,order,incorrect_wrapper=True)
    options = dict(revision=model["revision"],snapshot_sha256=observed["snapshot_sha256"],preserve_from=commit,artifact="dylib")
    reply, failure = call(compiler,graph,"deliver",dict(options,edits=failed,output="rejected-"+current_name))
    assert reply["isError"] and graph.read_bytes()==previous, failure
    assert not (graph.parent/("rejected-"+current_name)).exists()
    rejected = [diagnostic["code"] for diagnostic in failure["diagnostics"]]
    assert rejected and set(rejected)=={"function_example_failed"}, failure
    edits, plan = prepared_edits(model,symbol,order)
    outcome = build(compiler,graph,dict(options,edits=edits,output="next-"+current_name),"deliver")
    after = graph.read_bytes()
    stale_output = "stale-"+current_name
    reply, stale = call(compiler,graph,"deliver",dict(
        options,revision=outcome["revision"],edits=[],output=stale_output))
    assert reply["isError"] and graph.read_bytes()==after, stale
    assert not (graph.parent/stale_output).exists()
    assert [item["code"] for item in stale["diagnostics"]]==["stale_snapshot"], stale
    try:
        fixed_baseline(graph,commit)
    except ValueError as err:
        assert "unchanged approved snapshot" in str(err)
    else:
        raise RuntimeError("reused the approved publication plan after the source changed")
    now = json.loads(after)
    assert now["nodes"][str(old["function"])] == dict(implementation,params=order)
    for key,node in model["nodes"].items():
        if node["kind"]=="requirement":
            assert now["nodes"][key] == node
    return plan,outcome,rejected


def verify(compiler, work, sqlite_checkout, sqlite_include, sqlite_library, inputs, catalog_update):
    assert git(sqlite_checkout,"rev-parse","HEAD")==SQLITE_RESEARCH
    import benchmarks.files
    benchmarks.files.__path__.append(str(sqlite_checkout/"benchmarks/files"))
    from benchmarks.files.sqlite_live_catalog import verify as fixture
    from benchmarks.files.sqlite_live_catalog.independent_sqlite import Library

    work.mkdir(parents=True)
    graph = work/"row.spg.json"
    sqlite_consumer.construct(compiler,graph)
    add_internal_caller(compiler,graph)
    run([compiler,"track-ids",graph],cwd=work,check=True,capture_output=True,timeout=10)
    git(work,"init","--quiet")
    git(work,"add",graph.name)
    git(work,"commit","-q","-m","Approve the native catalog arguments and retained examples")
    accepted = git(work,"rev-parse","HEAD")
    sqlite_consumer.generate(compiler,graph,work/"catalog_loan.h",SYMBOL,sqlite_consumer.SPANS)
    (work/"loan_ranges.h").write_bytes((sqlite_consumer.HERE/"loan_ranges.h").read_bytes())
    current_name = library_name("catalog-row")
    build(compiler,graph,dict(artifact="c_header",output="catalog_row.h"))
    build(compiler,graph,dict(artifact="dylib",output=current_name))
    previous = work/current_name
    previous_library = digest(previous)
    reader = work/"catalog-reader"
    run(["clang","-std=c17","-O3","-Wall","-Wextra","-Werror","-I",work,"-I",sqlite_include,
         sqlite_consumer.HERE/"sqlite_reader.c",previous,sqlite_library,
         f"-Wl,-rpath,{work}",f"-Wl,-rpath,{sqlite_library.parent}","-o",reader],check=True)
    reader_hash = digest(reader)

    lib = Library(sqlite_library)
    old,new = fixture.approved_feeds(inputs,work)
    before_db, after_db = work/"before.db", work/"after.db"
    fixture.init(before_db,old,lib)
    fixture.init(after_db,old,lib)
    fixture.invoke(catalog_update,after_db,old,new)
    cases = [(before_db,old),(after_db,new)]
    before = [observe_version(reader,db,side) for db,side in cases]

    plan,outcome,rejected = verify_candidate(compiler,graph,accepted,SYMBOL,current_name)
    current = work/("next-"+current_name)
    assert digest(current)==outcome["artifact"]["sha256"]
    assert digest(previous)==previous_library
    assert len(outcome["verified_requirements"])==4
    assert plan["internal_calls"]==1
    reply,review = call(compiler,graph,"review",dict(base_commit=accepted,section="prior_c_abi"))
    assert not reply["isError"] and not review["items"], review
    assert review["prior_c_abi"]["preserved"]==2 and review["prior_c_abi"]["added_symbols"]==1
    replacement = work/("replacement-"+current_name)
    copy2(current,replacement)
    replacement.replace(previous)
    assert digest(reader)==reader_hash
    after = [observe_version(reader,db,side) for db,side in cases]
    assert after==before
    check_exports(previous)
    return dict(approved_graph_commit=accepted,source_writer_commit=SQLITE_RESEARCH,
                client_sha256=reader_hash,old_library_sha256=previous_library,new_library_sha256=digest(previous),
                old_rows=before,new_rows=after,wrong_mapping=rejected,stale_guard="stale_snapshot",edited_refs=plan,
                verified_requirements=outcome["verified_requirements"],published_c_abi=review["prior_c_abi"])


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    for argument in ("compiler","work","sqlite_checkout","sqlite_include","sqlite_library","inputs","catalog_update"):
        parser.add_argument(argument,type=lambda path:Path(path).resolve())
    print(json.dumps(verify(**vars(parser.parse_args())),indent=2))
