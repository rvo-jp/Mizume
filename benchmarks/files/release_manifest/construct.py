"""Derive a manifest-selected publisher from the existing checksum-copy component."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.support import GraphEdits, ROOT


SOURCE = ROOT / "apps/sha256-export/export.component.json"
HELP = "Usage: release-export MANIFEST NAME INPUT OUTPUT\n"
MANIFEST_LIMIT = 65536
LINE_LIMIT = 321
NAME = "release.tar.gz"

UNSELECTED = 0
SELECTED = 1
INVALID_ROW = 2
DUPLICATE = 3


def component(output):
    spec = json.loads(SOURCE.read_bytes())
    nodes = spec["nodes"]
    old_entry = spec["entry"]
    assert nodes[str(old_entry)]["name"] == "sha256_export"
    (cli_id, cli), = ((i,n) for i,n in nodes.items() if n["kind"] == "command_line")
    (policy,) = (node for node in nodes.values() if node.get("publish_output_on_success"))
    assert cli["parsers"] == [{"parameter":201,"function":133,"success":49}]
    first_id = max(map(int, nodes)) + 1
    a = GraphEdits(next_id=first_id)
    n, read, i32, binary = a.node, a.read, a.integer, a.binary

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def size(value):
        return n("size", value=value)

    def invoke(function, *args):
        return n("call", function=function, args=list(args))

    def choose(ty, condition, yes, no):
        return n("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def field(value, field):
        return n("record_get", value=value, field=field)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def record(identity):
        return {"record":identity}

    def block(*statements):
        return n("block", statements=list(statements))

    def view_size(binding):
        return n("view_len", view=read(binding))

    def view_slice(binding, begin, end):
        return n("view_slice", view=read(binding), start=size(begin), end=end)

    def equal_view(left, right):
        return n("view_equal", left=left, right=right)

    def literal(data):
        return n("byte_view_literal", bytes=list(data))

    def member(record_id, values, previous=None):
        fields = [dict(field=f,value=v) for f,v in values]
        if previous is None:
            return n("record_value", record=record_id, fields=fields)
        return n("record_update", record=record_id, base=read(previous), fields=fields)

    def report(error):
        buffer = n("byte_buffer", name="message")
        text = n("append_text", buffer=buffer, text=json.dumps(dict(error=error),separators=(",",":"))+"\n")
        output = n("write_stream", buffer=buffer, stream="stderr")
        return n("function", name="report_"+error, params=[], returns="i32",
                 body=block(buffer,text,output), result=i32(65))

    expected_type = record(12)
    status_field = n("record_field", name="selection", ty="i32")
    digest_field = n("record_field", name="digest", ty=expected_type)
    state_record = n("record_type", name="ManifestSelection", fields=[status_field,digest_field])
    state_type = record(state_record)

    candidate = param("asset_name", "byte_view")
    name_ok = param("name_octets_valid", "bool")
    octet = param("name_octet", "i32")
    allowed = [int(c in b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
               for c in range(128)]
    octet_ok = n("i32_table", index=read(octet), values=allowed, default=0)
    letters_ok = n("fold_view", view=read(candidate), initial=n("bool", value=True),
                   state=name_ok, byte=octet,
                   update=binary("and", read(name_ok), binary("equal", octet_ok, i32(1))))
    nonempty = binary("size_less_than", size(0), view_size(candidate))
    within = binary("size_less_than", view_size(candidate), size(256))
    dot = equal_view(read(candidate), literal(b"."))
    parent = equal_view(read(candidate), literal(b".."))
    reserved = binary("or", dot, parent)
    name_form = choose("bool",reserved,n("bool",value=False),binary("and",nonempty,within))
    validate = n("function", name="valid_asset_name", params=[candidate], returns="bool",
                 body=block(), result=choose("bool",name_form,letters_ok,n("bool",value=False)))

    previous = param("previous_selection",state_type)
    line = param("manifest_row","byte_view")
    key = param("requested_name","byte_view")
    key_part = let("row_name","byte_view",view_slice(line,66,view_size(line)))
    first_separator = n("view_byte", view=read(line), index=size(64))
    style = let("row_mode","i32",n("view_byte",view=read(line),index=size(65)))
    space = binary("equal", first_separator, i32(32))
    allowed_style = binary("or", binary("equal",read(style),i32(32)),
                           binary("equal",read(style),i32(42)))
    row_format = binary("and", binary("and", space, allowed_style), invoke(validate,read(key_part)))
    parsed = invoke(133,view_slice(line,0,size(64)))
    digest = param("parsed_digest",expected_type)
    good = member(state_record, [(status_field,i32(SELECTED)),(digest_field,read(digest))], previous)
    duplicate = member(state_record, [(status_field,i32(DUPLICATE))], previous)
    invalid = member(state_record, [(status_field,i32(INVALID_ROW))], previous)
    first = binary("equal",field(read(previous),status_field),i32(UNSELECTED))
    matching = equal_view(read(key_part),read(key))
    select = choose(state_type, matching, choose(state_type,first,good,duplicate),read(previous))
    merge = n("match_sum", sum=51, value=parsed, returns=state_type,
              arms=[dict(variant=49,binding=digest,result=select),dict(variant=50,result=invalid)])
    abandoned = binary("equal", field(read(previous),status_field), i32(INVALID_ROW))
    parse = choose(state_type,abandoned,read(previous),
                   choose(state_type,row_format,merge,
                          member(state_record,[(status_field,i32(INVALID_ROW))],previous)))
    select_row = n("function", name="select_manifest_digest", params=[previous,line,key], returns=state_type,
                   body=block(key_part,style), result=parse)

    manifest = param("manifest","path")
    requested = param("name","byte_view")
    original = param("input","path")
    destination = param("output","path")
    manifest_status = let("manifest_status","i32",i32(0))
    row = param("row","byte_view")
    state = param("selection_state",state_type)
    captured = param("asset_name","byte_view")
    initial_digest = member(12, [(f,i32(0)) for f in nodes["12"]["fields"]])
    initial = member(state_record,[(status_field,i32(UNSELECTED)),(digest_field,initial_digest)])
    collect = n("fold_file", path=read(manifest), initial=initial, state=state,
                line=dict(binding=row,max_bytes=LINE_LIMIT,captures=[dict(binding=captured,**{"from":requested})]),
                update=invoke(select_row,read(state),read(row),read(captured)), status=manifest_status,
                max_buffer_bytes=4096)
    selection = let("manifest_selection",state_type,collect)
    status = let("selection_kind","i32",field(read(selection),status_field))
    copy = invoke(old_entry,read(original),read(destination),field(read(selection),digest_field))
    ready = binary("equal",read(status),i32(SELECTED))
    not_found = invoke(report("manifest_name_not_found"))
    failed = binary("equal",read(status),i32(INVALID_ROW))
    duplicate_key = binary("equal",read(status),i32(DUPLICATE))
    invalid_row = invoke(report("invalid_sha256_manifest"))
    duplicate_row = invoke(report("manifest_name_duplicate"))
    handle = choose("i32",ready,copy,
                    choose("i32",failed,invalid_row,choose("i32",duplicate_key,duplicate_row,not_found)))
    io_ok = binary("equal",read(manifest_status),i32(0))
    complete = choose("i32",io_ok,handle,invoke(4006,read(manifest_status)))
    scan = n("function", name="read_manifest", params=[manifest,requested,original,destination],
             returns="i32",body=block(manifest_status,selection,status),result=complete)

    manifest_arg = param("manifest","path")
    name_arg = param("asset","byte_view")
    orig_arg = param("input","path")
    dest_arg = param("output","path")
    result = choose("i32",invoke(validate,read(name_arg)),
                    invoke(scan,read(manifest_arg),read(name_arg),read(orig_arg),read(dest_arg)),
                    invoke(report("invalid_manifest_name")))
    entry = a.function("release_export",[manifest_arg,name_arg,orig_arg,dest_arg],result)
    nodes[str(cli_id)] = dict(kind="command_line",entry=entry,help=HELP)

    for key_id in list(nodes):
        node = nodes[key_id]
        if node["kind"] == "requirement" and "exit_code" in node:
            del nodes[key_id]
    policy.update(targets=[entry],publish_output_on_success=dest_arg,
                  allowed_file_effects=[dict(parameter=i,effect=mode)
                          for i,mode in ((manifest_arg,"read"),(orig_arg,"read"),(dest_arg,"write"))],
                  file_read_limits=[dict(parameter=i,max_bytes=limit,scope=scope)
                      for i,limit in ((manifest_arg,MANIFEST_LIMIT),(orig_arg,1 << 30))
                      for scope in ("per_read","per_invocation")])
    known = sha256(b"release bytes\n").hexdigest()
    payload = "release bytes\n"
    default_manifest = f"{known}  {NAME}\n"
    def test(name, *, content=default_manifest, wanted=NAME, source="input", source_bytes=payload,
             code=0, error="", expected=payload, stdin=None):
        setup = {"old":"previous output\n"}
        if content is not None:
            setup["sums"] = content
        if source_bytes is not None and source != "-":
            setup[source] = source_bytes
        streams = dict(stdout="",stderr=error)
        if stdin is not None:
            streams["stdin"] = stdin
        n("requirement",statement=name,targets=[entry],retained=True,exit_code=code,
          argv=["sums",wanted,source,"old"],streams=streams,
          files=dict(setup=setup,expect={"old":expected if code==0 else "previous output\n"}))

    def error(name):
        return '{"error":"' + name + '"}\n'

    test("Publish exactly the file selected by name.")
    test("Accept binary row syntax and uppercase hex.",content=f"{known.upper()} *{NAME}\n")
    test("Accept a final record without an LF.",content=default_manifest.rstrip("\n"))
    test("Publish a payload from stdin after checking the named manifest.",source="-",stdin=payload)
    test("Continue reading well-formed unrelated rows after finding the target.",
         content=default_manifest + f"{known}  asset-2\n")
    test("Preserve destination when the checksum mismatches.",source_bytes="different",
         code=65,error=error("sha256_mismatch"))
    test("Reject even identical duplicate selected names.",content=default_manifest*2,
         code=65,error=error("manifest_name_duplicate"))
    test("Reject an invalid digest in a later unrelated row.",
         content=default_manifest + f"{'g'*64}  asset-2\n",
         code=65,error=error("invalid_sha256_manifest"))
    test("Reject an invalid field separator.",content=f"{known}\t {NAME}\n",
         code=65,error=error("invalid_sha256_manifest"))
    test("Reject a manifest row containing a path segment.",content=default_manifest+f"{known}  bad/name\n",
         code=65,error=error("invalid_sha256_manifest"))
    test("Report a missing selected name before opening a nonexistent payload.",
         wanted="other-asset",source="absent",source_bytes=None,
         code=65,error=error("manifest_name_not_found"))
    test("Require the complete name, even when a listed file shares its prefix.",
         content=f"{known}  {NAME}.signed\n",
         code=65,error=error("manifest_name_not_found"))
    test("Reject an invalid requested name before opening a missing manifest.",content=None,wanted="bad name",
         code=65,error=error("invalid_manifest_name"))
    test("An unreadable manifest preserves the destination.",content=None,code=74,error=error("io_failed"))
    test("A payload open error is reported after successful selection.",source="absent",source_bytes=None,
         code=74,error=error("io_failed"))

    n("requirement",statement="Document the four operands.",targets=[entry],retained=True,exit_code=0,
      argv=["--help"],streams=dict(stdout=HELP,stderr=""))
    nodes.update({str(i):edit["node"] for i,edit in enumerate(a.requests[1:],first_id)})
    spec["entry"] = entry
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_text(json.dumps(spec,separators=(",",":"))+"\n")
    return output


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    print(component(parser.parse_args().output.resolve()))
