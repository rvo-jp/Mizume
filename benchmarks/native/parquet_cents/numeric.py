"""Exact conversion from binary64 and two-word signed addition."""

from benchmarks.support import GraphEdits

LIMIT = 1 << 63
MASK = (1 << 64) - 1


def signed_word(value, width):
    return value if value < 1 << (width - 1) else value - (1 << width)


def cents_from_float(value):
    """Independent integer-rational oracle for the input binary64."""
    numerator, denominator = value.as_integer_ratio()
    whole, remainder = divmod(abs(numerator) * 100, denominator)
    if 2 * remainder > denominator or (2 * remainder == denominator and whole % 2):
        whole += 1
    result = -whole if numerator < 0 else whole
    if not -LIMIT <= result < LIMIT:
        raise OverflowError("cents do not fit signed64")
    return result


class Edits(GraphEdits):
    def z(self, value):
        return self.node("size", value=str(value) if value >= LIMIT else value)

    def truth(self, value):
        return self.node("bool", value=value)

    def p(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def block(self, *parts):
        return self.node("block", statements=list(parts))

    def branch(self, cond, yes, no=()):
        return self.node("if", condition=cond, then_block=self.block(*yes), else_block=self.block(*no))

    def put(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def let(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def low(self, value):
        return self.node("size_low_i32", value=value)

    def extend_word(self, value):
        return self.node("size_from_u32", value=value)

    def get(self, record, field):
        return self.node("record_get", value=record, field=field)

    def apply(self, function, *args):
        return self.node("call", function=function, args=list(args))

    def record(self, name, fields):
        parts = [self.node("record_field", name=key, ty=ty) for key, ty in fields]
        return self.node("record_type", name=name, fields=parts), parts

    def make(self, record, fields):
        return self.node("record_value", record=record, fields=[
            dict(field=field, value=value) for field, value in fields])


def rounder(e):
    n, r, i, b, z = e.node, e.read, e.integer, e.binary, e.z

    rounded, (known, encoded) = e.record("RoundedCents", (("known", "bool"), ("bits", "size")))
    high, low = e.p("high_bits", "i32"), e.p("low_bits", "i32")
    exponent = e.let("exponent", "i32", b("bit_and", b("logical_shift_right", r(high), i(20)), i(2047)))
    negative = e.let("negative", "bool", b("less_than", r(high), i(0)))
    valid = e.let("known", "bool", e.truth(True))
    magnitude = e.let("magnitude", "size", z(0))

    fraction_high = e.extend_word(b("bit_and", r(high), i((1 << 20) - 1)))
    fraction = b("size_add", b("size_multiply", fraction_high, z(1 << 32)), e.extend_word(r(low)))
    significand = b("size_add", z(1 << 52), fraction)
    scaled = e.let("scaled_significand", "size", b("size_multiply", significand, z(25)))

    def power_of_two(shift):
        return b("size_shift_right", z(LIMIT), b("size_subtract", z(63), shift))

    right = e.let("right_shift", "size", e.extend_word(b("subtract", i(1073), r(exponent))))
    unit = e.let("fence", "size", power_of_two(r(right)))
    whole = e.let("whole", "size", b("size_shift_right", r(scaled), r(right)))
    remainder = e.let("remainder", "size", b("size_subtract", r(scaled), b("size_multiply", r(whole), r(unit))))
    half = e.let("half", "size", b("size_shift_right", r(unit), z(1)))
    odd = b("equal", b("bit_and", e.low(r(whole)), i(1)), i(1))
    ties_odd = b("and", b("size_equal", r(half), r(remainder)), odd)
    round_up = b("or", b("size_less_than", r(half), r(remainder)), ties_odd)
    from_fraction = [right, unit, whole, remainder, half,
        e.branch(round_up, [e.put(whole, b("size_add", r(whole), z(1)))]),
        e.put(magnitude, r(whole))]

    left = e.let("left_shift", "size", e.extend_word(b("subtract", r(exponent), i(1073))))
    cap = e.let("signed_limit", "size", z(LIMIT - 1))
    max_unshifted = b("size_shift_right", r(cap), r(left))

    def fail():
        return e.put(valid, e.truth(False))

    from_integer = [left, cap, e.branch(r(negative), [e.put(cap, z(LIMIT))]),
        e.branch(b("size_less_than", r(left), z(64)), [
            e.branch(b("size_less_than", max_unshifted, r(scaled)), [fail()],
                     [e.put(magnitude, b("size_multiply", r(scaled), power_of_two(r(left))))]),
        ], [fail()])]

    normal = e.branch(b("less_than", i(1014), r(exponent)), [scaled, e.branch(
        b("less_than", r(exponent), i(1073)), from_fraction, from_integer)])
    classify = e.branch(b("equal", r(exponent), i(2047)), [fail()], [normal])
    apply_sign = e.branch(r(negative), [e.put(magnitude, b("size_subtract", z(0), r(magnitude)))])
    convert = n("function", name="round_binary64_cents", params=[high, low], returns={"record":rounded},
                body=e.block(exponent, negative, valid, magnitude, classify, apply_sign),
                result=e.make(rounded, [(known, r(valid)), (encoded, r(magnitude))]))
    return convert, rounded, known, encoded


def add_signed(e):
    n, r, b, z = e.node, e.read, e.binary, e.z
    wide, (high_field, low_field) = e.record("Signed128", (("hi", "size"), ("lo", "size")))
    current_hi, current_lo = e.p("hi", "size"), e.p("lo", "size")
    delta = e.p("cents", "size")
    sum_lo = e.let("sum_lo", "size", b("size_add", r(current_lo), r(delta)))
    sum_hi = e.let("sum_hi", "size", r(current_hi))
    sign_extend = e.branch(b("size_less_than", z(LIMIT - 1), r(delta)),
                           [e.put(sum_hi, b("size_subtract", r(sum_hi), z(1)))])
    carry = e.branch(b("size_less_than", r(sum_lo), r(current_lo)),
                     [e.put(sum_hi, b("size_add", r(sum_hi), z(1)))])
    add = n("function", name="add_signed_cents", params=[current_hi, current_lo, delta], returns={"record": wide},
            body=e.block(sum_lo, sum_hi, sign_extend, carry),
            result=e.make(wide, [(high_field, r(sum_hi)), (low_field, r(sum_lo))]))

    def packed(value):
        return {"size": str(value)}

    samples = [
        (0, 0, LIMIT - 1, 0, LIMIT - 1), (0, LIMIT - 1, LIMIT - 1, 0, MASK - 1),
        (0, MASK - 1, 2, 1, 0), (1, 0, MASK, 0, MASK),
        (0, 0, LIMIT, MASK, LIMIT), (MASK, LIMIT, LIMIT, MASK, 0),
        (MASK, 0, MASK, MASK - 1, MASK), (MASK - 1, MASK, 1, MASK, 0),
        (MASK, 0, LIMIT - 1, MASK, LIMIT - 1), (MASK, LIMIT - 1, LIMIT - 1, MASK, MASK - 1),
        (MASK, MASK - 1, 2, 0, 0),
    ]
    for a, c, d, hi, lo in samples:
        n("requirement", statement="Sign extension and carry maintain the exact signed128 bit pattern.",
          targets=[add], retained=True, inputs=[packed(a), packed(c), packed(d)],
          expected_result={"record": wide, "fields": {str(high_field): packed(hi), str(low_field): packed(lo)}})
    return add, wide, high_field, low_field


def output_word(e):
    n, r, i, b, z = e.node, e.read, e.integer, e.binary, e.z
    output, offset, word = e.p("output", "byte_output"), e.p("offset", "size"), e.p("word", "size")
    position = e.p("byte", "size")
    shifted = b("size_shift_right", r(word), b("size_multiply", r(position), z(8)))
    out_index = b("size_add", r(offset), r(position))
    write = n("view_write_byte", view=r(output), index=out_index, value=b("bit_and", e.low(shifted), i(255)))
    store = n("for_range", index=position, start=z(0), end=z(8), body=e.block(n("discard", value=write)))
    return n("function", name="write_cents_word", params=[output, offset, word], returns="i32",
             body=e.block(store), result=i(0))


def build_numeric(e):
    transform = rounder(e)
    accumulate = add_signed(e)
    write = output_word(e)
    convert, rounded, known, encoded = transform
    n, r, b, i, z = e.node, e.read, e.binary, e.integer, e.z
    high, low = e.p("high", "i32"), e.p("low", "i32")
    out = e.p("cents", "byte_output")
    status = e.let("status", "i32", i(64))
    value = e.let("rounded", {"record":rounded}, e.apply(convert, r(high), r(low)))
    fits = b("size_equal", n("view_len", view=r(out)), z(8))
    write_result = n("discard", value=e.apply(write, r(out), z(0), e.get(r(value), encoded)))
    success = e.branch(e.get(r(value), known), [write_result, e.put(status, i(0))], [e.put(status, i(65))])
    entry = n("function", name="decode_cents", params=[high,low,out], returns="i32",
              body=e.block(status,e.branch(fits,[value,success])), result=r(status))
    export = n("c_export", symbol="decode_cents", function=entry,
               signature=dict(params=["u32","u32","mutable_u8_bytes"],returns="i32"))

    import math
    import struct

    samples = (0.0, -0.0, 1.25, -143.05, 0.015, 2.675, 0.125, -0.125, 0.375, -0.375,
               math.nextafter(0.125, 0), math.nextafter(0.125, math.inf),
               math.ldexp(1.0, -1074), float(LIMIT / 100), math.nextafter(LIMIT / 100, 0),
               -(2.0**56), -math.inf, math.inf, math.nan)
    for sample in samples:
        hi, lo = struct.unpack(">II", struct.pack(">d", sample))
        initial = [129] * 8
        try:
            expected = list(cents_from_float(sample).to_bytes(8, "little", signed=True))
            expected_status = 0
        except (OverflowError, ValueError):
            expected, expected_status = initial, 65
        n("requirement", statement="Round the stored binary64 rational or preserve the output on rejection.",
          targets=[export], retained=True, inputs=[signed_word(hi,32),signed_word(lo,32),
                                                   {"output":{"initial":initial,"expected":expected}}],
          expected_result=expected_status)
    n("requirement", statement="The cents output requires exactly one 64-bit word.",
      targets=[export], retained=True, inputs=[0,0,{"output":{"initial":[1],"expected":[1]}}],
      expected_result=64)
    public = [convert, accumulate[0], write, entry]
    n("module", name="numeric", functions=public, exports=public)
    return transform, accumulate, write
