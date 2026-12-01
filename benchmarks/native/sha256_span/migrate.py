"""Share SHA-256 span handling and verify previously published dependents."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from subprocess import run
import sys
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.native.sha256_buffer.construction import component as buffer_component
from benchmarks.native.sha256_buffer.verify import accepted, compile_client, digest, overlap, publish
from benchmarks.support import GraphEdits, ROOT


MODULE_NAME = "sha256"
SPAN_NAME = "sha256_absorb_span"


def module_pin(compiler, file):
    receipt = accepted(compiler,file,"overview",dict(view="module_pin",module=MODULE_NAME))
    return dict(snapshot=file.name,scope=receipt["scope"],sha256=receipt["sha256"])


def insertions(builder):
    return builder.requests[1:]


def export_span(compiler, source, path):
    copyfile(source,path)
    snapshot = json.loads(path.read_bytes())
    nodes = snapshot["nodes"]
    (identity, module), = ((int(i),n) for i,n in nodes.items() if n["kind"]=="module" and n["name"]==MODULE_NAME)
    (block_function,) = (int(i) for i,n in nodes.items() if n.get("name")=="sha256_absorb_block")
    state_type = nodes[str(block_function)]["returns"]
    a=GraphEdits(snapshot["revision"],snapshot["next_id"])
    n,read,b=a.node,a.read,a.binary

    def param(name,ty):
        return n("parameter",name=name,ty=ty)

    def size(value):
        return n("size",value=value)

    def block(*statements):
        return n("block",statements=list(statements))

    def let(name,ty,value):
        return n("let",name=name,ty=ty,value=value)

    initial = param("initial",state_type)
    span = param("span","byte_view")
    current = let("current",state_type,read(initial))
    extent = let("extent","size",n("view_len",view=read(span)))
    full = let("complete_blocks","size",b("size_shift_right",read(extent),size(6)))
    index = param("block_number","size")
    begin = let("block_offset","size",b("size_multiply",size(64),read(index)))
    end = b("size_add",read(begin),size(64))

    def absorb(lo,hi):
        view = n("view_slice",view=read(span),start=lo,end=hi)
        update = n("call",function=block_function,args=[read(current),view])
        return n("set",binding=current,value=update)

    full_scan = n("for_range",index=index,start=size(0),end=read(full),
                  body=block(begin,absorb(read(begin),end)))
    tail = let("tail_offset","size",b("size_multiply",size(64),read(full)))
    short = n("if",condition=b("size_less_than",read(tail),read(extent)),
              then_block=block(absorb(read(tail),read(extent))),else_block=block())
    function = n("function",name=SPAN_NAME,params=[initial,span],returns=state_type,
                 body=block(current,extent,full,full_scan,tail,short),result=read(current))
    replacement = dict(module,functions=[*module["functions"],function],exports=[*module["exports"],function])
    accepted(compiler,path,"apply",dict(revision=snapshot["revision"],
        edits=[*insertions(a),dict(op="replace",id=identity,node=replacement)]))
    expanded=json.loads(path.read_bytes())
    assert all(expanded["nodes"][old_identity]==node for old_identity,node in nodes.items()
               if old_identity!=str(identity))
    return module_pin(compiler,path), len(expanded["nodes"])-len(nodes)


def migration(compiler, graph, module, output, artifact):
    before=json.loads(graph.read_bytes())
    old=module_pin(compiler,graph.parent/"sha256.spg.json")
    copyfile(module,graph.with_name(module.name))
    update=dict(op="update_module",module=MODULE_NAME,**{
        "from":old,"to":module_pin(compiler,graph.with_name(module.name))})
    receipt=accepted(compiler,graph,"deliver",dict(
        revision=before["revision"],edits=[update],artifact=artifact,output=output))
    assert receipt["artifact"]["status"]=="published"
    assert receipt["changes"]["removed"]==[] and len(receipt["changes"]["updated"])==1
    after=json.loads(graph.read_bytes())
    for i,node in before["nodes"].items():
        if node.get("name")==MODULE_NAME and node["kind"]=="module":
            assert after["nodes"][i]["exports"][:-1]==node["exports"]
        else:
            assert after["nodes"][i]==node
    return dict(retained_cases=len(receipt["verified_requirements"]),
                existing_ids_preserved=len(before["nodes"]),
                added_nodes=len(receipt["changes"]["added"]),
                native_sha256=receipt["artifact"]["sha256"])


def fresh_buffer(compiler, root, module, pin):
    root.mkdir()
    specification=buffer_component(root/"old.component.json")
    data=json.loads(specification.read_bytes())
    nodes=data["nodes"]
    (helper_id, helper), = ((int(i),n) for i,n in nodes.items() if n.get("name")=="digest_span")
    (source,) = helper["params"]
    assert source==1 and nodes["1"]["ty"]=="byte_view"
    # The component constructed the pure helper first, then the separate C wrapper.
    for id_ in range(2,helper_id):
        del nodes[str(id_)]
    dep=data["dependencies"][0]
    dep["source"]=pin
    span=4007
    dep["bindings"][str(span)]=dict(kind="function",name=SPAN_NAME)
    nodes.update({
        "2":dict(kind="block",statements=[]),
        "3":dict(kind="call",function=4001,args=[]),
        "4":dict(kind="read",binding=source),
        "5":dict(kind="call",function=span,args=[3,4]),
        "6":dict(kind="call",function=4003,args=[5]),
        str(helper_id):dict(helper,body=2,result=6),
    })
    copyfile(module,root/module.name)
    derived=root/"span.component.json"
    derived.write_text(json.dumps(data,separators=(",",":"))+"\n")
    graph=root/"fresh.spg.json"
    receipt=accepted(compiler,graph,"deliver",dict(revision=0,
        edits=[dict(op="assemble_component",component=derived.name)],
        artifact="static_archive",output="new.a"))
    assert len(receipt["verified_requirements"])==13
    header=root/"current.h"
    accepted(compiler,graph,"build",dict(artifact="c_header",output=header.name))
    return header,root/"new.a",len(json.loads(specification.read_text())["nodes"])-len(nodes)


def phase_examples(compiler, path):
    snapshot=json.loads(path.read_bytes())
    functions={n["name"]:(int(i),n) for i,n in snapshot["nodes"].items() if n["kind"]=="function"}
    start=functions["sha256_start"][0]
    span=functions[SPAN_NAME][0]
    finish=functions["sha256_finish"][0]
    ready=functions["sha256_ready"][0]
    word=functions["sha256_word"][0]
    a=GraphEdits(snapshot["revision"],snapshot["next_id"])

    def invoke(function,*args):
        return a.node("call",function=function,args=list(args))

    def update(state,data):
        return invoke(span,state,a.node("byte_view_literal",bytes=list(data)))

    def status(state):
        return a.node("if_value",returns="i32",condition=invoke(ready,state),
                      when_true=a.integer(1),when_false=a.integer(0))

    chunk=bytes(range(64))
    tail=bytes(range(55))
    def sample(name, value, expected):
        function=a.function(name,[],value)
        a.node("requirement",statement=name,targets=[function],retained=True,expected_result=expected)
        return function

    functions=[
      sample("empty_keeps_input_open",invoke(word,invoke(finish,update(
                 update(invoke(start),b""),chunk)),a.integer(0)),
             int.from_bytes(sha256(chunk).digest()[:4],"big",signed=True)),
      sample("empty_keeps_digest_ready",invoke(word,update(invoke(finish,invoke(start)),b""),a.integer(0)),
             int.from_bytes(sha256(b"").digest()[:4],"big",signed=True)),
      sample("absorb_after_partial_is_rejected",status(invoke(finish,update(
                 update(invoke(start),tail),b"more"))),0),
      sample("full_empty_and_final_tail",invoke(word,invoke(finish,update(
             update(update(update(invoke(start),chunk),b""),tail),b"")),a.integer(0)),
             int.from_bytes(sha256(chunk+tail).digest()[:4],"big",signed=True)),
    ]
    a.node("module",name="span_phase_cases",functions=functions,exports=functions)
    accepted(compiler,path,"apply",dict(revision=snapshot["revision"],edits=insertions(a)))
    receipt=accepted(compiler,path,"verify",dict(strict=True))
    observed=receipt["function_checks"]
    assert len(observed)==4 and all(x["passed"] for x in observed)
    return len(observed)


def tar_reuse(compiler, root, study, archives, module, pin):
    run([sys.executable,"-m","benchmarks.files.tar_member_digests.construction",
         compiler,root/"reference"],cwd=study,check=True,capture_output=True,timeout=45)
    original=root/"reference"/"tar-digests"/"digests.component.json"
    old=root/"old"
    old.mkdir()
    publish_component(compiler,old/"program.spg.json",original)
    spec=json.loads(original.read_bytes())
    nodes=spec["nodes"]
    initial_count=len(nodes)
    (identity, helper), = ((int(i),n) for i,n in nodes.items() if n.get("name")=="absorb_tar_span")
    state,span=helper["params"]
    assert span==state+1
    for id_ in range(span+1,identity):
        del nodes[str(id_)]
    dependency=spec["dependencies"][0]
    dependency["source"]=pin
    dependency["bindings"]["4007"]=dict(kind="function",name=SPAN_NAME)
    nodes.update({
        str(span+1):dict(kind="block",statements=[]),
        str(span+2):dict(kind="read",binding=state),
        str(span+3):dict(kind="read",binding=span),
        str(span+4):dict(kind="call",function=4007,args=[span+2,span+3]),
        str(identity):dict(helper,body=span+1,result=span+4),
    })
    new=root/"new"
    new.mkdir()
    copyfile(module,new/module.name)
    component=new/"shared.component.json"
    component.write_text(json.dumps(spec,separators=(",",":"))+"\n")
    receipt=accepted(compiler,new/"program.spg.json","deliver",dict(
        revision=0,edits=[dict(op="assemble_component",component=component.name)],
        output="tar-digests"))
    assert len(receipt["verified_requirements"])==14
    manifests={}
    for archive in archives:
        outputs=[]
        for directory in (old,new):
            output=directory/"manifest.tsv"
            result=run([directory/"tar-digests",archive,output],capture_output=True,check=True,timeout=30)
            assert (result.stdout,result.stderr)==(b"",b"")
            outputs.append(output.read_bytes())
        assert outputs[0]==outputs[1]
        manifests[archive.name]=dict(rows=len(outputs[1].splitlines()),sha256=sha256(outputs[1]).hexdigest())
    return dict(local_nodes_removed=initial_count-len(nodes),retained_cases=14,manifests=manifests)


def verify(compiler, tar_study=None, archives=()):
    with TemporaryDirectory(prefix="mizume-sha-span-module-") as folder:
        root=Path(folder).resolve()
        module=root/"span.spg.json"
        pin, shared_nodes=export_span(compiler,ROOT/"stdlib/sha256.spg.json",module)
        applications={}
        for name, file in (("sha256-file","digest.component.json"),("sha256-export","export.component.json")):
            project=root/name
            project.mkdir()
            graph=project/"file.spg.json"
            publish_component(compiler,graph,ROOT/"apps"/name/file)
            previous=digest(project/name)
            evidence=migration(compiler,graph,module,"updated","executable")
            assert evidence["native_sha256"]==previous
            applications[name]=evidence
        graph, old_header, old_archive=publish(compiler,root/"original")
        evidence=migration(compiler,graph,module,"caps-library.a","static_archive")
        assert evidence["native_sha256"]==digest(old_archive)
        new_header,new_archive,saved_nodes=fresh_buffer(compiler,root/"reuse",module,pin)
        assert new_header.read_bytes()==old_header.read_bytes()
        assert digest(new_archive)==digest(old_archive)
        (new_header.parent/"mizume_sha256.h").write_bytes(new_header.read_bytes())
        client=compile_client(root/"client",new_header,new_archive)
        check=overlap(client)
        fixture=root/"phase.spg.json"
        copyfile(module,fixture)
        phases=phase_examples(compiler,fixture)
        report = dict(compiler_sha256=digest(compiler),stdlib_pin=pin["sha256"],
                    shared_nodes=shared_nodes,consumer_nodes_removed=saved_nodes,old_file_apps=applications,
                    old_c_library=evidence,new_client_cases=check,new_phase_cases=phases,
                    c_header_sha256=digest(new_header),new_archive_sha256=digest(new_archive))
        if tar_study:
            report["tar_reuse"]=tar_reuse(compiler,root,tar_study,archives,module,pin)
        return report


if __name__=="__main__":
    parser=ArgumentParser(description=__doc__)
    parser.add_argument("compiler",type=Path)
    parser.add_argument("--tar-study",type=Path)
    parser.add_argument("--archive",action="append",type=Path,default=[])
    args=parser.parse_args()
    if bool(args.tar_study)!=bool(args.archive):
        parser.error("--tar-study and at least one --archive are used together")
    print(json.dumps(verify(args.compiler.resolve(),args.tar_study,
                            [path.resolve() for path in args.archive]),indent=2))
