"""Run two verified scans in one process and hold both indexes in bounded storage."""
from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.files.components import publish_component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.files.verified_release_cli.collect import SLOT_BYTES, collect_into_caller
from benchmarks.files.verified_release_cli.manifest import with_approved_manifest
from benchmarks.files.verified_release_cli.scan import use_gzip_resource
from benchmarks.support import GraphEdits

HELP = "Usage: approved-tar-pair OLD_SUMS OLD_PIN OLD_NAME OLD_GZIP NEW_SUMS NEW_PIN NEW_NAME NEW_GZIP OUTPUT\n"


def pair(source):
    nodes=source["nodes"]
    first_id=max(map(int,nodes))+1
    edits=GraphEdits(next_id=first_id)
    n,read,i32,b=edits.node,edits.read,edits.integer,edits.binary

    def size(value):
        return n("size",value=value)

    def block(*statements):
        return n("block",statements=list(statements))

    entry=nodes[str(source["entry"])]
    *old_args,destination=entry["params"]
    new_args=[n("parameter",name="new_"+nodes[str(id)]["name"],ty=nodes[str(id)]["ty"]) for id in old_args]
    entry["params"]=[*old_args,*new_args,destination]
    entry["name"]="compare_approved_tar_sources"
    command=next(node for node in nodes.values() if node["kind"]=="command_line")
    command["help"]=HELP
    body=nodes[str(entry["body"])]["statements"]
    indices,reserve,old_result,code,final=body
    left_call=nodes[str(nodes[str(old_result)]["value"])]
    shape=nodes[str(old_result)]["ty"]
    status_field,length_field=nodes[str(shape["record"])]["fields"]
    nodes[str(nodes[str(reserve)]["count"])]["value"]=2*SLOT_BYTES
    right_call=n("call",function=left_call["function"],args=[
        *(read(arg) for arg in new_args),n("buffer_view",buffer=indices,writable=True),size(SLOT_BYTES)])
    new_result=n("let",name="new_archive",ty=shape,value=right_call)
    assign=n("set",binding=code,value=n("record_get",value=read(new_result),field=status_field))
    ready=b("equal",read(code),i32(0))
    report=n("byte_buffer",name="pair_report")
    provenance=[]
    for result in (old_result,new_result):
        provenance += [n("append_size",buffer=report,value=n("record_get",value=read(result),field=length_field)),
                       n("append_text",buffer=report,text="\n")]
    save=n("save_bytes",buffer=report,path=read(destination))
    compare=n("if",condition=ready,then_block=block(report,*provenance,save),else_block=block())
    previous=nodes[str(final)]
    old_check=nodes[str(previous["condition"])]
    precise,previous_save=nodes[str(previous["then_block"])]["statements"]
    previous_len=nodes[str(precise)]["length"]
    previous_path=nodes[str(previous_save)]["path"]
    for obsolete in (previous["condition"],old_check["left"],old_check["right"],
                     previous["then_block"],previous["else_block"],precise,previous_save,
                     previous_len,nodes[str(previous_len)]["value"],previous_path):
        del nodes[str(obsolete)]
    nodes[str(final)]=dict(kind="if",condition=b("equal",read(code),i32(0)),
                          then_block=block(new_result,assign,compare),else_block=block())
    known=next(node for node in nodes.values() if node["kind"]=="requirement" and node.get("exit_code")==0)
    pin=next(node for node in nodes.values() if node.get("file_read_limits"))
    restore=dict(zip(old_args,new_args,strict=True))
    pin["file_read_limits"] += [dict(budget,parameter=restore[budget["parameter"]]) for budget in pin["file_read_limits"]]
    pin["statement"]="Bound each input separately and publish only after both archive resources have closed."
    for key,node in list(nodes.items()):
        if node["kind"]=="requirement" and node.get("exit_code") is not None:
            del nodes[key]
    *args,dest=known["argv"]
    files=known["files"]["setup"]
    rendered=known["files"]["expect"][dest]
    width=len(rendered.encode() if isinstance(rendered,str) else rendered)
    n("requirement",statement="Reuse one scanner and observe two complete indexes.",retained=True,
      targets=[source["entry"]],exit_code=0,argv=[*args,*args,dest],
      files=dict(setup=files,expect={dest:f"{width}\n{width}\n"}),streams=dict(stdout="",stderr=""))
    wrong=list(args); wrong[1]="0"*64
    n("requirement",statement="A late second-side rejection preserves the previous report.",retained=True,
      targets=[source["entry"]],exit_code=65,argv=[*args,*wrong,dest],
      files=dict(setup=files,expect={dest:files[dest]}),
      streams=dict(stdout="",stderr='{"error":"manifest_approval_mismatch"}\n'))
    for id,request in enumerate(edits.requests[1:],first_id):
        nodes[str(id)]=request["node"]
    return source


def publish(compiler,workspace,archive_pin):
    component=materialize(compiler,workspace/"derived")
    prepared=with_approved_manifest(use_gzip_resource(component,archive_pin))
    filename=workspace/"components"/"approved-tar-pair"/"pair.component.json"
    filename.parent.mkdir(parents=True,exist_ok=True)
    filename.write_text(json.dumps(pair(collect_into_caller(prepared)),indent=2)+"\n")
    return publish_component(compiler,workspace/"paired.spg.json",filename)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=lambda arg:Path(arg).resolve())
    p.add_argument("directory",type=lambda arg:Path(arg).resolve())
    p.add_argument("archive_pin")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler,args.directory,args.archive_pin),indent=2))
