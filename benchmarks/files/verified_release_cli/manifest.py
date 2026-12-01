"""Select an attachment from the exact SHA256SUMS bytes checked by the entry."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.files.components import publish_component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.files.verified_release_cli.scan import use_gzip_resource
from benchmarks.support import GraphEdits

MANIFEST_LIMIT = 65536
FIXTURE_NAME = "fixture.tar.gz"
HELP = "Usage: approved-tar-contents MANIFEST MANIFEST_SHA256 NAME INPUT OUTPUT\n"


def with_approved_manifest(source):
    nodes = source["nodes"]
    first_id = max(map(int, nodes)) + 1
    edits = GraphEdits(next_id=first_id)
    n, i32, b, read = edits.node, edits.integer, edits.binary, edits.read

    def block(*statements):
        return n("block", statements=list(statements))

    def size(value):
        return n("size", value=value)

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def assign(binding, value):
        return n("set", binding=binding, value=value)

    def call(fn, *args):
        return n("call", function=fn, args=list(args))

    def branch(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def choose(ty, condition, yes, no):
        return n("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def equals(a, z):
        return b("equal", a, z)

    def literal(value):
        return n("byte_view_literal", bytes=list(value))

    def length(view):
        return n("view_len", view=view)

    def found(view, start, ranges):
        return n("view_find", view=view, start=start, ranges=ranges)

    def slice_view(view, start, end):
        return n("view_slice", view=view, start=start, end=end)

    def get_byte(view, index):
        return n("view_byte", view=view, index=size(index))

    def view_eq(left, right):
        return n("view_equal", left=left, right=right)

    def logical_not(value):
        return choose("bool", value, n("bool", value=False), n("bool", value=True))

    def diagnostic(message):
        buffer = n("byte_buffer", name="manifest_diagnostic")
        return [assign(80, i32(65)), buffer,
                n("append_text", buffer=buffer,text=json.dumps({"error":message},separators=(",",":"))+"\n"),
                n("write_stream", buffer=buffer,stream="stderr")]

    name = param("asset_basename", "byte_view")
    allowed = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"
    denied = [i for i in range(256) if i not in allowed]
    # Maximal sorted ranges of byte values outside the basename alphabet.
    deny_ranges = []
    for byte in denied:
        if deny_ranges and deny_ranges[-1][1] + 1 == byte:
            deny_ranges[-1][1] = byte
        else:
            deny_ranges.append([byte, byte])
    nonempty = b("size_less_than", size(0), length(read(name)))
    within = b("size_less_than", length(read(name)), size(256))
    valid_bytes = b("size_equal", found(read(name),size(0),deny_ranges),length(read(name)))
    dots = b("or",view_eq(read(name),literal(b".")),view_eq(read(name),literal(b"..")))
    valid_name = n("function", name="valid_manifest_asset_name", params=[name], body=block(), returns="bool",
                   result=b("and",b("and",nonempty,within),b("and",valid_bytes,logical_not(dots))))

    manifest_data = param("manifest_bytes", "byte_view")
    key = param("requested_asset", "byte_view")
    status_field = n("record_field", name="status",ty="i32")
    offset_field = n("record_field", name="digest_offset",ty="size")
    result_record = n("record_type", name="ManifestEntry",fields=[status_field,offset_field])
    result_ty = {"record":result_record}
    row_start = let("row_start","size",size(0))
    selected = let("selected_at","size",size(0))
    status = let("selection_status","i32",i32(0))
    row_end = let("row_end","size",found(read(manifest_data),read(row_start),[[10,10]]))
    row = let("manifest_row","byte_view",slice_view(read(manifest_data),read(row_start),read(row_end)))
    row_name = let("row_asset_name","byte_view",slice_view(read(row),size(66),length(read(row))))
    digest = slice_view(read(row),size(0),size(64))
    hex_check = b("size_equal",found(digest,size(0),[[0,47],[58,64],[71,96],[103,255]]),size(64))
    first_space = equals(get_byte(read(row),64),i32(32))
    mode = let("checksum_mode","i32",get_byte(read(row),65))
    valid_mode = b("or",equals(read(mode),i32(32)),equals(read(mode),i32(42)))
    valid_row = b("and",b("and",first_space,valid_mode),b("and",hex_check,call(valid_name,read(row_name))))
    # Keep reading after finding a target to check all later syntax.
    duplicate = branch(equals(read(status),i32(0)),[assign(selected,read(row_start)),assign(status,i32(1))],
                       [assign(status,i32(3))])
    matches = branch(view_eq(read(key),read(row_name)),[duplicate])
    valid = branch(valid_row,[matches],[assign(status,i32(2))])
    parse = branch(b("size_less_than",size(66),length(read(row))),[row_name,mode,valid],[assign(status,i32(2))])
    next_start = choose("size",b("size_less_than",read(row_end),length(read(manifest_data))),
                        b("size_add",read(row_end),size(1)),read(row_end))
    unfinished = b("and",b("size_less_than",read(row_start),length(read(manifest_data))),
                   logical_not(equals(read(status),i32(2))))
    scan = n("while",condition=unfinished,body=block(row_end,row,parse,assign(row_start,next_start)))
    result = n("record_value",record=result_record,fields=[dict(field=status_field,value=read(status)),
                                                            dict(field=offset_field,value=read(selected))])
    select = n("function",name="select_approved_manifest_entry",params=[manifest_data,key],
               body=block(row_start,selected,status,scan),returns=result_ty,result=result)

    entry = nodes[str(source["entry"])]
    old_expected, payload, output = entry["params"]
    manifest_path = param("checksum_manifest", "path")
    approval = param("manifest_sha256", "byte_view")
    requested = param("asset_name", "byte_view")
    entry["params"] = [manifest_path, approval, requested, payload, output]
    entry["name"] = "approved_tar_content_manifest"
    cli = next(node for node in nodes.values() if node["kind"]=="command_line")
    cli["help"] = HELP
    hashed = next(int(k) for k,v in nodes.items() if v.get("name")=="matches_approved_sha256")
    original = nodes[str(entry["body"])]["statements"]
    status_var,*scan_archive = original
    assert status_var == 80
    data = n("byte_buffer",name="approved_manifest_bytes",source=read(manifest_path))
    selection = let("chosen_attachment",result_ty,call(select,n("buffer_view",buffer=data),read(requested)))
    kind = let("chosen_status","i32",n("record_get",value=read(selection),field=status_field))
    offset = let("chosen_offset","size",n("record_get",value=read(selection),field=offset_field))
    del nodes[str(old_expected)]
    (expected_use,) = (key for key,node in nodes.items()
                       if node["kind"]=="read" and node.get("binding")==old_expected)
    nodes[expected_use] = dict(kind="view_slice",view=n("buffer_view",buffer=data),
                               start=read(offset),end=b("size_add",read(offset),size(64)))
    missing = branch(equals(read(kind),i32(0)),diagnostic("manifest_name_not_found"),diagnostic("manifest_name_duplicate"))
    invalid = branch(equals(read(kind),i32(2)),diagnostic("invalid_sha256_manifest"),[missing])
    selected_ok = branch(equals(read(kind),i32(1)),[offset,*scan_archive],[invalid])
    manifest_ok = branch(call(hashed,n("buffer_view",buffer=data),read(approval)),
                         [selection,kind,selected_ok],diagnostic("manifest_approval_mismatch"))
    original[:] = [status_var,branch(call(valid_name,read(requested)),[data,manifest_ok],diagnostic("invalid_manifest_name"))]

    policy = next(node for node in nodes.values() if "file_read_limits" in node)
    policy["file_read_limits"].append(dict(parameter=manifest_path,scope="per_invocation",max_bytes=MANIFEST_LIMIT))
    for node in nodes.values():
        if node["kind"]!="requirement" or node.get("exit_code") is None:
            continue
        pinned,payload_arg,out_arg = node["argv"]
        manifest = f"{pinned}  {FIXTURE_NAME}\n"
        node["argv"] = ["sums",sha256(manifest.encode()).hexdigest(),FIXTURE_NAME,payload_arg,out_arg]
        node["files"]["setup"]["sums"] = manifest

    with_name = "0" * 64 + f"  {FIXTURE_NAME}\n"
    for error, manifest, pin in (
        ("manifest_approval_mismatch", with_name, "0" * 64),
        ("invalid_sha256_manifest", with_name+"invalid later row\n", None),
        ("manifest_name_duplicate", with_name*2, None),
        ("manifest_name_not_found", "0" * 64 + "  other\n", None),
    ):
        n("requirement",statement="Reject before opening the nonexistent payload: " + error,retained=True,
          targets=[source["entry"]],exit_code=65,
          argv=["sums",pin or sha256(manifest.encode()).hexdigest(),FIXTURE_NAME,"missing","prior"],
          files={"setup":{"sums":manifest,"prior":"old"},"expect":{"prior":"old"}},
          streams={"stdout":"","stderr":json.dumps({"error":error},separators=(",",":"))+"\n"})
    for identifier, request in enumerate(edits.requests[1:],first_id):
        nodes[str(identifier)] = request["node"]
    return source


def publish(compiler, workspace, archive_pin):
    component = materialize(compiler,workspace/"derived")
    filename = workspace/"components"/"approved-tar-contents"/"approved.component.json"
    filename.parent.mkdir(parents=True,exist_ok=True)
    filename.write_text(json.dumps(with_approved_manifest(use_gzip_resource(component,archive_pin)),indent=2)+"\n")
    return publish_component(compiler,workspace/"approved.spg.json",filename)


if __name__ == "__main__":
    p=ArgumentParser(description=__doc__)
    p.add_argument("compiler",type=lambda arg:Path(arg).resolve())
    p.add_argument("directory",type=lambda arg:Path(arg).resolve())
    p.add_argument("archive_pin")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler,args.directory,args.archive_pin),indent=2))
