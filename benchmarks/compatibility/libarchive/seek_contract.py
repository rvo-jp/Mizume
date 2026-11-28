"""Exercise continuation of real readers with two causes of a negative seek result."""
from argparse import ArgumentParser
from binascii import a2b_uu
from contextlib import contextmanager
import ctypes as c
import json
import os
from pathlib import Path

from benchmarks.compatibility import libarchive_seek_history as history
from .state_effects import change_in_writes, inspect_probe, reader_path

READ = c.CFUNCTYPE(c.c_ssize_t, c.c_void_p, c.c_void_p, c.POINTER(c.c_void_p))
SEEK = c.CFUNCTYPE(c.c_int64, c.c_void_p, c.c_void_p, c.c_int64, c.c_int)
RAR_ENTRY = b'test.txt'
RAR_CONTENTS = b'test text document\r\n'


def more_signatures(library):
    ptr = c.c_void_p
    prototypes = {
        'archive_entry_new': (ptr,),
        'archive_entry_free': (None, ptr),
        'archive_read_next_header2': (c.c_int, ptr, ptr),
        'archive_format': (c.c_int, ptr),
        'archive_read_support_format_rar': (c.c_int, ptr),
        'archive_read_set_callback_data': (c.c_int, ptr, ptr),
        'archive_read_set_read_callback': (c.c_int, ptr, READ),
        'archive_read_set_seek_callback': (c.c_int, ptr, SEEK),
        'archive_read_open1': (c.c_int, ptr),
    }
    for name, (returned, *arguments) in prototypes.items():
        fn = getattr(library, name)
        fn.restype = returned
        fn.argtypes = arguments


def next_header_caller_owned(library, handle):
    entry = library.archive_entry_new()
    if not entry:
        raise ValueError('archive_entry_new failed')
    try:
        status = library.archive_read_next_header2(handle, entry)
        if status != history.OK:
            return status, False
        correct = (library.archive_entry_pathname(entry) == history.NEXT_ENTRY
                   and history.read_bytes(library, handle, history.NEXT_PAYLOAD)[1])
        return status, correct
    finally:
        library.archive_entry_free(entry)


def format_code(library, handle):
    code = library.archive_format(handle)
    return code, code != 0


@contextmanager
def seekable_rar_reader(library, contents, fail):
    handle = library.archive_read_new()
    if not handle:
        raise ValueError('archive_read_new failed')
    buffer = c.create_string_buffer(contents)
    position = 0
    seeks = []

    @READ
    def read(_archive, _data, out):
        nonlocal position
        remaining = len(contents) - position
        out[0] = c.addressof(buffer) + position
        position += remaining
        return remaining

    @SEEK
    def seek(_archive, _data, offset, whence):
        nonlocal position
        seeks.append((offset, whence))
        if fail:
            return history.FATAL
        relative = {os.SEEK_SET: 0, os.SEEK_CUR: position, os.SEEK_END: len(contents)}
        new_position = relative[whence] + offset
        if not 0 <= new_position <= len(contents):
            return history.FATAL
        position = new_position
        return position

    try:
        assert library.archive_read_support_format_rar(handle) == history.OK
        assert library.archive_read_set_callback_data(handle, buffer) == history.OK
        assert library.archive_read_set_read_callback(handle, read) == history.OK
        assert library.archive_read_set_seek_callback(handle, seek) == history.OK
        assert library.archive_read_open1(handle) == history.OK
        assert history.next_header(library, handle) == (history.OK, RAR_ENTRY)
        yield handle, seeks
    finally:
        library.archive_read_free(handle)


def transport(library, contents):
    results = {}
    for name, fail in [('successful_seek', False), ('transport_failure', True)]:
        with seekable_rar_reader(library, contents, fail) as (handle, calls):
            assert not calls
            seek = library.archive_seek_data(handle, 0, os.SEEK_SET)
            assert calls
            result, intact = history.read_bytes(library, handle, RAR_CONTENTS)
            results[name] = dict(seek_status=seek, callback_calls=len(calls),
                                 operation_result=result, usable=intact)
    return results


def probe_obligations(control, candidate, names):
    rows = {}
    for fixture, result in candidate.items():
        for name in names:
            baseline = control[fixture]['without_seek'][name]
            before = result['without_seek'][name]
            after = result['after_seek'][name]
            ready = before == baseline and before['usable']
            actual = after['operation_result'], after['usable']
            expected = before['operation_result'], before['usable']
            rows[f'{fixture}:{name}'] = dict(
                seek_status=after['seek_status'], ready=ready,
                still_usable=after['usable'],
                preservation=ready and after['seek_status'] < 0 and actual == expected,
                strict_old_status=after == control[fixture]['after_seek'][name],
            )
    return rows


def main(root):
    fixtures = {name: history.archive_bytes(name) for name in ('tar','zip')}
    tests = root/'libarchive-3.8.9/libarchive/test'
    rar = b''.join(a2b_uu(line) for line in (tests/'test_read_format_rar.rar.uu').read_bytes().splitlines()[1:-1])
    observers = dict(history.OBSERVERS, archive_read_next_header2=next_header_caller_owned,
                     archive_format=format_code)
    readings = {}
    before_writes = None
    for version in ("3.8.7", "3.8.8", "3.8.9"):
        build = root / ("build-" + version)
        lib = history.api(build / "libarchive/libarchive.dylib")
        more_signatures(lib)
        writes, accesses = inspect_probe(build, "archive_read_new", "archive_seek_data")
        delta = None if before_writes is None else change_in_writes(before_writes, writes)
        readings[version] = dict(delta=delta, access_index=accesses,
                                 native=history.observe(lib, fixtures, observers), rar=transport(lib, rar))
        before_writes = writes

    # Model the preservation obligation from the first observed change. Use the
    # same fields and approved observations to check the subsequent release.
    change = readings["3.8.8"]["delta"]
    fields = sorted({write[0] for write in (*change["added"], *change["removed"])})
    baseline = readings["3.8.7"]["native"]
    for row in readings.values():
        accesses = row.pop("access_index")
        row["paths"] = {
            mode: {
                name: {field: reader_path(accesses, name, field, dispatched) for field in fields}
                for name in observers
            }
            for mode, dispatched in (("direct", False), ("with_dispatch", True))
        }
        selected = sorted(name for name, paths in row["paths"]["with_dispatch"].items()
                          if any(path is not None for path in paths.values()))
        row["obligations"] = probe_obligations(baseline, row["native"], selected)
    return dict(changed_fields=fields, versions=readings)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path, help="directory with build-<version> and libarchive-3.8.9")
    args = parser.parse_args()
    print(json.dumps(main(args.work.resolve()), indent=2))
