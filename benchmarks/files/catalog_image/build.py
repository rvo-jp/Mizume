"""Build the catalog image library using Mizume's ordinary structured operations."""

from argparse import ArgumentParser
import json
from pathlib import Path
import struct

from benchmarks.support import GraphEdits, call, run


MAGIC = b"MZC1"
MAX_BYTES = 8 * 1024 * 1024
MAX_KEYS = 65536
MAX_KEY_BYTES = 1024
MISSING = (1 << 64) - 1
INVALID = MISSING - 1
HALF = 1 << 32


def encode(entries):
    """Encode byte pairs already sorted by key; preserve order for malformed controls."""
    table = bytearray(MAGIC + struct.pack("<I", len(entries)))
    payload = bytearray()
    offset = 16 + 8 * len(entries)
    for key, name in entries:
        name_begin = offset + len(key)
        table.extend(struct.pack("<II", offset, name_begin))
        payload.extend(key)
        payload.extend(name)
        offset = name_begin + len(name)
    table.extend(struct.pack("<II", offset, offset))
    return bytes(table + payload)


def build_graph():
    edits = GraphEdits()
    node, read, binary = edits.node, edits.read, edits.binary

    def size(value):
        return node("size", value=str(value))

    def parameter(name, type_):
        return node("parameter", name=name, ty=type_)

    def local(name, type_, value):
        return node("let", name=name, ty=type_, value=value)

    def function(name, parameters, returns, result, statements=(), **extra):
        return node("function", name=name, params=parameters, returns=returns, result=result,
                    body=node("block", statements=list(statements)), **extra)

    def invoke(target, *args):
        return node("call", function=target, args=list(args))

    def set_to(binding, value):
        return node("set", binding=binding, value=value)

    def when(condition, then, otherwise=()):
        return node("if", condition=condition, then_block=node("block", statements=list(then)),
                    else_block=node("block", statements=list(otherwise)))

    def loop(condition, statements):
        return node("while", condition=condition, body=node("block", statements=list(statements)))

    def require(*parts):
        joined, *rest = parts
        for value in rest:
            joined = binary("and", joined, value)
        return joined

    def negated(value):
        return node("if_value", condition=value, returns="bool",
                    when_true=node("bool", value=False), when_false=node("bool", value=True))

    def word(image, at):
        value = node("view_u32_le", view=image, index=at, on_short=-1)
        return node("size_from_u32", value=value)

    def length(view):
        return node("view_len", view=view)

    def add(a, b):
        return binary("size_add", a, b)

    def subtract(a, b):
        return binary("size_subtract", a, b)

    def multiply(a, b):
        return binary("size_multiply", a, b)

    def less(a, b):
        return binary("size_less_than", a, b)

    def equal(a, b):
        return binary("size_equal", a, b)

    def table_end(rows):
        return add(size(16), multiply(rows, size(8)))

    image = parameter("image", "byte_view")
    rows = local("count", "size", word(read(image), size(4)))
    bytes_ = local("bytes", "size", length(read(image)))
    end = local("table_end", "size", table_end(read(rows)))
    sentinel = local("sentinel", "size", subtract(read(end), size(8)))
    header_ok = require(
        negated(less(read(bytes_), size(16))),
        negated(less(size(MAX_BYTES), read(bytes_))),
        node("view_equal", left=node("view_slice", view=read(image), start=size(0), end=size(4)),
             right=node("byte_view_literal", bytes=list(MAGIC))),
        negated(less(size(MAX_KEYS), read(rows))),
        negated(less(read(bytes_), read(end))),
        equal(word(read(image), size(8)), read(end)),
        equal(word(read(image), read(sentinel)), read(bytes_)),
        equal(word(read(image), add(read(sentinel), size(4))), read(bytes_)),
    )
    header = function("header_count", [image], "size", node(
        "if_value", condition=header_ok, when_true=read(rows), when_false=size(INVALID), returns="size",
    ), [rows, bytes_, end, sentinel])

    key_start, name_start, row_end = [
        node("record_field", name=name, ty="size") for name in ("key_start", "name_start", "row_end")
    ]
    record = node("record_type", name="RowOffsets", fields=[key_start, name_start, row_end])
    offsets = {"record": record}

    image, index = parameter("image", "byte_view"), parameter("index", "size")
    at = local("entry", "size", add(size(8), multiply(read(index), size(8))))
    values = [
        word(read(image), add(read(at), size(offset))) for offset in (0, 4, 8)
    ]
    decode = function("row_offsets", [image, index], offsets, node(
        "record_value", record=record,
        fields=[dict(field=field, value=value) for field, value in zip((key_start, name_start, row_end), values)],
    ), [at])

    def field(value, which):
        return node("record_get", value=read(value), field=which)

    row, start, limit = parameter("row", offsets), parameter("start", "size"), parameter("limit", "size")
    range_ok = function("row_valid", [row, start, limit], "bool", require(
        negated(less(field(row, key_start), read(start))),
        less(field(row, key_start), field(row, name_start)),
        negated(less(field(row, row_end), field(row, name_start))),
        negated(less(read(limit), field(row, row_end))),
        negated(less(size(MAX_KEY_BYTES), subtract(field(row, name_start), field(row, key_start)))),
    ))

    def key(image, row):
        return node("view_slice", view=read(image), start=field(row, key_start), end=field(row, name_start))

    image = parameter("image", "byte_view")
    rows = local("count", "size", invoke(header, read(image)))
    position = local("index", "size", size(0))
    result = local("valid", "i32", edits.integer(0))
    previous = local("previous", "byte_view", node("byte_view_literal", bytes=[]))
    current = local("current", offsets, invoke(decode, read(image), read(position)))
    current_key = local("current_key", "byte_view", key(image, current))
    order = node("view_compare", left=read(previous), right=read(current_key))
    wrong_order = require(less(size(0), read(position)),
                          negated(binary("less_than", order, edits.integer(0))))
    visit = loop(require(less(read(position), read(rows)), binary("equal", read(result), edits.integer(1))), [
        current,
        when(invoke(range_ok, read(current), table_end(read(rows)), length(read(image))), [
            current_key,
            when(wrong_order, [set_to(result, edits.integer(0))]),
            set_to(previous, read(current_key)),
        ], [set_to(result, edits.integer(0))]),
        set_to(position, add(read(position), size(1))),
    ])
    validate = function("validate", [image], "i32", read(result), [
        rows, position, result, previous,
        when(negated(equal(read(rows), size(INVALID))), [set_to(result, edits.integer(1)), visit]),
    ])

    image, query = parameter("image", "byte_view"), parameter("key", "byte_view")
    rows = local("count", "size", invoke(header, read(image)))
    low, high = local("low", "size", size(0)), local("high", "size", read(rows))
    found = local("result", "size", size(INVALID))
    middle = local("middle", "size", binary("size_shift_right", add(read(low), read(high)), size(1)))
    current = local("current", offsets, invoke(decode, read(image), read(middle)))
    order = local("order", "i32", node("view_compare", left=read(query), right=key(image, current)))
    width = subtract(field(current, row_end), field(current, name_start))
    packed = add(multiply(field(current, name_start), size(HALF)), width)
    search = loop(require(less(read(low), read(high)), equal(read(found), size(MISSING))), [
        middle, current,
        when(invoke(range_ok, read(current), table_end(read(rows)), length(read(image))), [
            order,
            when(binary("less_than", read(order), edits.integer(0)), [set_to(high, read(middle))], [
                when(binary("equal", read(order), edits.integer(0)), [set_to(found, packed)],
                     [set_to(low, add(read(middle), size(1)))]),
            ]),
        ], [set_to(found, size(INVALID))]),
    ])
    lookup = function("lookup", [image, query], "size", read(found), [
        rows, low, high, found,
        when(require(negated(equal(read(rows), size(INVALID))), less(size(0), length(read(query))),
                     negated(less(size(MAX_KEY_BYTES), length(read(query))))),
             [set_to(found, size(MISSING)), search]),
    ])

    helpers = [header, decode, range_ok, validate, lookup]
    node("module", name="catalog_image", functions=helpers, exports=[validate, lookup])
    validate_c = node("c_export", symbol="catalog_validate", function=validate,
                      signature=dict(params=["const_u8_bytes"], returns="i32"))
    lookup_c = node("c_export", symbol="catalog_lookup", function=lookup,
                    signature=dict(params=["const_u8_bytes", "const_u8_bytes"], returns="size"))
    return edits, validate_c, lookup_c


def add_conditions(edits, validate, lookup):
    valid = encode([(b"A", b"Alpha"), (b"Z", b"")])
    empty = encode([])
    unordered = encode([(b"Z", b"Alpha"), (b"A", b"")])
    duplicate = encode([(b"A", b"Alpha"), (b"A", b"")])
    invalid_span = bytearray(valid)
    struct.pack_into("<I", invalid_span, 20, 0)
    wrong_version = b"NEW1" + valid[4:]
    for actual, answer, description in (
        (valid, 1, "Accept a sorted image including an empty name"),
        (empty, 1, "Accept the empty index"),
        (unordered, 0, "Reject reversed keys"),
        (duplicate, 0, "Reject duplicate keys"),
        (invalid_span, 0, "Reject an invalid record range"),
        (valid[:-1], 0, "Reject an image truncated before the end marker"),
        (wrong_version, 0, "Reject a different format version"),
    ):
        edits.node("requirement", targets=[validate], inputs=[list(actual)],
                   expected_result=answer, retained=True, statement=description)
    for actual, query, answer, description in (
        (valid, b"A", (33 << 32) + 5, "Find the name in a checked range"),
        (valid, b"Z", 39 << 32, "Distinguish an empty name"),
        (valid, b"B", MISSING, "Report a missing key"),
        (empty, b"A", MISSING, "Find nothing in an empty image"),
        (invalid_span, b"Z", INVALID, "Reject a malformed pivot"),
        (wrong_version, b"A", INVALID, "Reject an unknown version"),
        (valid, b"", INVALID, "Reject an empty query"),
    ):
        edits.node("requirement", targets=[lookup], inputs=[list(actual), list(query)],
                   expected_result={"size": str(answer)}, retained=True, statement=description)


def checked(binary, graph, tool, arguments):
    reply, value = call(binary, graph, tool, arguments)
    if reply["isError"]:
        raise ValueError(value)
    return value


def build(binary, directory):
    directory.mkdir()
    graph = directory / "catalog.spg.json"
    edits, validate, lookup = build_graph()
    add_conditions(edits, validate, lookup)
    requests = (*edits.requests, {"op": "commit"})
    status, output, error, _ = run(
        [binary, "session", graph], directory, 30,
        "".join(json.dumps(request) + "\n" for request in requests),
    )
    replies = [json.loads(line) for line in output.splitlines()]
    failures = [reply for reply in replies if not reply.get("ok")]
    if status != 0 or len(replies) != len(requests) or failures:
        raise ValueError((status, error, failures[:4]))
    receipt = checked(binary, graph, "deliver", dict(
        revision=1, edits=[], artifact="static_archive", output="libcatalog.a", receipt="summary",
    ))
    identity = checked(binary, graph, "overview", dict(include_snapshot_sha256=True))
    checked(binary, graph, "build", dict(
        revision=identity["revision"], snapshot_sha256=identity["snapshot_sha256"],
        artifact="c_header", output="catalog.h",
    ))
    return receipt


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=lambda value: Path(value).resolve(strict=True))
    parser.add_argument("output", type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    print(json.dumps(build(args.compiler, args.output), indent=2))


if __name__ == "__main__":
    main()
