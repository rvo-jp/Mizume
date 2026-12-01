"""Publish a bounded native CLI that compares two approved source attachments."""

from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.files.components import publish_component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.files.verified_release_cli.collect import SLOT_BYTES, collect_into_caller
from benchmarks.files.verified_release_cli.compare_reference import compare, controlled_pair
from benchmarks.files.verified_release_cli.diff_index import BAD_LIST, DUPLICATE, REPORT_LIMIT, compare_function
from benchmarks.files.verified_release_cli.manifest import with_approved_manifest
from benchmarks.files.verified_release_cli.scan import use_gzip_resource
from benchmarks.support import GraphEdits

HELP = "Usage: release-diff OLD_SUMS OLD_PIN OLD_NAME OLD_GZIP NEW_SUMS NEW_PIN NEW_NAME NEW_GZIP REPORT\n"


def expected_report(old, new):
    lines=["release-diff\t1"]
    for role, side in (("old",old),("new",new)):
        lines.append("\t".join((role,side.name,side.manifest_sha256,side.payload_sha256)))
    lines.extend("\t".join(row) for row in compare(old,new))
    return "\n".join(lines)+"\n"


def difference_component(source):
    source=collect_into_caller(source,include_checksum=True)
    nodes=source["nodes"]
    scan_id=source["entry"]
    scan=nodes[str(scan_id)]
    first_id=max(map(int,nodes))+1
    edits=GraphEdits(next_id=first_id)
    n,r,i,b=edits.node,edits.read,edits.integer,edits.binary

    def block(*statements):
        return n("block",statements=list(statements))

    def branch(condition,yes,no=()):
        return n("if",condition=condition,then_block=block(*yes),else_block=block(*no))

    def let(name, ty, value):
        return n("let",name=name,ty=ty,value=value)

    def size(value):
        return n("size",value=value)

    def call(function,*args):
        return n("call",function=function,args=list(args))

    def get(value,field):
        return n("record_get",value=r(value),field=field)

    def set_code(value):
        return n("set",binding=code,value=value)

    def arglist(side):
        return [n("parameter",name=side+"_"+nodes[str(id)]["name"],ty=nodes[str(id)]["ty"])
                for id in scan["params"][:-2]]

    def ready():
        return b("equal",r(code),i(0))

    old,new=arglist("old"),arglist("new")
    dest=n("parameter",name="report",ty="path")
    scan_shape=scan["returns"]
    scan_status,scan_length=nodes[str(scan_shape["record"])]["fields"]
    code=let("output_status","i32",i(0))
    archive_lists=n("byte_buffer",name="collected_archive_lists")
    allocate_lists=n("append_repeated_byte",buffer=archive_lists,value=i(0),count=i(2*SLOT_BYTES))
    comparisons,shape,status_field,width_field=compare_function(edits)
    old_result=let("old_archive",scan_shape,call(scan_id,*(r(id) for id in old),
                  n("buffer_view",buffer=archive_lists,writable=True),size(0)))
    new_result=let("new_archive",scan_shape,call(scan_id,*(r(id) for id in new),
                  n("buffer_view",buffer=archive_lists,writable=True),size(SLOT_BYTES)))
    report=n("byte_buffer",name="release_report")
    allocate_report=n("append_repeated_byte",buffer=report,value=i(0),count=i(REPORT_LIMIT))
    request=call(comparisons,n("buffer_view",buffer=archive_lists),get(old_result,scan_length),get(new_result,scan_length),
                 r(old[2]),r(new[2]),r(old[1]),r(new[1]),n("buffer_view",buffer=report,writable=True))
    change=let("change_report",{"record":shape},request)
    status=let("difference_status","i32",get(change,status_field))
    truncate=n("truncate_bytes",buffer=report,length=get(change,width_field))
    save=n("save_bytes",buffer=report,path=r(dest))

    def error(label):
        diagnostic=n("byte_buffer",name="error_output")
        message=n("append_text",buffer=diagnostic,text=json.dumps({"error":label},separators=(",",":"))+"\n")
        return [diagnostic,message,n("write_stream",buffer=diagnostic,stream="stderr")]

    failed=branch(b("equal",r(status),i(DUPLICATE)),error("duplicate_archive_path"),[
        branch(b("equal",r(status),i(BAD_LIST)),error("invalid_archive_list"),error("report_limit_exceeded"))])
    finish=branch(b("equal",r(status),i(0)),[truncate,save],[set_code(i(65)),failed])
    diff=[report,allocate_report,change,status,finish]
    body=block(code,archive_lists,allocate_lists,old_result,set_code(get(old_result,scan_status)),
               branch(ready(),[new_result,set_code(get(new_result,scan_status)),branch(ready(),diff)]))
    entry=n("function",name="release_diff",params=[*old,*new,dest],returns="i32",body=body,result=r(code))
    command=next(node for node in nodes.values() if node["kind"]=="command_line")
    command.update(entry=entry,help=HELP)
    previous=next(node for node in nodes.values() if node.get("file_read_limits"))
    policy=[]
    for args in (old,new):
        mapping=dict(zip(scan["params"][:-2],args,strict=True))
        policy += [dict(limit,parameter=mapping[limit["parameter"]]) for limit in previous["file_read_limits"]]
    for key,node in list(nodes.items()):
        if node["kind"]=="requirement":
            del nodes[key]
    n("requirement",statement="Apply each approved manifest and compressed input's own bound.",
      targets=[entry],retained=True,file_read_limits=policy)

    def observation(title, before, after, *, output=None, code=0, error=None, second_pin=None, wrong_second_payload=False):
        fixture={"earlier.sums":before.manifest.read_text(),"later.sums":after.manifest.read_text(),
                 "prior":"previous report\n","earlier.gz":list(before.gzip.read_bytes()),"later.gz":list(after.gzip.read_bytes())}
        details=["earlier.sums",before.manifest_sha256,before.name,"earlier.gz",
                 "later.sums",second_pin or after.manifest_sha256,after.name,
                 "earlier.gz" if wrong_second_payload else "later.gz","prior"]
        n("requirement",statement=title,targets=[entry],retained=True,exit_code=code,argv=details,
          files=dict(setup=fixture,expect={"prior":output if output is not None else fixture["prior"]}),
          streams=dict(stdout="",stderr=json.dumps({"error":error},separators=(",",":"))+"\n" if error else ""))

    with TemporaryDirectory(prefix="mizume-diff-retained-") as folder:
        earlier,later,duplicate=controlled_pair(Path(folder))
        observation("Compare shuffled inputs and distinguish each regular-file change.",earlier,later,output=expected_report(earlier,later))
        observation("Keep the output when the new manifest was not approved.",earlier,later,code=65,
                    error="manifest_approval_mismatch",second_pin="0"*64)
        observation("Keep the output when the new gzip is a different valid release.",earlier,later,code=65,
                    error="sha256_mismatch",wrong_second_payload=True)
        observation("Reject duplicates after both archives have been scanned.",earlier,duplicate,code=65,error="duplicate_archive_path")
    n("requirement",statement="Describe the two approved inputs.",targets=[entry],retained=True,exit_code=0,
      argv=["--help"],streams=dict(stdout=HELP,stderr=""))
    for id,request in enumerate(edits.requests[1:],first_id):
        nodes[str(id)]=request["node"]
    source["entry"]=entry
    return source


def publish(compiler,workspace,archive_pin):
    component=materialize(compiler,workspace/"derived")
    prepared=with_approved_manifest(use_gzip_resource(component,archive_pin))
    filename=workspace/"components"/"release-diff"/"diff.component.json"
    filename.parent.mkdir(parents=True,exist_ok=True)
    filename.write_text(json.dumps(difference_component(prepared),indent=2)+"\n")
    return publish_component(compiler,workspace/"release-diff.spg.json",filename)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=lambda arg:Path(arg).resolve())
    p.add_argument("directory",type=lambda arg:Path(arg).resolve())
    p.add_argument("archive_pin")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler,args.directory,args.archive_pin),indent=2))
