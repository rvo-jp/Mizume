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


def streaming_component(data_descriptor=False):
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
    def output_region(name, layout):
        buffer = node("byte_buffer", name=name)
        reserve = node("append_repeated_byte", buffer=buffer, value=i32(0), count=i32(len(layout)))
        initialize = node("pack_bytes", output=node("buffer_view", buffer=buffer, writable=True),
                          template=list(layout), fields=[])
        return buffer, reserve, initialize

    descriptor = b"PK\x07\x08" + bytes(12) if data_descriptor else b""
    local = bytearray(LOCAL)
    central = bytearray(CENTRAL)
    if data_descriptor:
        local[6] = central[8] = 8
    prefix, reserve_prefix, initialize_prefix = output_region("prefix", local)
    suffix, reserve_suffix, initialize_suffix = output_region("suffix", descriptor + central + END)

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

    def patches(*offsets_and_values):
        return [dict(offset=offset, format="u32_le", value=value)
                for offset, value in offsets_and_values]

    central_start = len(descriptor)
    archive_fields = patches(
        (central_start + 16, checksum()), (central_start + 20, count_so_far()),
        (central_start + 24, count_so_far()),
        (central_start + len(CENTRAL) + 16,
         op("size_add", count_so_far(), size(len(LOCAL) + central_start))),
    )
    member_fields = patches((4, checksum()), (8, count_so_far()), (12, count_so_far())) if data_descriptor else []
    head_fields = [] if data_descriptor else patches(
        (14, checksum()), (18, count_so_far()), (22, count_so_far()),
    )
    transfer = node("fold_file", path=read(source), initial=initial, state=state, update=updated,
                    status=status, block=dict(binding=fragment, width=32768),
                    max_buffer_bytes=32768, stdin_max_bytes=MAX_INPUT, output=dict(
        path=read(target), max_bytes=MAX_INPUT + len(LOCAL + CENTRAL + END) + central_start,
        copy_input=True, copy_prefix=prefix, copy_suffix=suffix,
        prefix_patch=head_fields, suffix_patch=member_fields + archive_fields,
    ))
    initialized = op("and", initialize_prefix, initialize_suffix)
    success = node("if", condition=initialized, then_block=block(node("discard", value=transfer)),
                   else_block=block())
    entry = node("function", name="write_archive", params=[source, target], returns="i32",
                 result=read(status),
                 body=block(status, prefix, reserve_prefix, suffix, reserve_suffix, success))
    node("requirement", statement="Publish only the completely finalized archive",
         targets=[entry], retained=True, publish_output_on_success=target,
         allowed_file_effects=[dict(effect="read", parameter=source), dict(effect="write", parameter=target)],
         file_read_limits=[dict(parameter=source, max_bytes=MAX_INPUT)])
    for payload in (b"GTFS\n", b""):
        node("requirement", statement="Store CRC, size and central directory with the actual member",
             targets=[entry], retained=True, exit_code=0, argv=["feed", "result"],
             streams=dict(stdout="", stderr=""),
             files=dict(setup={"feed": list(payload)}, expect={"result": list(reference(payload, data_descriptor=data_descriptor))}))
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
    parser.add_argument("--data-descriptor", action="store_true")
    args = parser.parse_args()
    feed = args.feed.read_bytes()
    if sha256(feed).hexdigest() != args.sha256:
        raise ValueError("the feed must match the pinned SHA-256")
    spec = streaming_component(args.data_descriptor)
    with TemporaryDirectory(prefix="mizume-streaming-zip-") as temporary:
        folder = Path(temporary).resolve()
        program, evidence = build(args.compiler.resolve(), folder / "program", spec)
        outputs = {}
        for mode, source, data in (("file", args.feed, None), ("pipe", "-", feed)):
            result = folder / f"archive-{mode}.zip"
            launch = run([program, source, result], input=data, capture_output=True, timeout=15)
            if (launch.returncode, launch.stdout, launch.stderr) != (0, b"", b""):
                raise ValueError(launch)
            bytes_out = result.read_bytes()
            verify_archive(bytes_out, feed, data_descriptor=args.data_descriptor)
            outputs[mode] = sha256(bytes_out).hexdigest()
        evidence.update(output_sha256=outputs, input_sha256=args.sha256, input_bytes=len(feed))
        final_fold = next(n["output"] for n in spec["nodes"].values() if n["kind"] == "fold_file")
        evidence.update(fixed_trailer_bytes=len(CENTRAL + END) + (16 if args.data_descriptor else 0),
                        trailer_fields=len(final_fold["suffix_patch"]),
                        header_fields=len(final_fold["prefix_patch"]))
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
