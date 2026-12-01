"""Adapt the existing tar walk to a gzip resource for an isolated comparison."""
from argparse import ArgumentParser
import gzip
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.files.components import publish_component
from benchmarks.files.tar_member_digests.construction import materialize
from benchmarks.support import GraphEdits

INPUT_LIMIT = 8 << 20
EXPANDED_LIMIT = 64 << 20


def use_gzip_resource(component, archive_pin):
    source = json.loads(component.read_bytes())
    nodes = source["nodes"]
    first_id = max(map(int, nodes)) + 1
    edits = GraphEdits(next_id=first_id)
    n, integer, read, binary = edits.node, edits.integer, edits.read, edits.binary

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def call(function, *args):
        return n("call", function=function, args=list(args))

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def assign(binding, value):
        return n("set", binding=binding, value=value)

    def conditional(condition, yes, no):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    scope_id, status, extent = 90, 80, 88
    input_path = nodes[str(scope_id)]["path"]
    old_body = nodes[str(scope_id)]["body"]
    assert nodes[str(scope_id)]["extent"] == extent
    pins = {"targets": archive_pin} if isinstance(archive_pin, dict) else {"sha256": archive_pin}
    archive = n("native_archive", name="verified gzip and pinned zlib", **pins)
    resource = n("c_resource", c_tag="gzip_input", acquire="verified_gzip_open",
                 acquire_params=["const_u8_bytes", "size"], release="verified_gzip_close",
                 release_returns="i32", require_release_result=True, archive={"dependency":archive})

    def operation(symbol, params, result):
        return n("c_import", symbol="verified_gzip_" + symbol, signature=dict(params=params, returns=result),
                 borrow=dict(resource=resource, argument=0))

    gzip_status = operation("status", [], "i32")
    gzip_extent = operation("extent", [], "size")
    read_at = operation("read_at", ["size", "mutable_u8_bytes"], "i32")

    def c_call(imported, *args):
        return n("unsafe_c_call", **{"import":imported,"scope":scope_id,"args":list(args)})

    source_bytes = n("byte_buffer", name="compressed_input", source=input_path)
    release_status = let("release_status", "i32", integer(0))
    read_budget = let("tar_remaining_budget", "size", size(EXPANDED_LIMIT))
    nodes[str(extent)] = dict(kind="let", name="extent", ty="size", value=c_call(gzip_extent))
    nodes[str(old_body)]["statements"][:0] = [extent, read_budget]
    decode_status = assign(status, c_call(gzip_status))
    body = block(decode_status, n("if", condition=binary("equal", read(status), integer(0)),
                                 then_block=old_body, else_block=block()))
    nodes[str(scope_id)] = dict(kind="with_c_resource", resource=resource,
                                args=[n("buffer_view", buffer=source_bytes), size(EXPANDED_LIMIT)],
                                body=body, on_unavailable=block(assign(status, integer(66))),
                                release_result=release_status)
    closed = conditional(binary("equal", read(status), integer(0)),
                         [assign(status, read(release_status))], [])
    entry = nodes[str(source["entry"])]
    entry["name"] = "gzip_tar_content_manifest"
    expected = param("expected_sha256", "byte_view")
    entry["params"].insert(0, expected)
    command_line = next(node for node in nodes.values() if node["kind"] == "command_line")
    command_line["help"] = "Usage: gzip-tar-contents EXPECTED_SHA256 INPUT OUTPUT\n"
    entry_statements = nodes[str(entry["body"])]["statements"]
    index = entry_statements.index(scope_id)
    output = entry_statements[index+1:]

    hash_span = next(int(id) for id,node in nodes.items() if node.get("name") == "absorb_tar_span")
    hash_view, hash_text = param("hash_input", "byte_view"), param("hash_text", "byte_view")
    state = {"record": 4000}
    complete = let("completed_digest", state,
                   call(4003, call(hash_span, call(4001), read(hash_view))))
    index_byte = param("hex_index", "size")
    word_index = n("size_low_i32", value=binary("size_shift_right", read(index_byte), size(3)))
    word = call(4004, read(complete), word_index)
    nibble_index = binary("bit_and", n("size_low_i32", value=read(index_byte)), integer(7))
    shift = binary("multiply", binary("subtract", integer(7), nibble_index), integer(4))
    digit = binary("bit_and", binary("logical_shift_right", word, shift), integer(15))
    hexadecimal = [-1] * 128
    for value, char in enumerate(b"0123456789abcdef"):
        hexadecimal[char] = value
        hexadecimal[ord(chr(char).upper())] = value
    actual = n("i32_table", index=n("view_byte", view=read(hash_text), index=read(index_byte)),
               values=hexadecimal, default=-1)
    health = let("sha256_equal", "bool", call(4005, read(complete)))
    compare = n("for_range", index=index_byte, start=size(0), end=size(64), body=block(
        assign(health, binary("and", read(health), binary("equal", digit, actual)))))
    length_ok = binary("size_equal", n("view_len", view=read(hash_text)), size(64))
    matches = n("function", name="matches_approved_sha256", params=[hash_view,hash_text], returns="bool",
                body=block(complete, health, conditional(length_ok, [compare],
                           [assign(health, n("bool",value=False))])), result=read(health))
    failure = n("byte_buffer", name="sha256_diagnostic")
    message = n("append_text", buffer=failure, text='{"error":"sha256_mismatch"}\n')
    report = n("write_stream", buffer=failure, stream="stderr")
    guard = conditional(call(matches, n("buffer_view", buffer=source_bytes), read(expected)),
                        [scope_id, closed, *output], [assign(status, integer(65)), failure, message, report])
    entry_statements[index:] = [source_bytes, release_status, guard]

    # The original loops consume the same checked ranges. The edge to the
    # following statements is taken only if the entire read succeeded.
    ranges = [(int(key), node["range"], node["name"]) for key,node in nodes.items()
              if node["kind"] == "byte_buffer" and "range" in node]
    for buffer, region, name in ranges:
        assert region["input"] == scope_id
        (statements,) = (node["statements"] for node in nodes.values()
                         if node["kind"] == "block" and buffer in node["statements"])
        index = statements.index(buffer)
        continuation = statements[index+1:]
        check_size = let(name + "_bytes", "size", region["length"])
        nodes[str(buffer)] = dict(kind="byte_buffer", name=name)
        reserve = n("append_repeated_byte", buffer=buffer, value=integer(0),
                    count=n("size_low_i32", value=read(check_size)))
        debit = assign(read_budget, binary("size_subtract", read(read_budget), read(check_size)))
        loaded = let(name + "_read_status", "i32", c_call(read_at, region["offset"], n("buffer_view", buffer=buffer, writable=True)))
        # The member payload loop has a separate progress counter.
        # End it on failure because it otherwise expects each read to advance.
        end_payload = []
        if name == "member_range":
            seen, length = (int(key) for variable in ("payload_scanned", "payload_length")
                            for key,node in nodes.items() if node.get("name") == variable)
            end_payload = [assign(seen, read(length))]
        check_read = conditional(binary("equal", read(loaded), integer(0)), continuation,
                                 [assign(status, read(loaded)), *end_payload])
        forbidden = [assign(status, integer(65))]
        if end_payload:
            forbidden.append(assign(seen, read(length)))
        out_of_budget = binary("or", binary("size_less_than", read(read_budget), read(check_size)),
                               binary("size_less_than", size(INPUT_LIMIT), read(check_size)))
        check_budget = conditional(out_of_budget,
                                   forbidden, [debit, buffer, reserve, loaded, check_read])
        statements[index:] = [check_size, check_budget]
    assert len(ranges) == 4

    policy = next(node for node in nodes.values() if node.get("publish_output_on_success"))
    policy["file_read_limits"][0]["max_bytes"] = INPUT_LIMIT
    policy["statement"] = "Limit the compressed input. The report is written only after the opaque archive has closed."
    # Existing deferred publication requires statically known file effects.
    # This comparison deliberately tests an opaque C ABI and the final save.
    del policy["allowed_file_effects"], policy["publish_output_on_success"]
    for node in nodes.values():
        if node["kind"] != "requirement" or node.get("exit_code") is None:
            continue
        stored = node["files"]["setup"]
        tar = stored["source.tar"]
        bytes_ = tar.encode() if isinstance(tar,str) else bytes(tar)
        compressed = gzip.compress(bytes_, mtime=0)
        stored["source.tar"] = list(compressed)
        node["argv"].insert(0, sha256(compressed).hexdigest())
    # The wrong digest must fail even when the payload itself is valid.
    empty_tar = gzip.compress(bytes(1024), mtime=0)
    n("requirement", statement="Reject a gzip that is different from the approved bytes.",
      targets=[source["entry"]], retained=True, exit_code=65,
      argv=["0" * 64, "source.tar", "manifest"],
      files={"setup":{"source.tar":list(empty_tar),"manifest":"previous"},"expect":{"manifest":"previous"}},
      streams={"stdout":"","stderr":'{"error":"sha256_mismatch"}\n'})
    for identifier, request in enumerate(edits.requests[1:], first_id):
        nodes[str(identifier)] = request["node"]
    return source


def publish(compiler, workspace, archive_pin):
    component = materialize(compiler, workspace/"derived")
    target = workspace/"components"/"gzip-tar-contents"/"gzip.component.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(use_gzip_resource(component, archive_pin), indent=2) + "\n")
    return publish_component(compiler, workspace/"gzip-tar.spg.json", target)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("compiler", type=lambda value:Path(value).resolve())
    p.add_argument("directory", type=lambda value:Path(value).resolve())
    p.add_argument("archive_pin")
    args=p.parse_args()
    print(json.dumps(publish(args.compiler, args.directory, args.archive_pin), indent=2))
