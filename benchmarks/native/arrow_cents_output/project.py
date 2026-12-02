"""Issue the SPG projection used by the Arrow result producer."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.native.parquet_cents.construction import FIELDS, MAX_ZONE, STATE_BYTES, state_for
from benchmarks.native.parquet_cents.numeric import Edits, LIMIT, MASK, output_word
from benchmarks.support import call

SLOT_BYTES = FIELDS * 8
ROW_BYTES = 8 + SLOT_BYTES
OUTPUT_BYTES = ROW_BYTES * (MAX_ZONE + 1)
DECIMAL_LIMIT = 10**38


def projection(e):
    n, r, i, z, b = e.node, e.read, e.integer, e.z, e.binary
    state = e.p("aggregate", "byte_view")
    output = e.p("projected_rows", "byte_output")
    count = e.let("row_count", "size", z(0))
    valid = e.let("state_fits_schema", "bool", e.truth(True))
    write_word = output_word(e)

    def add(left, right):
        return b("size_add", left, right)

    def eq(left, right):
        return b("size_equal", left, right)

    def less(left, right):
        return b("size_less_than", left, right)

    def and_(left, right):
        return b("and", left, right)

    def or_(left, right):
        return b("or", left, right)

    def select(condition, yes, no, output_type):
        return n("if_value", condition=condition, when_true=yes, when_false=no, returns=output_type)

    def length(view):
        return n("view_len", view=r(view))

    def slot_offset(index):
        return e.let("slot_offset", "size", b("size_multiply", r(index), z(SLOT_BYTES)))

    def field(offset, index):
        def half(part):
            place = add(r(offset), z(index * 8 + part))
            return e.extend_word(n("view_u32_le", view=r(state), index=place, on_short=0))
        return e.let("slot_field", "size", add(half(0), b("size_multiply", half(4), z(1 << 32))))

    slot = e.p("slot", "size")
    offset = slot_offset(slot)
    trips, known, low, high = [field(offset, index) for index in range(FIELDS)]
    upper_high, upper_low = DECIMAL_LIMIT >> 64, DECIMAL_LIMIT & MASK
    lower = (1 << 128) - DECIMAL_LIMIT
    lower_high, lower_low = lower >> 64, lower & MASK
    above_minimum = or_(less(z(lower_high), r(high)),
                        and_(eq(z(lower_high), r(high)), less(z(lower_low), r(low))))
    below_maximum = or_(less(r(high), z(upper_high)),
                        and_(eq(r(high), z(upper_high)), less(r(low), z(upper_low))))
    nonnegative = less(r(high), z(LIMIT))
    decimal_fits = select(nonnegative, below_maximum, above_minimum, "bool")
    absent_is_zero = or_(less(z(0), r(known)), and_(eq(r(high), z(0)), eq(r(low), z(0))))
    counters_fit = and_(less(r(trips), z(LIMIT)), select(less(r(trips), r(known)), e.truth(False), e.truth(True), "bool"))
    acceptable = and_(counters_fit, and_(decimal_fits, absent_is_zero))
    preserve_valid = e.put(valid, and_(r(valid), acceptable))
    validate = n("for_range", index=slot, start=z(0), end=z(MAX_ZONE + 1),
                 body=e.block(offset, trips, known, low, high, preserve_valid))

    index = e.p("report_index", "size")
    location = e.let("location", "size",
                     select(eq(r(index), z(MAX_ZONE)), z(0), add(r(index), z(1)), "size"))
    offset = slot_offset(location)
    trips = field(offset, 0)
    destination = e.let("row_offset", "size", b("size_multiply", r(count), z(ROW_BYTES)))
    write_location = n("discard", value=e.apply(write_word, r(output), r(destination), r(location)))
    slot_view = n("view_slice", view=r(state), start=r(offset), end=add(r(offset), z(SLOT_BYTES)))
    write_values = n("discard", value=n("view_copy", source=slot_view, output=r(output),
                                       offset=add(r(destination), z(8))))
    emit_present = e.branch(less(z(0), r(trips)), [
        destination, write_location, write_values, e.put(count, add(r(count), z(1))),
    ])
    emit = n("for_range", index=index, start=z(0), end=z(MAX_ZONE + 1),
             body=e.block(location, offset, trips, emit_present))
    shape = e.let("views_fit", "bool", and_(
        eq(length(state), z(STATE_BYTES)), eq(length(output), z(OUTPUT_BYTES)),
    ))
    status = select(r(valid), e.low(r(count)), i(-2), "i32")
    name = "mizume_project_cents_rows"
    function = n("function", name=name, params=[state, output], returns="i32",
                 result=select(r(shape), status, i(-1), "i32"),
                 body=e.block(count, valid, shape, e.branch(r(shape), [validate, e.branch(r(valid), [emit])])))
    export = n("c_export", symbol=name, function=function,
               signature=dict(params=["const_u8_bytes", "mutable_u8_bytes"], returns="i32"))
    n("module", name="arrow_result_projection", functions=[function], exports=[function])
    return export


def retained(e, export):
    sentinel = bytes([61]) * OUTPUT_BYTES

    def check(label, values, status, expected, initial=sentinel):
        e.node("requirement", statement=label, targets=[export], retained=True, expected_result=status,
               inputs=[list(state_for(values)), {"output": {"initial": list(initial), "expected": list(expected)}}])

    check("Empty result preserves the scratch area", {}, 0, sentinel)
    values = {
        0: (1, 0, 0),
        2: (3, 2, DECIMAL_LIMIT - 1),
        MAX_ZONE: (2, 1, -DECIMAL_LIMIT + 1),
    }
    prefix = b"".join((key.to_bytes(8, "little") +
                       counts[0].to_bytes(8, "little") + counts[1].to_bytes(8, "little") +
                       counts[2].to_bytes(16, "little", signed=True))
                      for key, counts in sorted(values.items(), key=lambda item: (item[0] == 0, item[0])))
    check("Keep signed totals exact and put the unknown location last", values, 3,
          prefix + sentinel[len(prefix):])
    for total in (-DECIMAL_LIMIT, DECIMAL_LIMIT):
        check("Reject a total that exceeds the decimal precision", {1: (1, 1, total)}, -2, sentinel)
    check("Reject inconsistent accepted counts after a valid slot", {1: (1, 1, -1), 265: (1, 2, 0)}, -2, sentinel)
    check("Reject a short scratch area before writing", {1: (1, 0, 0)}, -1, b"123", initial=b"123")


def build(compiler, work):
    work.mkdir(parents=True, exist_ok=False)
    graph = work / "result.spg.json"
    e = Edits()
    retained(e, projection(e))
    e.commit(compiler, graph)
    (work / "result_layout.h").write_text(
        "#pragma once\n"
        f"#define MZ_MAX_RESULT_ROWS {MAX_ZONE + 1}\n"
        f"#define MZ_RESULT_ROW_BYTES {ROW_BYTES}\n"
        f"#define MZ_RESULT_STATE_BYTES {STATE_BYTES}\n"
    )
    reply, header = call(compiler, graph, "build", dict(artifact="c_header", output="result.h"))
    if reply["isError"]:
        raise ValueError(header)
    reply, issued = call(compiler, graph, "deliver", dict(
        revision=1, edits=[], artifact="static_archive", output="libresult.a",
    ))
    if reply["isError"]:
        raise ValueError(issued)
    return issued


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args.compiler.resolve(), args.work.resolve()), indent=2))
