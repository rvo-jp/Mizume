"""Build the bounded batch transition for the NYC TLC pickup report."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.native.native_format import library_name
from benchmarks.support import GraphEdits, call

MAX_ZONE = 265
MAX_BATCH = 65536
COUNTER_BYTES = 8 * (MAX_ZONE + 1)
MAX_COUNT = (1 << 64) - 1
INVALID_SHAPE = -1
OVERFLOW = -2


def counts(**numbers):
    state = [0] * (MAX_ZONE + 1)
    for zone, count in numbers.items():
        state[int(zone[1:])] = count
    return b"".join(count.to_bytes(8, "little") for count in state)


def construct(compiler, graph):
    e = GraphEdits()
    n, r, i, b = e.node, e.read, e.integer, e.binary

    def z(value):
        return n("size", value=value)

    def block(*nodes):
        return n("block", statements=list(nodes))

    def if_(condition, yes, no=()):
        return n("if", condition=condition, then_block=block(*yes), else_block=block(*no))

    def put(binding, value):
        return n("set", binding=binding, value=value)

    def p(name, ty):
        return n("parameter", name=name, ty=ty)

    def length(view):
        return n("view_len", view=r(view))

    def narrow(value):
        return n("size_low_i32", value=value)

    def widen(value):
        return n("size_from_u32", value=value)

    def equal_size(left, right):
        return b("size_equal", left, right)

    def and_(*parts):
        result = parts[0]
        for part in parts[1:]:
            result = b("and", result, part)
        return result

    values, bitmap = p("values", "byte_view"), p("validity", "byte_view")
    rows, firstbit = p("rows", "size"), p("bit_origin", "size")
    before, after = p("previous_counts", "byte_view"), p("next_counts", "byte_output")

    no_bitmap = n("let", name="no_bitmap", ty="bool",
                  value=equal_size(length(bitmap), z(0)))
    width = b("size_shift_right", b("size_add", b("size_add", r(firstbit), r(rows)), z(7)), z(3))
    shape = and_(
        b("size_less_than", r(rows), z(MAX_BATCH + 1)),
        b("size_less_than", r(firstbit), z(8)),
        equal_size(length(values), b("size_multiply", r(rows), z(4))),
        equal_size(length(before), z(COUNTER_BYTES)), equal_size(length(after), z(COUNTER_BYTES)),
        b("or", and_(r(no_bitmap), equal_size(r(firstbit), z(0))),
          and_(b("size_less_than", z(0), r(rows)), equal_size(length(bitmap), width))),
    )
    state = n("array", name="counters", ty="size", elements=[z(0)], repeat=MAX_ZONE + 1, inline=True)

    stored = n("let", name="stored", ty="bool", value=n("bool", value=False))
    status = n("let", name="result", ty="i32", value=i(INVALID_SHAPE))

    def set_count(zone, value):
        return [n("store_element", array=state, index=zone, value=value, status=stored),
                if_(r(stored), [], [put(status, i(INVALID_SHAPE))])]

    def get_count(zone):
        return n("load_element", array=state, index=zone, otherwise=z(0))

    bucket = p("load_bucket", "size")
    offset = n("let", name="state_byte", ty="size", value=b("size_multiply", r(bucket), z(8)))

    def word(view, index):
        return n("view_u32_le", view=r(view), index=index, on_short=0)

    old_value = b("size_add",
                  widen(word(before, r(offset))),
                  b("size_multiply", widen(word(before, b("size_add", r(offset), z(4)))), z(1 << 32)))
    load_previous = n("for_range", index=bucket, start=z(0), end=z(MAX_ZONE + 1),
                      body=block(offset, *set_count(narrow(r(bucket)), old_value)))

    row = n("let", name="row", ty="size", value=z(0))
    zone = n("let", name="zone", ty="i32", value=i(0))
    bit = n("let", name="bit", ty="size", value=b("size_add", r(firstbit), r(row)))
    validity_byte = n("view_byte", view=r(bitmap), index=b("size_shift_right", r(bit), z(3)))
    shift = b("bit_and", narrow(r(bit)), i(7))
    flag = b("bit_and", b("logical_shift_right", validity_byte, shift), i(1))
    present = b("or", r(no_bitmap), b("equal", flag, i(1)))
    cell = word(values, b("size_multiply", r(row), z(4)))
    legal_zone = and_(b("less_than", i(0), r(zone)), b("less_than", r(zone), i(MAX_ZONE + 1)))
    bad_row = narrow(b("size_add", r(row), z(1)))
    assign_zone = if_(present, [put(zone, cell), if_(legal_zone, [], [put(status, bad_row)])])
    current = n("let", name="current_count", ty="size", value=get_count(r(zone)))
    full = equal_size(r(current), z(str(MAX_COUNT)))
    count_row = if_(full, [put(status, i(OVERFLOW))],
                    set_count(r(zone), b("size_add", r(current), z(1))))
    def ok():
        return b("equal", r(status), i(0))
    scan = n("while", condition=and_(ok(), b("size_less_than", r(row), r(rows))),
             body=block(zone, bit, assign_zone, if_(ok(), [current, count_row]),
                        put(row, b("size_add", r(row), z(1)))))

    store_bucket, byte = p("store_bucket", "size"), p("byte", "size")
    count = n("let", name="count_to_store", ty="size", value=get_count(narrow(r(store_bucket))))
    shifted = b("size_shift_right", r(count), b("size_multiply", r(byte), z(8)))
    target = b("size_add", b("size_multiply", r(store_bucket), z(8)), r(byte))
    write = n("view_write_byte", view=r(after), index=target, value=b("bit_and", narrow(shifted), i(255)))
    store_bytes = n("for_range", index=byte, start=z(0), end=z(8), body=block(n("discard", value=write)))
    finish = n("for_range", index=store_bucket, start=z(0), end=z(MAX_ZONE + 1),
               body=block(count, store_bytes))

    symbol = "parquet_count_zone_batch"
    entry = n("function", name=symbol, params=[values, bitmap, rows, firstbit, before, after],
              returns="i32", result=r(status), body=block(
                  status, no_bitmap, if_(shape, [state, stored, put(status, i(0)), load_previous, row,
                                                 scan, if_(ok(), [finish])])))
    export = n("c_export", symbol=symbol, function=entry, signature=dict(
        params=["const_u8_bytes", "const_u8_bytes", "size", "size", "const_u8_bytes", "mutable_u8_bytes"],
        returns="i32"))
    n("module", name="parquet_zone_report", functions=[entry], exports=[entry])

    def sample(label, raw, mask, row_count, origin, old, expected, status, *, capacity=COUNTER_BYTES):
        initial = [193] * capacity
        e.node("requirement", statement=label, targets=[export], retained=True,
               inputs=[list(raw), list(mask), {"size": row_count}, {"size": origin}, list(old),
                       {"output":{"initial":initial,"expected":list(expected) if expected is not None else initial}}],
               expected_result=status)

    def binary_cells(*items):
        return b"".join(cell.to_bytes(4, "little", signed=True) for cell in items)

    empty = counts()
    sample("Accumulate valid zone IDs including the final two TLC codes.",
           binary_cells(1, 1, 264, 265), b"", 4, 0, counts(z1=3), counts(z1=5,z264=1,z265=1), 0)
    sample("Read nullness across bytes and do not inspect the values of NULL cells.",
           binary_cells(7, -8, 265), b"\x80\x02", 3, 7, empty, counts(z0=1,z7=1,z265=1), 0)
    sample("An empty batch keeps every previous count.", b"", b"", 0, 0,
           counts(z0=1,z265=MAX_COUNT), counts(z0=1,z265=MAX_COUNT), 0)
    sample("Report a late negative zone with the destination untouched.",
           binary_cells(1, 5, -1), b"", 3, 0, empty, None, 3)
    sample("Zero is reserved for NULL, never a non-null zone.",
           binary_cells(0), b"", 1, 0, empty, None, 1)
    sample("Reject a non-null zone above the stated domain.",
           binary_cells(266), b"", 1, 0, empty, None, 1)
    sample("Preserve the caller's destination when a count exceeds 64 bits.",
           binary_cells(1, 264), b"", 2, 0, counts(z264=MAX_COUNT), None, OVERFLOW)
    sample("Reject a shortened value range before publishing a new count.",
           b"\x01", b"", 1, 0, empty, None, INVALID_SHAPE)
    sample("Reject the wrong bitmap origin or extent.",
           binary_cells(1, 1), b"\xff", 2, 7, empty, None, INVALID_SHAPE)
    sample("Reject a shortened prior state.", b"", b"", 0, 0,
           empty[:-1], None, INVALID_SHAPE)
    sample("Reject a shortened destination before any writes.", b"", b"", 0, 0,
           empty, None, INVALID_SHAPE, capacity=COUNTER_BYTES - 1)
    e.commit(compiler, graph)


def publish(compiler, work):
    work.mkdir(parents=True, exist_ok=True)
    graph = work / "zones.spg.json"
    construct(compiler, graph)
    (work / "zones_layout.h").write_text(
        "#pragma once\n"
        f"#define MZ_MAX_ZONE {MAX_ZONE}\n#define MZ_MAX_BATCH {MAX_BATCH}\n"
        f"#define MZ_COUNTER_BYTES {COUNTER_BYTES}\n"
    )
    for action, request in (
        ("build", dict(artifact="c_header", output="zones.h")),
        ("deliver", dict(revision=1, edits=[], artifact="dylib", output=library_name("parquet-zones"))),
    ):
        reply, body = call(compiler, graph, action, request)
        if reply["isError"]:
            raise ValueError(body)
    return body


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("compiler", type=Path)
    p.add_argument("work", type=Path)
    args = p.parse_args()
    print(json.dumps(publish(args.compiler.resolve(), args.work.resolve()), indent=2))
