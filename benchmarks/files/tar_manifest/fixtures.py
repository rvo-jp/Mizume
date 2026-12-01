"""Independent source-tar requirements built with Python's tar writer."""

from io import BytesIO
from tarfile import DIRTYPE, PAX_FORMAT, USTAR_FORMAT, TarInfo, open as tar_open


RELEASE_COMMIT = "4b132ca03f1c3c657213a3c504009b3dcb55406e"


def tar_bytes(items, *, commit=None, override=None):
    contents = BytesIO()
    options = dict(pax_headers={"comment": commit}) if commit is not None else {}
    fmt = PAX_FORMAT if commit is not None or override is not None else USTAR_FORMAT
    with tar_open(fileobj=contents, mode="w", format=fmt, **options) as writer:
        for name, mode, data in items:
            entry = TarInfo(name)
            entry.mode = mode
            if data is None:
                entry.type = DIRTYPE
                writer.addfile(entry)
            else:
                entry.size = len(data)
                if override:
                    entry.pax_headers = {"path": override}
                writer.addfile(entry, BytesIO(data))
        end = writer.offset
    return contents.getvalue()[:end + 1024]


def manifest(contents):
    source = BytesIO(contents)
    with tar_open(fileobj=source, mode="r:") as reader:
        rows = []
        for member in reader:
            assert member.isfile() or member.isdir()
            rows.append(f"{member.type.decode()}\t{member.mode}\t{member.size}\t{member.name}\n")
        if comment := reader.pax_headers.get("comment"):
            rows.insert(0, f"commit\t{comment}\n")
        return "".join(rows)


def with_checksum(header):
    block = bytearray(header)
    block[148:156] = b"        "
    block[148:156] = f"{sum(block):06o}\x00 ".encode()
    return bytes(block)


def conditions():
    basic = tar_bytes([("folder", 0o775, None), ("folder/entry", 0o664, b"test")],
                      commit=RELEASE_COMMIT)
    long = "sources/" + ("section/" * 13) + "release.txt"
    prefixed = tar_bytes([(long, 0o755, b"payload" * 140)])
    empty = tar_bytes([])
    corrupted = bytearray(prefixed)
    corrupted[0] = ord("q")
    numeric = bytearray(prefixed[:512])
    numeric[124] = ord("8")
    bad_numeric = with_checksum(numeric) + prefixed[512:]

    def case(statement, archive, expected=None):
        ok = expected is not None
        return dict(statement=statement, argv=["source.tar", "manifest"], exit_code=0 if ok else 65,
                    streams=dict(stdout="", stderr="" if ok else '{"error":"invalid_source_tar"}\n'),
                    files=dict(setup={"source.tar": list(archive), "manifest": "previous"},
                               expect={"manifest": expected if ok else "previous"}))

    return [
        case("Report the commit, directory and file facts in archive order.", basic, manifest(basic)),
        case("Reassemble the USTAR prefix and skip a multi-block payload.", prefixed, manifest(prefixed)),
        case("Accept an empty archive with two zero blocks.", empty, ""),
        case("Reject a header checksum mismatch while preserving the old manifest.", corrupted),
        case("Reject a non-octal size whose header checksum is valid.", bad_numeric),
        case("Reject a file that ends partway through its declared payload.", prefixed[:1024]),
        case("Require at least two trailing zero blocks.", prefixed[:-512]),
        case("Reject nonzero bytes at the end of the zero padding.", prefixed[:-1] + b"!"),
        case("Reject local PAX overrides outside the source archive profile.",
             tar_bytes([("x", 0o644, b"test")], override="alt.txt")),
    ]
