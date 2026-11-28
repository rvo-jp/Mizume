"""Compare libarchive releases on reads after an unsupported seek probe."""

import argparse
from contextlib import contextmanager
import ctypes as c
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import zipfile


ENTRY = b"theme.xml"
PAYLOAD = b"<theme/>"
NEXT_ENTRY = b"style.css"
NEXT_PAYLOAD = b"body {}"
OK = 0
EOF = 1
FAILED = -25
FATAL = -30


def archive_bytes(format_name):
    output = io.BytesIO()
    entries = ((ENTRY, PAYLOAD), (NEXT_ENTRY, NEXT_PAYLOAD))
    if format_name == "zip":
        with zipfile.ZipFile(output, "w") as archive:
            for name, payload in entries:
                archive.writestr(zipfile.ZipInfo(name.decode()), payload)
    else:
        with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
            for name, payload in entries:
                info = tarfile.TarInfo(name.decode())
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))
    return output.getvalue()


def api(library_path):
    library = c.CDLL(str(library_path.resolve()))
    handle = c.c_void_p
    pointer = c.POINTER
    signatures = {
        "archive_version_string": (c.c_char_p,),
        "archive_read_new": (handle,),
        "archive_read_free": (c.c_int, handle),
        "archive_read_support_format_tar": (c.c_int, handle),
        "archive_read_support_format_zip_streamable": (c.c_int, handle),
        "archive_read_open_memory": (c.c_int, handle, handle, c.c_size_t),
        "archive_read_next_header": (c.c_int, handle, pointer(handle)),
        "archive_entry_pathname": (c.c_char_p, handle),
        "archive_seek_data": (c.c_int64, handle, c.c_int64, c.c_int),
        "archive_read_data": (c.c_ssize_t, handle, handle, c.c_size_t),
        "archive_read_data_block": (
            c.c_int, handle, pointer(handle), pointer(c.c_size_t), pointer(c.c_int64)
        ),
        "archive_read_data_into_fd": (c.c_int, handle, c.c_int),
        "archive_read_data_skip": (c.c_int, handle),
    }
    for name, (result, *arguments) in signatures.items():
        function = getattr(library, name)
        function.restype = result
        function.argtypes = arguments
    return library


def next_header(library, archive):
    entry = c.c_void_p()
    status = library.archive_read_next_header(archive, c.byref(entry))
    return status, library.archive_entry_pathname(entry) if status == OK else None


@contextmanager
def reader(library, format_name, contents):
    archive = library.archive_read_new()
    if not archive:
        raise RuntimeError("archive_read_new failed")
    data = c.create_string_buffer(contents)
    try:
        support = {
            "zip": library.archive_read_support_format_zip_streamable,
            "tar": library.archive_read_support_format_tar,
        }
        if support[format_name](archive) != OK:
            raise RuntimeError(f"{format_name} reader unavailable")
        if library.archive_read_open_memory(archive, data, len(contents)) != OK:
            raise RuntimeError(f"could not open generated {format_name} fixture")
        if next_header(library, archive) != (OK, ENTRY):
            raise RuntimeError(f"could not find first entry in {format_name} fixture")
        yield archive
    finally:
        library.archive_read_free(archive)


def read_bytes(library, archive, expected):
    buffer = c.create_string_buffer(len(expected) + 1)
    size = library.archive_read_data(archive, buffer, len(buffer))
    return size, size == len(expected) and buffer.raw[:size] == expected


def read_blocks(library, archive):
    data = c.c_void_p()
    size = c.c_size_t()
    offset = c.c_int64()
    consumed = 0
    # Allow one empty block before EOF in the generated streaming ZIP.
    for _ in range(len(PAYLOAD) + 2):
        status = library.archive_read_data_block(
            archive, c.byref(data), c.byref(size), c.byref(offset)
        )
        if status != OK:
            return status, status == EOF and consumed == len(PAYLOAD)
        end = consumed + size.value
        if (
            offset.value != consumed
            or end > len(PAYLOAD)
            or c.string_at(data, size.value) != PAYLOAD[consumed:end]
        ):
            return status, False
        consumed = end
    return status, False


def read_to_fd(library, archive):
    with tempfile.TemporaryFile() as output:
        status = library.archive_read_data_into_fd(archive, output.fileno())
        output.seek(0)
        return status, status == OK and output.read() == PAYLOAD


def read_next(library, archive):
    status, name = next_header(library, archive)
    return status, name == NEXT_ENTRY and read_bytes(library, archive, NEXT_PAYLOAD)[1]


def skip_entry(library, archive):
    status = library.archive_read_data_skip(archive)
    return status, status == OK and read_next(library, archive)[1]


# Existing operations on one reader state. Compose the same probe with each one.
OBSERVERS = {
    "archive_read_data": lambda library, archive: read_bytes(library, archive, PAYLOAD),
    "archive_read_data_block": read_blocks,
    "archive_read_data_into_fd": read_to_fd,
    "archive_read_next_header": read_next,
    "archive_read_data_skip": skip_entry,
}


def observe(library, fixtures, observers=OBSERVERS):
    observation = {}
    for format_name, contents in fixtures.items():
        traces = {}
        for probe in (False, True):
            results = {}
            for name, observer in observers.items():
                with reader(library, format_name, contents) as archive:
                    seek = library.archive_seek_data(archive, 0, os.SEEK_CUR) if probe else None
                    status, usable = observer(library, archive)
                    results[name] = dict(seek_status=seek, operation_result=status, usable=usable)
            traces["after_seek" if probe else "without_seek"] = results
        observation[format_name] = traces
    return observation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("libraries", nargs=3, type=Path, metavar="LIBARCHIVE")
    options = parser.parse_args()
    expected = {"3.8.7": (FATAL, True), "3.8.8": (FATAL, False), "3.8.9": (FAILED, True)}
    fixtures = {name: archive_bytes(name) for name in ("tar", "zip")}
    report = {}
    for version, path in zip(expected, options.libraries, strict=True):
        library = api(path)
        actual = library.archive_version_string().decode()
        if actual != f"libarchive {version}":
            raise SystemExit(f"{path}: got {actual}, expected {version}")
        results = observe(library, fixtures)
        report[version] = results
        for format_name, traces in results.items():
            for name, row in traces["without_seek"].items():
                if not row["usable"]:
                    raise SystemExit(f"{version}/{format_name}/{name}: baseline failed: {row}")
            for name, row in traces["after_seek"].items():
                label = f"{version}/{format_name}/{name}"
                if (row["seek_status"], row["usable"]) != expected[version]:
                    raise SystemExit(f"{label}: unexpected result after probe: {row}")
                if version == "3.8.8" and row["operation_result"] != FATAL:
                    raise SystemExit(f"{label}: expected a fatal result after probe: {row}")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
