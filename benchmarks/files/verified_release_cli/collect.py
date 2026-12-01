"""Keep the archive scanner reusable without exposing its temporary file."""
from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.files.components import publish_component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.files.verified_release_cli.manifest import with_approved_manifest
from benchmarks.files.verified_release_cli.scan import use_gzip_resource
from benchmarks.support import GraphEdits

# 8192 rows times the maximum 340 bytes (256-byte path, numeric fields,
# delimiters, SHA-256) plus the bounded optional commit line.
SLOT_BYTES = 2_786_064
DIGEST_BYTES = 64


def collect_into_caller(source, *, include_checksum=False):
    nodes = source["nodes"]
    first_id = max(map(int,nodes))+1
    edits = GraphEdits(next_id=first_id)
    n, read, i32, b = edits.node, edits.read, edits.integer, edits.binary

    def block(*statements):
        return n("block",statements=list(statements))

    def size(value):
        return n("size",value=value)

    def let(name, ty, value):
        return n("let",name=name,ty=ty,value=value)

    def param(name, ty):
        return n("parameter",name=name,ty=ty)

    def set_value(binding,value):
        return n("set",binding=binding,value=value)

    scan_id = source["entry"]
    scan = nodes[str(scan_id)]
    *input_args, output = scan["params"]
    original_args = [nodes[str(id)] for id in scan["params"]]
    nodes[str(output)] = dict(kind="parameter",name="owned_index_output",ty="byte_output")
    slot = param("output_offset","size")
    scan["params"].append(slot)
    width = let("stored_report_bytes","size",size(0))
    nodes[str(scan["body"])]["statements"].insert(0,width)
    (save_id,save), = ((key,node) for key,node in nodes.items() if node["kind"]=="save_bytes")
    owner = save["buffer"]
    del nodes[str(save["path"])]
    checksum_size = DIGEST_BYTES if include_checksum else 0
    measured = let("archive_list_bytes", "size", n("view_len", view=n("buffer_view", buffer=owner)))
    address = b("size_add", read(slot), size(checksum_size))
    to_output = n("view_copy", source=n("buffer_view", buffer=owner), output=read(output), offset=address)
    if include_checksum:
        chosen = next(int(id) for id, node in nodes.items() if node.get("name") == "chosen_offset")
        manifest = next(int(id) for id, node in nodes.items() if node.get("name") == "approved_manifest_bytes")
        expected = n("view_slice", view=n("buffer_view", buffer=manifest), start=read(chosen),
                     end=b("size_add", read(chosen), size(DIGEST_BYTES)))
        checksum = n("view_copy", source=expected, output=read(output), offset=read(slot))
        to_output = b("and", checksum, to_output)
    failed = block(set_value(80, i32(65)))
    if_good = block(set_value(width, read(measured)))
    copy = n("if", condition=to_output, then_block=if_good, else_block=failed)
    oversized = b("size_less_than", size(SLOT_BYTES - checksum_size), read(measured))
    fit = n("if", condition=oversized, then_block=block(set_value(80, i32(65))), else_block=block(copy))
    assert owner == 87
    for owner_block in nodes.values():
        if owner_block["kind"] == "block" and int(save_id) in owner_block["statements"]:
            statements = owner_block["statements"]
            index = statements.index(int(save_id))
            statements[index:index+1] = [measured, fit]
            break
    else:
        raise AssertionError("save is detached")
    del nodes[save_id]
    status_field = n("record_field",name="status",ty="i32")
    width_field = n("record_field",name="bytes",ty="size")
    descriptor = n("record_type",name="CollectedArchive",fields=[status_field,width_field])
    shape = {"record":descriptor}
    scan["returns"] = shape
    scan["result"] = n("record_value",record=descriptor,fields=[
        dict(field=status_field,value=scan["result"]), dict(field=width_field,value=read(width)),
    ])
    scan["name"] = "collect_approved_tar_manifest"

    if include_checksum:
        for id, request in enumerate(edits.requests[1:], first_id):
            nodes[str(id)] = request["node"]
        return source

    # Keep the original scanner CLI as a thin check of the reusable function.
    wrapper_args = [param(node["name"],node["ty"]) for node in original_args]
    report = n("byte_buffer",name="collected_report")
    reserve = n("append_repeated_byte",buffer=report,value=i32(0),count=i32(SLOT_BYTES))
    result = let("collected",shape,n("call",function=scan_id,args=[
        *(read(id) for id in wrapper_args[:-1]),n("buffer_view",buffer=report,writable=True),size(0),
    ]))
    code = let("exit_status","i32",n("record_get",value=read(result),field=status_field))
    ready = b("equal",read(code),i32(0))
    exact = n("truncate_bytes",buffer=report,length=n("record_get",value=read(result),field=width_field))
    save_file = n("save_bytes",buffer=report,path=read(wrapper_args[-1]))
    finalize = n("if",condition=ready,then_block=block(exact,save_file),else_block=block())
    cli_id = n("function",name="read_approved_tar_contents",params=wrapper_args,
               body=block(report,reserve,result,code,finalize),returns="i32",result=read(code))
    declaration = next(node for node in nodes.values() if node["kind"]=="command_line")
    declaration["entry"] = cli_id
    remap = dict(zip(input_args,wrapper_args,strict=False))
    for requirement in (node for node in nodes.values() if node["kind"]=="requirement"):
        assert requirement["targets"] == [scan_id]
        requirement["targets"] = [cli_id]
        for budget in requirement.get("file_read_limits",[]):
            budget["parameter"] = remap[budget["parameter"]]
    for id,request in enumerate(edits.requests[1:],first_id):
        nodes[str(id)] = request["node"]
    source["entry"] = cli_id
    return source


def publish(compiler, workspace, archive_pin):
    component=materialize(compiler,workspace/"derived")
    prepared=with_approved_manifest(use_gzip_resource(component,archive_pin))
    filename=workspace/"components"/"approved-tar-contents"/"collect.component.json"
    filename.parent.mkdir(parents=True,exist_ok=True)
    filename.write_text(json.dumps(collect_into_caller(prepared),indent=2)+"\n")
    return publish_component(compiler,workspace/"collect.spg.json",filename)


if __name__=="__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=lambda arg:Path(arg).resolve())
    p.add_argument("directory",type=lambda arg:Path(arg).resolve())
    p.add_argument("archive_pin")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler,args.directory,args.archive_pin),indent=2))
