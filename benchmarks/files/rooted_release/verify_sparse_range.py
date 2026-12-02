"""Read one located member from the retained sparse DINOv2 ZIP64 input."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from struct import unpack
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from benchmarks.support import GraphEdits, call

MEMBER = "vitg14_pretrain/version"


def locate(archive):
    with ZipFile(archive) as reader:
        member = reader.getinfo(MEMBER)
        assert member.compress_type == ZIP_STORED
        contents = reader.read(member)
    with archive.open("rb") as raw:
        raw.seek(member.header_offset + 26)
        name_length, extra_length = unpack("<HH", raw.read(4))
    return member.header_offset + 30 + name_length + extra_length, contents


def build(compiler, work, length, offset, count):
    e = GraphEdits()
    root = e.node("parameter", name="root", ty="path")
    name = e.node("parameter", name="name", ty="byte_view")
    status = e.node("let", name="status", ty="i32", value=e.integer(0))
    output = e.node("byte_buffer", name="output")
    unavailable = e.node("block", statements=[e.node("set", binding=status, value=e.integer(74))])
    directory = e.node("with_directory_input", path=e.read(root), body=0, on_unavailable=unavailable)
    extent = e.node("parameter", name="extent", ty="size")
    file = e.node("with_file_input", extent=extent, body=0, relative=dict(
        directory=directory, name=e.read(name), length=e.node("size", value=length), status=status,
    ))
    section = e.node("byte_buffer", name="section", range=dict(
        input=file, offset=e.node("size", value=offset), length=e.node("size", value=count),
    ))
    copy = e.node("append_view", buffer=output, view=e.node("buffer_view", buffer=section))
    e.requests[file]["node"]["body"] = e.node("block", statements=[section, copy])
    e.requests[directory]["node"]["body"] = e.node("block", statements=[file])
    check = e.binary("equal", e.read(status), e.integer(0))
    write = e.node("write_stream", buffer=output, stream="stdout")
    publish = e.node("if", condition=check, then_block=e.node("block", statements=[write]),
                     else_block=e.node("block", statements=[]))
    entry = e.node("function", name="read_approved_range", params=[root, name], returns="i32",
                   body=e.node("block", statements=[status, output, directory, publish]), result=e.read(status))
    e.requests.append(dict(op="set_entry", entry=entry))
    e.node("command_line", entry=entry, help="Usage: rooted-range ROOT NAME\n")
    e.node("requirement", statement="Read just the member bytes and confirm the expected file length",
           targets=[entry], retained=True, allowed_file_effects=[dict(effect="read_relative", parameter=root)],
           file_read_limits=[
               dict(parameter=root, max_bytes=count),
               dict(parameter=root, max_bytes=count + 1, scope="per_invocation"),
           ])
    graph = work / "input.spg.json"
    e.commit(compiler, graph)
    binary = work / "rooted-range"
    reply, outcome = call(compiler, graph, "build", dict(output=binary.name))
    assert not reply["isError"], outcome
    return graph, binary


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("sparse_archive", type=Path)
    args = parser.parse_args()
    archive = args.sparse_archive.absolute()
    release = Path(__file__).resolve().parents[3] / "docs/measurements/positioned-file-input/zip64-member.json"
    known = json.loads(release.read_text())
    expected_input = known["zip64_sparse_replica"]
    length = archive.stat().st_size
    offset, expected = locate(archive)
    assert (length, len(expected), offset >> 32) == (expected_input["logical_size"], 2, 1)
    output_hash = sha256(expected).hexdigest()
    expected_member = expected_input["members"][MEMBER]
    assert expected_member["sha256"] == output_hash
    with TemporaryDirectory(prefix="mizume-rooted-sparse-") as directory:
        graph, binary = build(args.compiler.absolute(), Path(directory).resolve(), length, offset, len(expected))
        completed = subprocess.run([binary, archive.parent, archive.name],
                                   capture_output=True, timeout=10)
        assert (completed.returncode, completed.stdout, completed.stderr) == (0, expected, b""), completed
        refused = subprocess.run([binary, archive.parent, "../" + archive.name], capture_output=True, timeout=10)
        assert (refused.returncode, refused.stdout, refused.stderr) == (65, b"", b""), refused
        print(json.dumps({
            "member": MEMBER, "archive_extent": length, "absolute_member_offset": offset,
            "payload_bytes": len(expected), "payload_sha256": output_hash,
            "read_budget_bytes_including_eof_probe": len(expected) + 1,
            "graph_sha256": sha256(graph.read_bytes()).hexdigest(),
            "relative_escape_rejected": True,
        }, indent=2))


if __name__ == "__main__":
    main()
