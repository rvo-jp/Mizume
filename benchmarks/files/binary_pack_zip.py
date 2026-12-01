"""Compare encoded immutable ZIP envelopes around a checked raw GTFS member."""

from argparse import ArgumentParser
from hashlib import sha256
import io
import json
from pathlib import Path
from shutil import copyfile
from struct import pack
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile
from zlib import crc32

from benchmarks.support import ROOT, GraphEdits, call

MEMBER = b"calendar_dates.txt"
MAX_INPUT = 64 << 20
BASELINE = "696b2798"
LOCAL = pack("<4s5H3I2H", b"PK\x03\x04", 20, 0, 0, 0, 0x21, 0, 0, 0, len(MEMBER), 0) + MEMBER
CENTRAL = pack("<4s6H3I5H2I", b"PK\x01\x02", 20, 20, 0, 0, 0, 0x21, 0, 0, 0,
               len(MEMBER), 0, 0, 0, 0, 0, 0) + MEMBER
END = pack("<4s4H2IH", b"PK\x05\x06", 0, 0, 1, 1, len(CENTRAL), 0, 0)
USAGE = "Usage: zip-store-one INPUT OUTPUT DATA_BYTES CRC32\n"


def reference(data, *, data_descriptor=False):
    head = bytearray(LOCAL)
    tail = bytearray(CENTRAL + END)
    crc, size = crc32(data), len(data)
    descriptor = b""
    if data_descriptor:
        head[6:8] = pack("<H", 8)
        tail[8:10] = pack("<H", 8)
        descriptor = pack("<4sIII", b"PK\x07\x08", crc, size, size)
    else:
        head[14:26] = pack("<III", crc, size, size)
    tail[16:28] = pack("<III", crc, size, size)
    tail[len(CENTRAL) + 16:len(CENTRAL) + 20] = pack("<I", len(head) + size + len(descriptor))
    return bytes(head) + data + descriptor + bytes(tail)


def verify_archive(output, source, *, data_descriptor=False):
    if output != reference(source, data_descriptor=data_descriptor):
        raise ValueError("archive bytes differ")
    with ZipFile(io.BytesIO(output)) as archive:
        entry, = archive.infolist()
        if (entry.filename, entry.compress_type, entry.file_size, entry.CRC, entry.flag_bits) != (
            MEMBER.decode("ascii"), ZIP_STORED, len(source), crc32(source), 8 if data_descriptor else 0
        ) or archive.testzip() is not None or archive.read(entry) != source:
            raise ValueError("archive CRC, name, size, or recovered bytes differ")


def component(template_operation):
    g = GraphEdits()
    node, read, op, i32 = g.node, g.read, g.binary, g.integer
    helper = None
    if not template_operation:
        baseline = json.loads(check_output(["git", "show", f"{BASELINE}:apps/wav-wrap/wrap.component.json"],
                                           cwd=ROOT))
        for index in range(1, 55):
            definition = dict(baseline["nodes"][str(index)])
            kind = definition.pop("kind")
            assert node(kind, **definition) == index
        helper = 54

    def size(value):
        return node("size", value=value)

    def parameter(name, ty="size"):
        return node("parameter", name=name, ty=ty)

    def block(*statements):
        return node("block", statements=statements)

    def either(ty, condition, yes, no):
        return node("if_value", returns=ty, condition=condition, when_true=yes, when_false=no)

    def when(condition, yes):
        return node("if", condition=condition, then_block=block(*yes), else_block=block())

    def local(name, ty, value):
        return node("let", name=name, ty=ty, value=value)

    def assign(binding, value):
        return node("set", binding=binding, value=value)

    def invoke(function, *args):
        return node("call", function=function, args=args)

    def word(base, field):
        return node("record_get", value=read(base), field=field)

    def unsigned(value):
        return node("size_from_u32", value=value)

    def signed_bits(value):
        return value if value < 1 << 31 else value - (1 << 32)

    def all_true(first, *conditions):
        for condition in conditions:
            first = op("and", first, condition)
        return first

    def view(buffer):
        return node("buffer_view", buffer=buffer, writable=True)

    def encode(buffer, template, fields):
        if template_operation:
            return node("pack_bytes", output=view(buffer), template=list(template), fields=[
                dict(format="u32_le", offset=offset, value=value) for offset, value in fields
            ])
        static = node("byte_view_literal", bytes=list(template))
        copied = node("view_copy", source=static, output=view(buffer), offset=size(0))
        return all_true(copied, *(invoke(helper, view(buffer), size(offset), size(4), value)
                                  for offset, value in fields))

    crc = parameter("state", "i32")
    byte = parameter("byte", "i32")
    mixed = local("mixed", "i32", op("bit_xor", read(crc), read(byte)))
    upper = op("logical_shift_right", read(mixed), i32(8))
    low = op("subtract", read(mixed), op("multiply", upper, i32(256)))
    table = [signed_bits(crc32(bytes([byte]), 0xffffffff) ^ 0xffffffff) for byte in range(256)]
    adjust = node("i32_table", index=low, values=table, default=0)
    result = op("bit_xor", op("logical_shift_right", read(crc), i32(8)), adjust)
    update_crc = node("function", name="crc32_byte", params=[crc, byte], body=block(mixed),
                      returns="i32", result=result)

    def field(name, ty):
        return node("record_field", name=name, ty=ty)

    remaining, running, expected = field("remaining", "size"), field("crc", "i32"), field("expected", "size")
    state_type = node("record_type", name="member_scan", fields=[remaining, running, expected])
    record = {"record": state_type}

    source, target = parameter("source", "path"), parameter("destination", "path")
    length, checksum = parameter("length"), parameter("checksum")
    state, fragment = parameter("scan", record), parameter("bytes", "byte_view")
    status = local("status", "i32", i32(65))
    prefix, suffix = node("byte_buffer", name="prefix"), node("byte_buffer", name="suffix")
    prefix_length = node("append_repeated_byte", buffer=prefix, value=i32(0), count=i32(len(LOCAL)))
    suffix_length = node("append_repeated_byte", buffer=suffix, value=i32(0), count=i32(len(CENTRAL + END)))
    prefix_ok = encode(prefix, LOCAL, [(14, read(checksum)), (18, read(length)), (22, read(length))])
    suffix_ok = encode(suffix, CENTRAL + END, [
        (16, read(checksum)), (20, read(length)), (24, read(length)),
        (len(CENTRAL) + 16, op("size_add", size(len(LOCAL)), read(length))),
    ])

    base = node("record_value", record=state_type, fields=[
        dict(field=remaining, value=read(length)), dict(field=running, value=i32(-1)),
        dict(field=expected, value=read(checksum)),
    ])
    incoming = node("view_len", view=read(fragment))
    too_long = op("size_less_than", word(state, remaining), incoming)
    rest = op("size_subtract", word(state, remaining), node("view_len", view=read(fragment)))
    pending = either("size", too_long, size((1 << 64) - 1), rest)
    prev_crc, octet = parameter("crc", "i32"), parameter("byte", "i32")
    update = invoke(update_crc, read(prev_crc), read(octet))
    accumulated = node("fold_view", view=read(fragment), initial=word(state, running),
                       state=prev_crc, byte=octet, update=update)
    step = node("record_update", record=state_type, base=read(state), fields=[
        dict(field=remaining, value=pending), dict(field=running, value=accumulated),
    ])
    extra = op("size_equal", word(state, remaining), size((1 << 64) - 1))
    matched = all_true(op("size_equal", word(state, remaining), size(0)),
                       op("size_equal", unsigned(op("bit_xor", word(state, running), i32(-1))),
                          word(state, expected)))
    copy = node("fold_file", path=read(source), initial=base, state=state, update=step, status=status,
                block=dict(binding=fragment, width=32768), max_buffer_bytes=32768,
                stdin_max_bytes=MAX_INPUT,
                output=dict(path=read(target), max_bytes=MAX_INPUT + len(LOCAL + CENTRAL + END),
                            copy_input=True, copy_prefix=prefix, copy_suffix=suffix,
                            reject_when=extra, accept=matched))
    write = when(all_true(prefix_ok, suffix_ok), [node("discard", value=copy)])
    valid = all_true(op("size_less_than", read(length), size(MAX_INPUT + 1)),
                     op("size_less_than", read(checksum), size(1 << 32)))
    entry = node("function", name="write_calendar_archive", params=[source, target, length, checksum],
                 body=block(status, when(valid, [prefix, prefix_length, suffix, suffix_length, write])),
                 returns="i32", result=read(status))
    node("command_line", entry=entry, help=USAGE,
         parsers=[dict(parameter=param, function=2000, success=2001) for param in (length, checksum)])

    def requirement(statement, **fields):
        node("requirement", targets=[entry], statement=statement, retained=True, **fields)

    requirement("Write an archive only after the specified length and checksum match",
                allowed_file_effects=[dict(effect="read", parameter=source),
                                      dict(effect="write", parameter=target)],
                file_read_limits=[dict(parameter=source, max_bytes=MAX_INPUT)],
                publish_output_on_success=target)
    for raw, declared_size, declared_crc in ((b"GTFS\n", 5, crc32(b"GTFS\n")),
                                               (b"GTFS\n", 4, crc32(b"GTFS\n")),
                                               (b"gtfs\n", 5, crc32(b"GTFS\n")),
                                               (b"", 0, 0)):
        valid = declared_size == len(raw) and declared_crc == crc32(raw)
        expected = list(reference(raw)) if valid else "previous"
        requirement("Publish only the independently verified one-member archive",
                    argv=["feed", "result", str(declared_size), str(declared_crc)],
                    exit_code=0 if valid else 65, streams=dict(stdout="", stderr=""),
                    files=dict(setup={"feed": list(raw), "result": "previous"}, expect={"result":expected}))
    return dict(format=1, entry=entry, dependencies=[
        dict(module="decimal", source=dict(
            snapshot="numeric.spg.json", scope="module",
            sha256="e19e216513685e6994af38ae0e76be74dde3bd1d2366de549df8b253b5abc5c2"),
            bindings={2000: dict(kind="function", name="parse_unsigned_checked"),
                      2001: dict(kind="return_variant", name="parsed", function="parse_unsigned_checked")})
    ], nodes={index: request["node"] for index, request in enumerate(g.requests[1:], start=1)})


def build(compiler, directory, spec):
    directory.mkdir()
    copyfile(ROOT / "stdlib/numeric.spg.json", directory / "numeric.spg.json")
    comp = directory / "archive.component.json"
    comp.write_text(json.dumps(spec, separators=(",", ":")) + "\n")
    graph = directory / "application.spg.json"
    result, evidence = call(compiler, graph, "deliver", dict(
        revision=0, edits=[dict(op="assemble_component", component=comp.name)], output="zip-store-one"))
    executable = directory / "zip-store-one"
    if result["isError"] or evidence["artifact"]["status"] != "published":
        raise ValueError(evidence)
    return executable, dict(
        nodes=len(spec["nodes"]), component_bytes=comp.stat().st_size,
        artifact_sha256=sha256(executable.read_bytes()).hexdigest(),
        stored_cases=len(evidence["verified_requirements"]),
    )


def check_source(executable, directory, feed):
    raw = directory / "feed"
    runs = {}
    raw.write_bytes(feed)
    outputs = {mode: directory / f"archive-{mode}.zip" for mode in ("file", "pipe")}
    metadata = [str(len(feed)), str(crc32(feed))]
    for mode, source, stdin in (("file", raw, None), ("pipe", "-", feed)):
        output = outputs[mode]
        output.unlink(missing_ok=True)
        invocation = [executable, source, output, *metadata]
        result = run(invocation, input=stdin, capture_output=True, timeout=15)
        if result.returncode:
            raise ValueError(result)
        generated = output.read_bytes()
        verify_archive(generated, feed)
        runs[mode] = sha256(generated).hexdigest()
    output = outputs["pipe"]
    changed = bytes([feed[0] ^ 1]) + feed[1:]
    for invalid in (changed, feed[:-1], feed + b"x"):
        before = output.read_bytes()
        result = run([executable, "-", output, *metadata], input=invalid, capture_output=True, timeout=15)
        if result.returncode != 65 or output.read_bytes() != before:
            raise ValueError("invalid source replaced the accepted archive")
        if list(directory.glob(".mizume-output.*")):
            raise ValueError("a failed source left a staged archive")
    return runs


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("feed", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    feed = args.feed.read_bytes()
    if not feed or sha256(feed).hexdigest() != args.sha256:
        raise ValueError("the feed must match the pinned SHA-256")
    with TemporaryDirectory(prefix="mizume-pack-zip-") as temporary:
        root = Path(temporary)
        data = {}
        for mode, pack_fields in (("scalar_helper", False), ("pack_bytes", True)):
            exe, result = build(args.compiler.resolve(), root / mode, component(pack_fields))
            result["archives"] = check_source(exe, root, feed)
            data[mode] = result
        if data["pack_bytes"]["archives"] != data["scalar_helper"]["archives"]:
            raise ValueError("the two programs produced different archives")
    print(json.dumps(dict(input_bytes=len(feed), input_sha256=args.sha256, crc32=crc32(feed),
                          variants=data), indent=2))


if __name__ == "__main__":
    main()
