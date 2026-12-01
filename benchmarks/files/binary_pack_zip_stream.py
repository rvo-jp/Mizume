"""Exercise late CRC and size fields on a one-member stored ZIP."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.files.binary_pack_zip import (
    CENTRAL, END, LOCAL, MAX_INPUT, build, component, reference, verify_archive,
)
from benchmarks.support import GraphEdits


def streaming_component():
    original = component(True)
    source = original["nodes"]
    crc_function, = (i for i, n in source.items() if n.get("name") == "crc32_byte")
    edits = GraphEdits()
    node, read, op, i32 = edits.node, edits.read, edits.binary, edits.integer
    for i in range(1, crc_function + 1):
        definition = dict(source[i])
        kind = definition.pop("kind")
        assert node(kind, **definition) == i

    def size(value):
        return node("size", value=value)

    def parameter(name, ty):
        return node("parameter", name=name, ty=ty)

    def block(*statements):
        return node("block", statements=statements)

    count = node("record_field", name="copied", ty="size")
    crc = node("record_field", name="crc", ty="i32")
    state_type = node("record_type", name="archive_state", fields=[count, crc])
    record = {"record": state_type}
    state = parameter("state", record)
    fragment = parameter("bytes", "byte_view")
    source, target = parameter("source", "path"), parameter("destination", "path")
    status = node("let", name="status", ty="i32", value=i32(65))
    prefix = node("byte_buffer", name="prefix")
    reserve = node("append_repeated_byte", buffer=prefix, value=i32(0), count=i32(len(LOCAL)))
    template = node("pack_bytes", output=node("buffer_view", buffer=prefix, writable=True),
                    template=list(LOCAL), fields=[])

    def count_so_far():
        return node("record_get", value=read(state), field=count)

    def crc_so_far():
        return node("record_get", value=read(state), field=crc)

    def checksum():
        return node("size_from_u32", value=op("bit_xor", crc_so_far(), i32(-1)))

    initial = node("record_value", record=state_type, fields=[
        dict(field=count, value=size(0)), dict(field=crc, value=i32(-1))
    ])
    previous, octet = parameter("crc", "i32"), parameter("octet", "i32")
    step = node("call", function=crc_function, args=[read(previous), read(octet)])
    accumulated = node("fold_view", view=read(fragment), initial=crc_so_far(), state=previous,
                       byte=octet, update=step)
    advanced = op("size_add", count_so_far(), node("view_len", view=read(fragment)))
    updated = node("record_update", record=state_type, base=read(state), fields=[
        dict(field=count, value=advanced), dict(field=crc, value=accumulated)
    ])

    late_fields = [
        (16, checksum), (20, count_so_far), (24, count_so_far),
        (len(CENTRAL) + 16, lambda: op("size_add", count_so_far(), size(len(LOCAL)))),
    ]
    dynamic = {(offset + i): (field, i) for (offset, field) in late_fields for i in range(4)}
    trailer = []
    for offset, constant in enumerate(CENTRAL + END):
        if offset in dynamic:
            field, byte = dynamic[offset]
            shifted = op("size_shift_right", field(), size(byte * 8))
            octet = node("integer_division", operation="remainder", dividend=shifted,
                         divisor=size(256), otherwise=size(0), ty="size")
            value = node("size_low_i32", value=octet)
        else:
            value = i32(constant)
        trailer.append(dict(value=value))

    transfer = node("fold_file", path=read(source), initial=initial, state=state, update=updated,
                    status=status, block=dict(binding=fragment, width=32768),
                    max_buffer_bytes=32768, stdin_max_bytes=MAX_INPUT, output=dict(
        path=read(target), max_bytes=MAX_INPUT + len(LOCAL + CENTRAL + END), copy_input=True,
        copy_prefix=prefix, prefix_patch=[
            dict(offset=offset, format="u32_le", value=field())
            for offset, field in ((14, checksum), (18, count_so_far), (22, count_so_far))
        ],
        on_end=trailer,
    ))
    success = node("if", condition=template, then_block=block(node("discard", value=transfer)),
                   else_block=block())
    entry = node("function", name="write_archive", params=[source, target], returns="i32",
                 result=read(status), body=block(status, prefix, reserve, success))
    node("requirement", statement="Publish only the completely finalized archive",
         targets=[entry], retained=True, publish_output_on_success=target,
         allowed_file_effects=[dict(effect="read", parameter=source), dict(effect="write", parameter=target)],
         file_read_limits=[dict(parameter=source, max_bytes=MAX_INPUT)])
    for payload in (b"GTFS\n", b""):
        node("requirement", statement="Store CRC, size and central directory with the actual member",
             targets=[entry], retained=True, exit_code=0, argv=["feed", "result"],
             streams=dict(stdout="", stderr=""),
             files=dict(setup={"feed": list(payload)}, expect={"result": list(reference(payload))}))
    node("requirement", statement="Preserve old output if the input is unavailable", targets=[entry],
         retained=True, argv=["feed", "result"], exit_code=74, streams=dict(stdout="", stderr=""),
         files=dict(setup={"result": "prior"}, expect={"result": "prior"}))
    return dict(format=1, entry=entry,
                nodes={i: edit["node"] for i, edit in enumerate(edits.requests[1:], start=1)})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("feed", type=Path)
    parser.add_argument("sha256")
    args = parser.parse_args()
    feed = args.feed.read_bytes()
    if sha256(feed).hexdigest() != args.sha256:
        raise ValueError("the feed must match the pinned SHA-256")
    spec = streaming_component()
    with TemporaryDirectory(prefix="mizume-streaming-zip-") as temporary:
        folder = Path(temporary).resolve()
        program, evidence = build(args.compiler.resolve(), folder / "program", spec)
        result = folder / "archive.zip"
        outputs = {}
        for mode, source, data in (("file", args.feed, None), ("pipe", "-", feed)):
            launch = run([program, source, result], input=data, capture_output=True, timeout=15)
            if (launch.returncode, launch.stdout, launch.stderr) != (0, b"", b""):
                raise ValueError(launch)
            bytes_out = result.read_bytes()
            verify_archive(bytes_out, feed)
            outputs[mode] = sha256(bytes_out).hexdigest()
        evidence.update(output_sha256=outputs, input_sha256=args.sha256, input_bytes=len(feed))
        evidence["dynamic_trailer_bytes"] = next(
            len(n["output"]["on_end"]) for n in spec["nodes"].values() if n["kind"] == "fold_file"
        )
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
