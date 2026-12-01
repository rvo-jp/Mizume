"""Construct a research-only content digest projection from the bounded tar scanner."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tarfile import open as tar_open

from benchmarks.support import GraphEdits, ROOT, call


WINDOW = 32768
LIMIT = 64 << 20
HELP = "Usage: tar-digests INPUT OUTPUT\n"


def content_manifest(data):
    with tar_open(fileobj=BytesIO(data), mode="r:") as tar:
        lines = []
        for member in tar:
            digest = sha256(tar.extractfile(member).read()).hexdigest() if member.isfile() else "-"
            path = member.name.rstrip("/") if member.isdir() else member.name
            lines.append(f"{member.type.decode()}\t{member.mode}\t{member.size}\t{path}\t{digest}\n")
        if commit := tar.pax_headers.get("comment"):
            lines.insert(0, f"commit\t{commit}\n")
        return "".join(lines)


def build(compiler, base, output):
    source = json.loads(base.read_bytes())
    nodes = source.pop("nodes")
    first = max(map(int, nodes)) + 1
    e = GraphEdits(next_id=first)
    n, read, b, i32 = e.node, e.read, e.binary, e.integer

    def size(value):
        return n("size", value=value)

    def block(*statements):
        return n("block", statements=list(statements))

    def param(name, ty):
        return n("parameter", name=name, ty=ty)

    def let(name, ty, value):
        return n("let", name=name, ty=ty, value=value)

    def assign(id, value):
        return n("set", binding=id, value=value)

    def invoke(fn, *args):
        return n("call", function=fn, args=list(args))

    def choose(ty, condition, when_true, when_false):
        return n("if_value", returns=ty, condition=condition,
                 when_true=when_true, when_false=when_false)

    def smaller(a, z):
        return b("size_less_than", a, z)

    def plus(a, z):
        return b("size_add", a, z)

    def minus(a, z):
        return b("size_subtract", a, z)

    def window_slice(binding, begin, end):
        return n("view_slice", view=read(binding), start=begin, end=end)

    assert WINDOW % 64 == 0
    state, start, absorb, finish, word, ready = range(4000, 4006)
    state_type = {"record": state}
    previous = param("prior", state_type)
    fragment = param("chunk", "byte_view")
    index = param("block_index", "size")
    digest = let("digest_state", state_type, read(previous))
    length = let("window_bytes", "size", n("view_len", view=read(fragment)))
    blocks = let("full_blocks", "size", b("size_shift_right", read(length), size(6)))
    consume = let("full_bytes", "size", b("size_multiply", read(blocks), size(64)))
    offset = let("block_offset", "size", b("size_multiply", read(index), size(64)))

    def step(lo, hi):
        return assign(digest, invoke(absorb, read(digest), window_slice(fragment, lo, hi)))

    each = n("for_range", index=index, start=size(0), end=read(blocks),
             body=block(offset, step(read(offset), plus(read(offset), size(64)))))
    tail = n("if", condition=smaller(read(consume), read(length)),
             then_block=block(step(read(consume), read(length))), else_block=block())
    fold_span = n("function", name="absorb_tar_span", params=[previous, fragment],
                  body=block(digest, length, blocks, consume, each, tail),
                  returns=state_type, result=read(digest))

    # Reuse the validated current member, relative range, and output lifetime.
    assert nodes["90"]["kind"] == "with_file_input"
    assert nodes["82"]["name"] == "offset" and nodes["145"]["name"] == "payload_bytes"
    assert nodes["260"]["name"] == "type" and nodes["87"]["name"] == "manifest"
    offset = let("payload_offset", "size", plus(read(82), size(512)))
    length = let("payload_length", "size", n("record_get", value=read(145), field=1))
    seen = let("payload_scanned", "size", size(0))
    chain = let("payload_hash", state_type, invoke(start))
    remaining = let("hash_remaining", "size", minus(read(length), read(seen)))
    span = let("hash_span", "size", choose("size", smaller(read(remaining), size(WINDOW)),
                                         read(remaining), size(WINDOW)))
    data = n("byte_buffer", name="member_range", range={
        "input":90, "offset":plus(read(offset), read(seen)), "length":read(span),
    })
    update = assign(chain, invoke(fold_span, read(chain), n("buffer_view", buffer=data)))
    next_offset = assign(seen, plus(read(seen), read(span)))
    scan_file = n("while", condition=smaller(read(seen), read(length)),
                  body=block(remaining, span, data, update, next_offset))
    value = let("member_digest", state_type, invoke(finish, read(chain)))
    w_index = param("word_number", "size")
    digit = param("nibble_number", "size")
    narrow = lambda identifier: n("size_low_i32", value=read(identifier))
    selected = let("current_word", "i32", invoke(word, read(value), narrow(w_index)))
    position = b("multiply", b("subtract", i32(7), narrow(digit)), i32(4))
    bits = b("logical_shift_right", read(selected), position)
    ch = n("i32_table", index=b("bit_and", bits, i32(15)),
           values=list(b"0123456789abcdef"), default=0)
    render_word = n("for_range", index=digit, start=size(0), end=size(8),
                    body=block(n("append_byte", buffer=87, value=ch)))
    render_hash = n("for_range", index=w_index, start=size(0), end=size(8),
                    body=block(selected, render_word))
    checked_hash = n("if", condition=invoke(ready, read(value)),
                     then_block=block(render_hash),
                     else_block=block(assign(80, i32(65))))
    separator = n("append_text", buffer=87, text="\t")
    missing = n("append_text", buffer=87, text="-")
    is_regular = b("equal", read(260), i32(ord("0")))
    hash_column = n("if", condition=is_regular,
                    then_block=block(offset, length, seen, chain, scan_file, value, checked_hash),
                    else_block=block(missing))

    rows = nodes["411"]["statements"]
    at = rows.index(401)
    rows[at:at] = (separator, hash_column)
    nodes[str(source["entry"])]["name"] = "tar_content_manifest"
    nodes["580"]["help"] = HELP
    rules = nodes["581"]
    rules["statement"] = "Read only the selected archive and publish the complete content manifest."
    rules["file_read_limits"][0]["max_bytes"] = LIMIT
    for condition in nodes.values():
        if condition["kind"] != "requirement" or condition.get("exit_code") != 0:
            continue
        raw = condition["files"]["setup"]["source.tar"]
        data = raw.encode() if isinstance(raw, str) else bytes(raw)
        condition["files"]["expect"]["manifest"] = content_manifest(data)
    nodes.update({str(index): edit["node"] for index, edit in enumerate(e.requests[1:], first)})
    response, pin = call(compiler, ROOT/"stdlib/sha256.spg.json", "overview",
                         dict(view="module_pin", module="sha256"))
    assert not response["isError"], pin
    source["dependencies"] = [dict(
        module="sha256", source=dict(snapshot="sha256.spg.json", scope=pin["scope"], sha256=pin["sha256"]),
        bindings={
            state: dict(kind="return_record", function="sha256_start"),
            start: dict(kind="function", name="sha256_start"),
            absorb: dict(kind="function", name="sha256_absorb_block"),
            finish: dict(kind="function", name="sha256_finish"),
            word: dict(kind="function", name="sha256_word"),
            ready: dict(kind="function", name="sha256_ready"),
        },
    )]
    header = json.dumps(source, indent=2)
    lines = ["    " + json.dumps(key)+": "+json.dumps(node,separators=(",",":"))
             for key,node in nodes.items()]
    output.write_text(header[:-2] + ',\n  "nodes": {\n' + ",\n".join(lines) + "\n  }\n}\n")


def materialize(compiler, directory):
    component = directory / "tar-digests" / "digests.component.json"
    component.parent.mkdir(parents=True, exist_ok=True)
    build(compiler, ROOT / "apps/tar-manifest/manifest.component.json", component)
    return component


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("directory", type=Path, help="directory for the generated component")
    args = parser.parse_args()
    print(materialize(args.compiler.resolve(), args.directory.resolve()))


if __name__ == "__main__":
    main()
