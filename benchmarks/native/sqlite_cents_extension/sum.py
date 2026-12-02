"""Expose the existing wide addition and a checked final narrowing."""
from benchmarks.native.parquet_cents.numeric import LIMIT, MASK


def sum_exports(e, accumulate, write):
    add, wide, hi, lo = accumulate
    n, r, b, i, z = e.node, e.read, e.binary, e.integer, e.z

    def store(destination, offset, value):
        return n("discard", value=e.apply(write, r(destination), z(offset), value))

    def register(name, inputs, width, calculate, check_result):
        output = e.p("output", "byte_output")
        status = e.let("status", "i32", i(64))
        fits = b("size_equal", n("view_len", view=r(output)), z(width))
        body = e.block(status, e.branch(fits, calculate(output, status)))
        function = n("function", name=name, params=[*inputs, output], returns="i32",
                     body=body, result=r(status))
        export = n("c_export", symbol=name, function=function,
                   signature=dict(params=["size"] * len(inputs) + ["mutable_u8_bytes"], returns="i32"))
        for values, result in check_result:
            initial = [41] * width
            n("requirement", statement=f"Preserve the checked result of {name}", targets=[export],
              retained=True, expected_result=65 if result is None else 0,
              inputs=[*[{"size": str(value)} for value in values],
                      {"output": {"initial": initial, "expected": initial if result is None else result}}])
        short = [41] * (width - 1)
        n("requirement", statement=f"Refuse an incorrect output width in {name}", targets=[export],
          retained=True, expected_result=64, inputs=[*[{"size": 0} for _ in inputs],
                                                     {"output": {"initial": short, "expected": short}}])
        return function

    high, low, next_value = [e.p(key, "size") for key in ("high", "low", "delta")]

    def step(output, status):
        updated = e.let("updated", {"record": wide}, e.apply(add, r(high), r(low), r(next_value)))
        return [updated, store(output, 0, e.get(r(updated), hi)),
                store(output, 8, e.get(r(updated), lo)), e.put(status, i(0))]

    def words(high, low):
        return list(high.to_bytes(8, "little") + low.to_bytes(8, "little"))

    advance = register("cents_sum_step", [high, low, next_value], 16, step, [
        ((0, LIMIT - 1, 1), words(0, LIMIT)),
        ((MASK, LIMIT, MASK), words(MASK, LIMIT - 1)),
        ((0, MASK, 1), words(1, 0)),
        ((0, 0, MASK), words(MASK, MASK)),
    ])

    high, low = [e.p(key, "size") for key in ("high", "low")]

    def finish(output, status):
        nonnegative = b("and", b("size_equal", r(high), z(0)), b("size_less_than", r(low), z(LIMIT)))
        negative = b("and", b("size_equal", r(high), z(MASK)),
                     b("size_less_than", z(LIMIT - 1), r(low)))
        return [e.branch(b("or", nonnegative, negative),
                         [store(output, 0, r(low)), e.put(status, i(0))], [e.put(status, i(65))])]

    finish_checks = [
        ((0, LIMIT - 1), list((LIMIT - 1).to_bytes(8, "little"))),
        ((MASK, LIMIT), list(LIMIT.to_bytes(8, "little"))),
        ((0, LIMIT), None),
        ((MASK, LIMIT - 1), None),
    ]
    descend = register("cents_sum_finish", [high, low], 8, finish, finish_checks)
    n("module", name="checked_sum", functions=[advance, descend], exports=[advance, descend])
