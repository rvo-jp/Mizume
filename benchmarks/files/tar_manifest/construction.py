"""Construct the source-tar manifest tool through Kernel edit operations."""

from argparse import ArgumentParser
import json
from pathlib import Path

from benchmarks.support import GraphEdits
from .fixtures import conditions


BLOCK = 512
MAX_MEMBERS = 8192
MAX_EXTENT = 1 << 30
MAX_TRAILER = 16 * 1024
MAX_READ = 5 << 20
PAX_PREFIX = b"52 comment="
PAX_LENGTH = len(PAX_PREFIX) + 40 + 1


class Edits(GraphEdits):
    def size(self, value):
        return self.node("size", value=value)

    def flag(self, value):
        return self.node("bool", value=value)

    def binding(self, name, ty, value):
        return self.node("let", name=name, ty=ty, value=value)

    def assign(self, binding, value):
        return self.node("set", binding=binding, value=value)

    def parameter(self, name, ty):
        return self.node("parameter", name=name, ty=ty)

    def body(self, *operations):
        return self.node("block", statements=list(operations))

    def branch(self, condition, when_true, when_false=()):
        return self.node("if", condition=condition, then_block=self.body(*when_true),
                         else_block=self.body(*when_false))

    def select(self, ty, condition, when_true, when_false):
        return self.node("if_value", returns=ty, condition=condition,
                         when_true=when_true, when_false=when_false)

    def both(self, first, second, *others):
        now = self.binary("and", first, second)
        for other in others:
            now = self.binary("and", now, other)
        return now

    def either(self, first, second):
        return self.binary("or", first, second)

    def negate(self, term):
        return self.select("bool", term, self.flag(False), self.flag(True))

    def literal(self, value):
        return self.node("byte_view_literal", bytes=list(value))

    def view(self, buffer, *, writable=False):
        return self.node("buffer_view", buffer=buffer, writable=writable)

    def slice(self, buffer, first, end):
        return self.node("view_slice", view=self.view(buffer), start=self.size(first), end=self.size(end))

    def read_at(self, name, region, position, length):
        return self.node("byte_buffer", name=name, range=dict(input=region, offset=position, length=length))

    def invoke(self, function, *parameters):
        return self.node("call", function=function, args=list(parameters))

    def return_field(self, value, field):
        return self.node("record_get", value=value, field=field)

    def record(self, definition, *entries):
        return self.node("record_value", record=definition, fields=[
            dict(field=field, value=value) for field, value in entries])


def build(compiler, folder):
    e = Edits()
    n, v, b = e.node, e.read, e.binary
    size, integer = e.size, e.integer
    u8 = lambda view, index: n("view_byte", view=view, index=index)
    count = lambda value: n("view_len", view=value)

    def equal_size(left, right):
        return b("size_equal", left, right)

    def below(left, right):
        return b("size_less_than", left, right)

    def add(left, right):
        return b("size_add", left, right)

    def sub(left, right):
        return b("size_subtract", left, right)

    def eq(left, right):
        return b("equal", left, right)

    def find(view, ranges):
        return n("view_find", view=view, start=size(0), ranges=ranges)

    def all_bytes(view, length, disallowed):
        return equal_size(find(view, disallowed), length)

    def octal_reader():
        numeric_field = n("record_field", name="value", ty="size")
        phase_field = n("record_field", name="phase", ty="i32")
        declaration = n("record_type", name="tar_octal", fields=[numeric_field, phase_field])
        ty = dict(record=declaration)
        text = e.parameter("text", "byte_view")
        state, byte = e.parameter("state", ty), e.parameter("byte", "i32")

        def phase():
            return e.return_field(v(state), phase_field)

        def number():
            return e.return_field(v(state), numeric_field)

        def value(next_value, next_phase):
            return e.record(declaration, (numeric_field, next_value), (phase_field, next_phase))

        def char_is(character):
            return eq(v(byte), integer(character))

        octal_digit = e.both(e.negate(b("less_than", v(byte), integer(48))),
                             b("less_than", v(byte), integer(56)))
        write_digit = e.both(octal_digit, b("less_than", phase(), integer(2)))
        digit = n("size_from_u32", value=b("subtract", v(byte), integer(48)))
        accumulate = value(add(b("size_multiply", number(), size(8)), digit), integer(1))
        space_before_digits = e.both(eq(phase(), integer(0)), char_is(32))
        ending = e.both(e.either(char_is(0), char_is(32)),
                        e.either(eq(phase(), integer(1)), eq(phase(), integer(2))))
        otherwise = e.select(ty, space_before_digits, v(state),
                            e.select(ty, ending, value(number(), integer(2)),
                                     value(number(), integer(3))))
        result = n("fold_view", view=v(text), initial=value(size(0), integer(0)), state=state,
                   byte=byte, update=e.select(ty, write_digit, accumulate, otherwise))
        function = n("function", name="parse_tar_octal", params=[text], returns=ty,
                     body=e.body(), result=result)
        return function, ty, numeric_field, phase_field

    parse, octal_type, field_value, field_phase = octal_reader()
    source, destination = e.parameter("archive", "path"), e.parameter("output", "path")
    status = e.binding("status", "i32", integer(0))
    offset = e.binding("offset", "size", size(0))
    members = e.binding("members", "size", size(0))
    finished = e.binding("terminated", "bool", e.flag(False))
    manifest = n("byte_buffer", name="manifest")
    extent = e.parameter("extent", "size")
    scope_body = []
    path = v(source)
    scope = e.next_id
    assert n("with_file_input", path=path, extent=extent, body=scope+1) == scope
    n("block", statements=scope_body)

    def fail():
        return e.assign(status, integer(65))

    def sum_view(view):
        accumulator = e.parameter("total", "i32")
        byte = e.parameter("byte", "i32")
        return n("fold_view", view=view, initial=integer(0), state=accumulator, byte=byte,
                 update=b("add", v(accumulator), v(byte)))

    def numeric(binding):
        return e.return_field(v(binding), field_value)

    def parsed(binding):
        return e.both(
            e.negate(b("less_than", e.return_field(v(binding), field_phase), integer(1))),
            b("less_than", e.return_field(v(binding), field_phase), integer(3)),
        )

    def append_text(text):
        return n("append_text", buffer=manifest, text=text)

    def append_number(value):
        return n("append_size", buffer=manifest, value=value)

    def append_span(view, length):
        start = e.binding("start", "size", count(e.view(manifest)))
        reserve = n("append_repeated_byte", buffer=manifest, value=integer(0),
                    count=n("size_low_i32", value=length()))
        copied = n("view_copy", source=view(), output=e.view(manifest, writable=True), offset=v(start))
        return (start, reserve, e.branch(e.negate(copied), (fail(),)))

    def write_row(prefix_length, name_length, header, kind, mode, payload_size):
        length = e.binding("display_name_bytes", "size", v(name_length))
        final_char = u8(e.slice(header, 0, 100), sub(v(name_length), size(1)))
        trim = e.branch(e.both(eq(v(kind), integer(ord("5"))), eq(final_char, integer(47))),
                        (e.assign(length, sub(v(name_length), size(1))),))
        prefix = append_span(
            lambda: n("view_slice", view=e.view(header), start=size(345), end=add(size(345), v(prefix_length))),
            lambda: v(prefix_length))
        name = append_span(
            lambda: n("view_slice", view=e.view(header), start=size(0), end=v(length)),
            lambda: v(length))
        row = [
            n("append_byte", buffer=manifest, value=v(kind)), append_text("\t"),
            append_number(numeric(mode)), append_text("\t"), append_number(numeric(payload_size)),
            append_text("\t"),
            e.branch(below(size(0), v(prefix_length)), (*prefix, append_text("/"))),
            *name, append_text("\n"),
            e.assign(members, add(v(members), size(1))),
        ]
        return (length, trim,
                e.branch(below(size(0), v(length)), tuple(row), (fail(),)))

    left = e.binding("remaining", "size", sub(v(extent), v(offset)))
    header = e.read_at("header", scope, v(offset), size(BLOCK))
    is_zero = all_bytes(e.view(header), size(BLOCK), [[1, 255]])
    tail = e.read_at("tar_padding", scope, v(offset), v(left))
    correct_tail = all_bytes(e.view(tail), v(left), [[1, 255]])
    padding = e.branch(
        e.both(e.negate(below(v(left), size(2 * BLOCK))), below(v(left), size(MAX_TRAILER + 1))),
        (tail, e.branch(correct_tail, (e.assign(finished, e.flag(True)),), (fail(),))),
        (fail(),),
    )

    def octal_at(name, first, end):
        return e.binding(name, octal_type, e.invoke(parse, e.slice(header, first, end)))

    mode = octal_at("mode", 100, 108)
    data_size = octal_at("payload_bytes", 124, 136)
    checksum = octal_at("stored_header_checksum", 148, 156)
    actual_checksum = n("size_from_u32", value=b("add", integer(8 * 32),
        b("add", sum_view(e.slice(header, 0, 148)), sum_view(e.slice(header, 156, BLOCK)))))
    magic = n("view_equal", left=e.slice(header, 257, 265), right=e.literal(b"ustar\x0000"))
    rounded = e.binding("aligned_payload_bytes", "size",
        b("size_multiply", b("size_shift_right", add(numeric(data_size), size(511)), size(9)), size(BLOCK)))
    magic_and_lengths = e.both(
        magic, parsed(mode), parsed(data_size), parsed(checksum),
        equal_size(actual_checksum, numeric(checksum)), below(numeric(mode), size(4096)),
        e.negate(below(sub(v(left), size(BLOCK)), v(rounded))),
    )

    raw_kind = e.binding("stored_type", "i32", u8(e.view(header), size(156)))
    kind = e.binding("type", "i32", e.select("i32", eq(v(raw_kind), integer(0)), integer(48), v(raw_kind)))
    name_bytes = e.binding("name_bytes", "size", find(e.slice(header, 0, 100), [[0, 0]]))
    prefix_bytes = e.binding("prefix_bytes", "size", find(e.slice(header, 345, 500), [[0, 0]]))
    name_span = n("view_slice", view=e.view(header), start=size(0), end=v(name_bytes))
    prefix_span = n("view_slice", view=e.view(header), start=size(345), end=add(size(345), v(prefix_bytes)))
    path_rules = e.both(
        below(v(members), size(MAX_MEMBERS)), below(size(0), v(name_bytes)),
        all_bytes(name_span, v(name_bytes), [[0, 31], [127, 255]]),
        all_bytes(prefix_span, v(prefix_bytes), [[0, 31], [127, 255]]),
    )
    usable_member = e.either(eq(v(kind), integer(48)),
                             e.both(eq(v(kind), integer(53)), equal_size(numeric(data_size), size(0))))
    render = e.branch(usable_member, (
        name_bytes, prefix_bytes,
        e.branch(path_rules, write_row(prefix_bytes, name_bytes, header, kind, mode, data_size),
                 (fail(),))),
        (fail(),))

    pax = e.read_at("git_pax", scope, add(v(offset), size(BLOCK)), size(PAX_LENGTH))
    pax_key = n("view_equal", left=e.slice(pax, 0, len(PAX_PREFIX)), right=e.literal(PAX_PREFIX))
    commit_first = len(PAX_PREFIX)
    commit_end = commit_first + 40
    pax_hex = all_bytes(e.slice(pax, commit_first, commit_end), size(40), [[0, 47], [58, 96], [103, 255]])
    pax_newline = eq(u8(e.view(pax), size(PAX_LENGTH - 1)), integer(10))
    write_commit = (append_text("commit\t"),
                    *append_span(lambda: e.slice(pax, commit_first, commit_end), lambda: size(40)),
                    append_text("\n"))
    global_entry = e.branch(
        e.both(equal_size(v(offset), size(0)), equal_size(numeric(data_size), size(PAX_LENGTH))),
        (pax, e.branch(e.both(pax_key, pax_hex, pax_newline), write_commit, (fail(),))),
        (fail(),))
    typed_record = e.branch(eq(v(kind), integer(ord("g"))), (global_entry,), (render,))
    advance = e.assign(offset, add(add(v(offset), size(BLOCK)), v(rounded)))
    data_entry = e.branch(magic_and_lengths, (raw_kind, kind, typed_record, advance), (fail(),))
    decode_block = e.branch(is_zero, (padding,), (mode, data_size, checksum, rounded, data_entry))
    read_block = e.branch(e.negate(below(v(left), size(BLOCK))), (header, decode_block), (fail(),))
    active = e.both(eq(v(status), integer(0)), e.negate(v(finished)), below(v(offset), v(extent)))
    walk = n("while", condition=active, body=e.body(left, read_block))
    total_blocks = b("size_shift_right", v(extent), size(9))
    extent_valid = e.both(below(v(extent), size(MAX_EXTENT + 1)),
                          equal_size(v(extent), b("size_multiply", total_blocks, size(BLOCK))))
    scope_body.extend((
        e.branch(extent_valid, (walk,), (fail(),)),
        e.branch(e.both(eq(v(status), integer(0)), e.negate(v(finished))), (fail(),)),
    ))

    save = n("save_bytes", buffer=manifest, path=v(destination))
    error = n("byte_buffer", name="diagnostic")
    text = n("append_text", buffer=error, text='{"error":"invalid_source_tar"}\n')
    report = n("write_stream", buffer=error, stream="stderr")
    finish = e.branch(eq(v(status), integer(0)), (save,), (error, text, report))
    entry = n("function", name="tar_source_manifest", params=[source, destination], returns="i32",
              body=e.body(status, offset, members, finished, manifest, scope, finish), result=v(status))
    n("command_line", entry=entry, help="Usage: tar-manifest INPUT OUTPUT\n")
    n("requirement", statement="Read bounded tar headers and replace only the named manifest.",
      targets=[entry], retained=True, allowed_file_effects=[
          dict(parameter=source, effect="read"), dict(parameter=destination, effect="write"),
      ], file_read_limits=[dict(parameter=source, max_bytes=MAX_READ, scope="per_invocation")],
      publish_output_on_success=destination)
    for condition in conditions():
        n("requirement", targets=[entry], retained=True, **condition)
    e.requests.append(dict(op="set_entry", entry=entry))
    working = folder / "authored.spg.json"
    e.commit(compiler, working)
    committed = json.loads(working.read_bytes())
    component = dict(format=1, dependencies=[], entry=entry, nodes=committed["nodes"])
    return component


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    output = args.folder / "manifest.component.json"
    spec = build(args.compiler, args.folder)
    head = json.dumps(dict(format=spec["format"], dependencies=[], entry=spec["entry"]), indent=2)
    nodes = [
        "    " + json.dumps(key) + ": " + json.dumps(node, ensure_ascii=False, separators=(",", ":"))
        for key, node in spec["nodes"].items()
    ]
    output.write_text(head[:-2] + ',\n  "nodes": {\n' + ",\n".join(nodes) + "\n  }\n}\n")


if __name__ == "__main__":
    main()
