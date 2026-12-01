"""Build and link the portable SHA-256 module with ordinary Kernel operations."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from benchmarks.support import GraphEdits, ROOT, call


INITIAL = (
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
)
ROUND_CONSTANTS = (
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
    0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
    0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
    0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
    0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
    0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
    0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
)
MAX_FILE = 1 << 30


def signed(value):
    return value if value < 1 << 31 else value - (1 << 32)


class Edits(GraphEdits):
    def size(self, value):
        return self.node("size", value=value)

    def flag(self, value):
        return self.node("bool", value=value)

    def let(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def param(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def block(self, *statements):
        return self.node("block", statements=list(statements))

    def assign(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def cond(self, ty, condition, yes, no):
        return self.node("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def fn(self, name, params, ty, result, *statements):
        return self.node("function", name=name, params=list(params), returns=ty,
                         body=self.block(*statements), result=result)

    def invoke(self, function, *arguments):
        return self.node("call", function=function, args=list(arguments))

    def field(self, value, field):
        return self.node("record_get", value=value, field=field)

    def rewrite(self, record, value, *changes):
        return self.node("record_update", record=record, base=value,
                         fields=[dict(field=field, value=new) for field, new in changes])

    def empty(self):
        return self.node("byte_view_literal", bytes=[])

    def count(self, view):
        return self.node("view_len", view=view)

    def within(self, index, start, end, *statements):
        return self.node("for_range", index=index, start=self.size(start),
                         end=self.size(end), body=self.block(*statements))


def module(compiler, target):
    e = Edits()
    n, read, b = e.node, e.read, e.binary
    i32, size = e.integer, e.size

    def add(*values):
        now, *rest = values
        for other in rest:
            now = b("add", now, other)
        return now

    def xor(*values):
        now, *rest = values
        for other in rest:
            now = b("bit_xor", now, other)
        return now

    def bit32(value):
        return n("size_low_i32", value=value)

    def widen(value):
        return n("size_from_u32", value=value)

    def equal(left, right):
        return b("equal", left, right)

    words = [n("record_field", name=f"h{index}", ty="i32") for index in range(8)]
    count_field = n("record_field", name="input_bytes", ty="size")
    phase_field = n("record_field", name="phase", ty="i32")
    state_record = n("record_type", name="sha256_state", fields=[*words, count_field, phase_field])
    state_type = {"record": state_record}

    seed_values = [*(i32(signed(k)) for k in INITIAL), size(0), i32(0)]
    initial = n("record_value", record=state_record, fields=[
        dict(field=field, value=value) for field, value in zip([*words, count_field, phase_field], seed_values)])
    start = e.fn("sha256_start", (), state_type, initial)

    # Ch and Maj express per-bit carries using widened add and XOR.
    x, y, z = (e.param(name, "i32") for name in "xyz")
    pair_sum = b("size_add", widen(read(x)), widen(xor(read(y), read(z))))
    pair_bits = widen(xor(read(x), read(y), read(z)))
    and_xy = bit32(b("size_shift_right", b("size_subtract", pair_sum, pair_bits), size(1)))
    choose = e.fn("sha256_choose", (x, y, z), "i32", xor(read(z), and_xy))

    x, y, z = (e.param(name, "i32") for name in "xyz")
    triple = b("size_add", b("size_add", widen(read(x)), widen(read(y))), widen(read(z)))
    carries = b("size_subtract", triple, widen(xor(read(x), read(y), read(z))))
    majority = e.fn("sha256_majority", (x, y, z), "i32", bit32(b("size_shift_right", carries, size(1))))

    def sigma(name, first, second, third, *, shift=False):
        value = e.param("word", "i32")
        turn = lambda bits: b("rotate_left", read(value), i32(32 - bits))
        last = b("logical_shift_right", read(value), i32(third)) if shift else turn(third)
        return e.fn(name, (value,), "i32", xor(turn(first), turn(second), last))

    small0 = sigma("sha256_schedule0", 7, 18, 3, shift=True)
    small1 = sigma("sha256_schedule1", 17, 19, 10, shift=True)
    large0 = sigma("sha256_round0", 2, 13, 22)
    large1 = sigma("sha256_round1", 6, 11, 25)

    data = e.param("fragment", "byte_view")
    bit_length, position = e.param("bit_length", "size"), e.param("position", "size")
    padding = e.param("padding", "i32")
    available = e.let("available_bytes", "size", e.count(read(data)))
    is_data = b("size_less_than", read(position), read(available))
    data_byte = n("view_byte", view=read(data), index=read(position))
    first_padding = b("and", equal(read(padding), i32(1)), b("size_equal", read(position), read(available)))
    length_in_block = b("or", equal(read(padding), i32(2)), b("size_less_than", read(available), size(56)))
    at_length = b("and", length_in_block,
        e.cond("bool", b("size_less_than", read(position), size(56)), e.flag(False), e.flag(True)))
    shift = b("size_multiply", b("size_subtract", size(63), read(position)), size(8))
    length_bits = e.let("length_bits", "i32", bit32(b("size_shift_right", read(bit_length), shift)))
    low_byte = b("subtract", read(length_bits),
                 b("multiply", b("logical_shift_right", read(length_bits), i32(8)), i32(256)))
    result = e.cond("i32", is_data, data_byte,
                    e.cond("i32", first_padding, i32(128), e.cond("i32", at_length, low_byte, i32(0))))
    byte_at = e.fn("sha256_padded_byte", (data, bit_length, position, padding), "i32",
                   result, available, length_bits)

    # Compress one 64-byte block. The first 16 schedule words can come directly
    # from a full input view or from the padded final block.
    prior = e.param("state", state_type)
    fragment = e.param("fragment", "byte_view")
    mode = e.param("padding", "i32")
    rolling = [e.let(name, "i32", e.field(read(prior), field)) for name, field in zip("abcdefgh", words)]
    a, bb, c, d, ff0, ff1, ff2, h = rolling
    schedule = n("array", name="schedule", ty="i32", elements=[i32(0)], repeat=64, inline=True)
    stored = e.let("stored_schedule_word", "bool", e.flag(True))
    index = e.param("round", "size")
    round_number = e.let("round_index", "i32", bit32(read(index)))
    bit_count = e.let("bit_count", "size", b("size_multiply", e.field(read(prior), count_field), size(8)))

    def offset_in_block(byte):
        return b("size_add", b("size_multiply", read(index), size(4)), size(byte))

    packed = add(*(
        b("multiply", e.invoke(byte_at, read(fragment), read(bit_count), offset_in_block(byte), read(mode)),
          i32(1 << (24 - 8 * byte)))
        for byte in range(4)
    ))
    direct = n("view_word", view=read(fragment), index=offset_in_block(0), format="u32_be", on_short=0)
    first_words = e.cond("i32", equal(read(mode), i32(0)), direct, packed)

    def previous(delta):
        return n("load_element", array=schedule,
                 index=b("subtract", read(round_number), i32(delta)), otherwise=i32(0))

    extended = add(previous(16), e.invoke(small0, previous(15)), previous(7), e.invoke(small1, previous(2)))
    message = e.let("message_word", "i32", e.cond("i32", b("size_less_than", read(index), size(16)),
                                                first_words, extended))
    save_word = n("store_element", array=schedule, index=read(round_number), value=read(message), status=stored)
    round_constant = n("i32_table", index=read(round_number), values=list(map(signed, ROUND_CONSTANTS)), default=0)
    t1 = e.let("t1", "i32", add(read(h), e.invoke(large1, read(ff0)),
            e.invoke(choose, read(ff0), read(ff1), read(ff2)), round_constant, read(message)))
    t2 = e.let("t2", "i32", add(e.invoke(large0, read(a)), e.invoke(majority, read(a), read(bb), read(c))))
    rounds = e.within(index, 0, 64, round_number, message, save_word, t1, t2,
        e.assign(h, read(ff2)), e.assign(ff2, read(ff1)), e.assign(ff1, read(ff0)),
        e.assign(ff0, add(read(d), read(t1))), e.assign(d, read(c)), e.assign(c, read(bb)),
        e.assign(bb, read(a)), e.assign(a, add(read(t1), read(t2))))
    digest = e.rewrite(state_record, read(prior), *(
        (field, add(e.field(read(prior), field), read(value))) for field, value in zip(words, rolling)))
    compress = e.fn("sha256_compress", (prior, fragment, mode), state_type, digest,
                    *rolling, schedule, stored, bit_count, rounds)

    prior = e.param("state", state_type)
    fragment = e.param("block", "byte_view")
    count = e.let("block_bytes", "size", e.count(read(fragment)))
    seed = e.let("state_with_length", state_type, e.rewrite(state_record, read(prior),
        (count_field, b("size_add", e.field(read(prior), count_field), read(count)))))
    def is_open(state):
        return equal(e.field(read(state), phase_field), i32(0))

    valid = b("and", is_open(prior), b("and", b("size_less_than", read(count), size(65)),
          b("size_less_than", e.field(read(seed), count_field), size(1 << 61))))
    padded_last = e.let("first_padding_block", state_type,
                        e.invoke(compress, read(seed), read(fragment), i32(1)))
    final_state = e.cond("bool", b("size_less_than", read(count), size(56)), e.flag(False), e.flag(True))
    padding_result = e.cond(state_type, final_state,
                          e.invoke(compress, read(padded_last), e.empty(), i32(2)), read(padded_last))
    padded = e.let("tail_digest", state_type,
                   e.rewrite(state_record, padding_result, (phase_field, i32(1))))
    closed = e.let("updated", state_type, read(seed))
    full_block = b("size_equal", read(count), size(64))
    branch = n("if", condition=full_block,
        then_block=e.block(e.assign(closed, e.invoke(compress, read(seed), read(fragment), i32(0)))),
        else_block=e.block(padded_last, padded, e.assign(closed, read(padded))))
    perform = n("if", condition=valid, then_block=e.block(branch),
        else_block=e.block(e.assign(closed, e.rewrite(state_record, read(prior), (phase_field, i32(2))))))
    absorb = e.fn("sha256_absorb_block", (prior, fragment), state_type, read(closed), count, seed, closed, perform)

    prior = e.param("state", state_type)
    finish = e.fn("sha256_finish", (prior,), state_type,
        e.cond(state_type, is_open(prior), e.invoke(absorb, read(prior), e.empty()), read(prior)))
    prior = e.param("state", state_type)
    ready = e.fn("sha256_ready", (prior,), "bool", equal(e.field(read(prior), phase_field), i32(1)))
    prior = e.param("state", state_type)
    part = e.param("index", "i32")
    value = i32(0)
    for idx in reversed(range(8)):
        value = e.cond("i32", equal(read(part), i32(idx)), e.field(read(prior), words[idx]), value)
    output_word = e.fn("sha256_word", (prior, part), "i32",
        e.cond("i32", e.invoke(ready, read(prior)), value, i32(0)))
    exported = [start, absorb, finish, ready, output_word]
    helpers = [choose, majority, small0, small1, large0, large1, byte_at, compress]
    n("module", name="sha256", functions=exported + helpers, exports=exported, opaque_records=[state_record])
    e.commit(compiler, target)
    return len(e.requests) - 1


def component(compiler, module_file):
    e = Edits()
    n, read, b = e.node, e.read, e.binary
    integer = e.integer
    state_id, start, update, finish, ready, word, report = range(4000, 4007)
    state_type = {"record": state_id}
    source = e.param("input", "path")
    status = e.let("status", "i32", integer(0))
    state = e.param("state", state_type)
    block = e.param("block", "byte_view")
    pass_file = n("fold_file", path=read(source), stdin_max_bytes=MAX_FILE, initial=e.invoke(start),
        state=state, block={"binding": block, "width":64}, update=e.invoke(update, read(state), read(block)),
        status=status, max_buffer_bytes=32768)
    completed = e.let("blocks", state_type, pass_file)
    value = e.let("digest", state_type, e.invoke(finish, read(completed)))
    buffer = n("byte_buffer", name="hexadecimal_digest")
    index = e.param("word_index", "size")
    digest_word = e.let("digest_word", "i32", e.invoke(word, read(value), n("size_low_i32", value=read(index))))
    digit = e.param("nibble_index", "size")
    nibble = n("size_low_i32", value=read(digit))
    shift = b("multiply", b("subtract", integer(7), nibble), integer(4))
    shifted = e.let("shifted", "i32", b("logical_shift_right", read(digest_word), shift))
    low = b("subtract", read(shifted),
            b("multiply", b("logical_shift_right", read(shifted), integer(4)), integer(16)))
    ascii = n("i32_table", index=low, values=list(b"0123456789abcdef"), default=0)
    emit = e.within(digit, 0, 8, shifted, n("append_byte", buffer=buffer, value=ascii))
    write_digest = e.within(index, 0, 8, digest_word, emit)
    complete = e.block(buffer, write_digest, n("append_text", buffer=buffer, text="\n"),
                       n("write_stream", buffer=buffer, stream="stdout"))
    if_ready = n("if", condition=e.invoke(ready, read(value)), then_block=complete,
                 else_block=e.block(e.assign(status, integer(65))))
    report_result = n("if", condition=b("equal", read(status), integer(0)),
                      then_block=e.block(value, if_ready), else_block=e.block())
    entry = e.fn("sha256_file", (source,), "i32", e.invoke(report, read(status)),
                 status, completed, report_result)
    help_text = "Usage: sha256-file INPUT\n"
    n("command_line", entry=entry, help=help_text)
    n("requirement", statement="Read only the explicit input with a bounded budget.",
      targets=[entry], retained=True, allowed_file_effects=[dict(parameter=source, effect="read")],
      file_read_limits=[dict(parameter=source, max_bytes=MAX_FILE, scope=scope)
                        for scope in ("per_read", "per_invocation")])

    samples = [b"", b"abc",
               *(bytes((value * 17 + 5) % 256 for value in range(length))
                 for length in (1, 55, 56, 63, 64, 65, 119, 120, 128, 193))]
    for sample in samples:
        expected = sha256(sample).hexdigest() + "\n"
        n("requirement", statement=f"Hash a {len(sample)}-byte file with standard padding.",
          targets=[entry], retained=True,
          argv=["input"], exit_code=0, files={"setup":{"input":list(sample)}},
          streams={"stdout": expected, "stderr":""})
    for sample in (b"", samples[-1]):
        n("requirement", statement=f"Hash a {len(sample)}-byte stream through EOF.",
          targets=[entry], retained=True, argv=["-"], exit_code=0,
          streams={"stdout":sha256(sample).hexdigest()+"\n","stderr":"","stdin":list(sample)})
    n("requirement", statement="Return no hash if the input could not be opened.",
      targets=[entry], retained=True, argv=["missing"], exit_code=74,
      streams={"stdout":"", "stderr":'{"error":"io_failed"}\n'})

    def source_pin(path, name):
        response, out = call(compiler, path, "overview", dict(view="module_pin", module=name))
        assert not response["isError"], out
        return dict(snapshot=path.name, scope=out["scope"], sha256=out["sha256"])

    pinned = [
        dict(module="sha256", source=source_pin(module_file, "sha256"), bindings={
            state_id: dict(kind="return_record", function="sha256_start"),
            start: dict(kind="function", name="sha256_start"),
            update: dict(kind="function", name="sha256_absorb_block"),
            finish: dict(kind="function", name="sha256_finish"),
            ready: dict(kind="function", name="sha256_ready"),
            word: dict(kind="function", name="sha256_word"),
        }),
        dict(module="cli_io", source=source_pin(ROOT/"stdlib/io.spg.json", "cli_io"), bindings={
             report: dict(kind="function", name="report_io_status"),
        }),
    ]
    return dict(format=1, dependencies=pinned, entry=entry,
                nodes={str(index): op["node"] for index, op in enumerate(e.requests[1:], 1)})


def write_snapshot(destination, config):
    header = json.dumps({key:value for key,value in config.items() if key != "nodes"}, indent=2)
    rows = [
        "    " + json.dumps(key) + ": " + json.dumps(value, separators=(",", ":"))
        for key,value in config["nodes"].items()
    ]
    destination.write_text(header[:-2] + ',\n  "nodes": {\n' + ",\n".join(rows) + "\n  }\n}\n")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("work", type=Path)
    args = parser.parse_args()
    module_file = args.work / "sha256.spg.json"
    assert not module_file.exists()
    print("Module operations", module(args.compiler, module_file))
    snapshot = json.loads(module_file.read_bytes())
    write_snapshot(module_file, snapshot)
    write_snapshot(args.work/"digest.component.json", component(args.compiler, module_file))


if __name__=="__main__":
    main()
