"""Normalize the trailing string padding of a freshly built Apple archive."""

from pathlib import Path
from struct import iter_unpack, unpack_from
import sys


def string_padding(archive):
    header = archive[8:68]
    name_field = header[:16].rstrip()
    size_field = header[48:58].rstrip()
    if (not archive.startswith(b"!<arch>\n") or header[58:] != b"`\n"
            or not name_field.startswith(b"#1/") or not name_field[3:].isdigit()
            or not size_field.isdigit()):
        raise ValueError("unexpected Apple archive header")

    entries_start = 68 + int(name_field[3:])
    member_end = 68 + int(size_field)
    if (not entries_start + 8 <= member_end <= len(archive)
            or archive[68:entries_start].rstrip(b"\0") != b"__.SYMDEF SORTED"):
        raise ValueError("expected a 32-bit sorted Apple archive index")

    entries_size, = unpack_from("<I", archive, entries_start)
    entries_start += 4
    strings_size_at = entries_start + entries_size
    strings_start = strings_size_at + 4
    if not entries_size or entries_size % 8 or strings_start > member_end:
        raise ValueError("invalid Apple archive index size")
    strings_size, = unpack_from("<I", archive, strings_size_at)
    if strings_start + strings_size != member_end:
        raise ValueError("invalid Apple archive string table size")

    offsets = set()
    for name_offset, object_offset in iter_unpack("<II", archive[entries_start:strings_size_at]):
        if (name_offset >= strings_size or object_offset < member_end
                or archive[object_offset + 58:object_offset + 60] != b"`\n"):
            raise ValueError("invalid Apple archive index entry")
        offsets.add(name_offset)

    # The complete set of referenced, NUL-terminated names must be contiguous.
    padding_start = strings_start
    for offset in sorted(offsets):
        name_end = archive.find(b"\0", strings_start + offset, member_end)
        if strings_start + offset != padding_start or name_end <= padding_start:
            raise ValueError("invalid Apple archive index string")
        padding_start = name_end + 1
    used = padding_start - strings_start
    if strings_size % 8 or not 0 <= strings_size - used < 8:
        raise ValueError("invalid Apple archive string padding")
    return padding_start, member_end


def normalize(path):
    with path.open("r+b") as file:
        archive = file.read()
        start, end = string_padding(archive)
        padding = bytes(end - start)
        if archive[start:end] != padding:
            file.seek(start)
            file.write(padding)


if __name__ == "__main__":
    try:
        normalize(Path(sys.argv[1]))
    except (OSError, ValueError) as error:
        sys.exit(str(error))
