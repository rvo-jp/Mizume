"""Revise the source tar component for Git's symlink and object ID metadata."""

from argparse import ArgumentParser
from io import BytesIO
import json
from pathlib import Path
from tarfile import SYMTYPE, TarInfo, USTAR_FORMAT, open as tar_open

from benchmarks.support import GraphEdits


def case(entry, statement, archive, expected):
    ok = expected is not None
    return dict(kind="requirement", statement=statement, targets=[entry], retained=True,
                argv=["source.tar", "manifest"], exit_code=0 if ok else 65,
                streams=dict(stdout="", stderr="" if ok else '{"error":"invalid_source_tar"}\n'),
                files=dict(setup={"source.tar": list(archive), "manifest": "previous"},
                           expect={"manifest": expected if ok else "previous"}))


def tar_link(link, *, payload=b""):
    contents = BytesIO()
    with tar_open(fileobj=contents, mode="w", format=USTAR_FORMAT) as writer:
        link_member = TarInfo("RelNotes")
        link_member.type = SYMTYPE
        link_member.linkname = link
        link_member.mode = 0o777
        link_member.size = len(payload)
        writer.addfile(link_member, BytesIO(payload))
        member = TarInfo("following.txt")
        member.mode = 0o644
        member.size = 1
        writer.addfile(member, BytesIO(b"x"))
        end = writer.offset
    return contents.getvalue()[:end + 1024]


def object_archive(oid):
    from tarfile import PAX_FORMAT

    contents = BytesIO()
    with tar_open(fileobj=contents, mode="w", format=PAX_FORMAT,
                  pax_headers={"comment": oid}) as writer:
        member = TarInfo("content")
        member.mode = 0o644
        member.size = 3
        writer.addfile(member, BytesIO(b"abc"))
        end = writer.offset
    return contents.getvalue()[:end + 1024]


def revise(path):
    spec = json.loads(path.read_bytes())
    nodes = spec.pop("nodes")
    e = GraphEdits(next_id=max(map(int,nodes))+1)
    n, r, b = e.node, e.read, e.binary

    def get(identity):
        return nodes[str(identity)]

    def put(identity, **node):
        assert str(identity) in nodes
        nodes[str(identity)] = node

    def size(v):
        return n("size", value=v)

    def member_size():
        return n("record_get", value=r(145), field=1)

    def view(buffer):
        return n("buffer_view", buffer=buffer)

    def initial_piece(buffer, end):
        return n("view_slice", view=view(buffer), start=size(0), end=size(end))

    assert get(313) == dict(kind="binary", op="or", left=304, right=312)
    assert get(98)["name"] == "header" and get(260)["name"] == "type"
    same_directory = n(**get(307))
    link = b("equal", r(260), e.integer(ord("2")))
    target_first_byte = n("view_byte", view=view(98), index=size(157))
    target_present = b("less_than", e.integer(0), target_first_byte)
    put(307, kind="binary", op="or", left=same_directory, right=b("and", link, target_present))

    assert get(428)["name"] == "git_pax" and get(145)["name"] == "payload_bytes"
    assert get(479) == dict(kind="binary", op="and", left=474, right=478)
    shorter = n(**get(478))
    longer = b("size_equal", member_size(), size(76))
    put(478, kind="binary", op="or", left=shorter, right=longer)

    length = n("let", name="comment_bytes", ty="size", value=member_size())
    oid_end = n("let", name="oid_end", ty="size", value=b("size_subtract", r(length), size(1)))
    oid_bytes = n("let", name="oid_bytes", ty="size", value=b("size_subtract", r(length), size(12)))
    assert get(489) == dict(kind="block", statements=[428,486])
    put(489, kind="block", statements=[length, oid_end, oid_bytes, 428, 486])
    for identity, binding in ((427, length), (437, oid_end), (439, oid_bytes),
                              (444, oid_end), (453, oid_bytes), (458, oid_end)):
        assert get(identity)["kind"] == "size"
        put(identity, kind="read", binding=binding)
    long_key = n("view_equal", left=initial_piece(428, 11),
                 right=n("byte_view_literal", bytes=list(b"76 comment=")))
    prefix = n("if_value", returns="bool", condition=b("size_equal", r(length), size(52)),
               when_true=434, when_false=long_key)
    assert get(480) == dict(kind="binary", op="and", left=434, right=442)
    put(480, kind="binary", op="and", left=prefix, right=442)

    entry = spec["entry"]
    version = "0123456789abcdef" * 4
    extra = [
        case(entry, "List a Git-style symlink and then the next regular file.",
             tar_link("Documentation/RelNotes/next.adoc"), "2\t511\t0\tRelNotes\n0\t420\t1\tfollowing.txt\n"),
        case(entry, "Reject a symlink that declares a data payload.",
             tar_link("target", payload=b"x"), None),
        case(entry, "Reject an unspecified symlink target.",
             tar_link(""), None),
        case(entry, "Keep the complete SHA-256 Git object ID.",
             object_archive(version), f"commit\t{version}\n0\t420\t3\tcontent\n"),
        case(entry, "Do not truncate or accept an unsupported Git object ID width.",
             object_archive(version[:-1]), None),
    ]
    for node in extra:
        n(**node)
    first = max(map(int, nodes)) + 1
    nodes.update({str(index): op["node"] for index, op in enumerate(e.requests[1:], first)})
    header = json.dumps(spec, indent=2)
    rows = ["    " + json.dumps(key) + ": " + json.dumps(value,separators=(",",":"))
            for key,value in nodes.items()]
    path.write_text(header[:-2] + ',\n  "nodes": {\n' + ",\n".join(rows) + "\n  }\n}\n")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("component", type=Path)
    args = parser.parse_args()
    revise(args.component)


if __name__ == "__main__":
    main()
