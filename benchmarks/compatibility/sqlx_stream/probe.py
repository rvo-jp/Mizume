"""Read SQLx results and independently reopen each database to collect the saved rows."""

from contextlib import closing
import ctypes
import json
from pathlib import Path
import sqlite3
import sys


def observe(artifact, views, cases):
    native = ctypes.CDLL(artifact)
    reports = {}
    for view in views:
        function = getattr(native, view)
        function.argtypes = (ctypes.c_int32, ctypes.c_void_p, ctypes.c_size_t)
        function.restype = ctypes.c_int32
        observations = {}
        for index, (name, inputs) in enumerate(cases.items()):
            db = Path(f"sqlx-{index}.sqlite").resolve()
            trace = Path(f"trace-{index}.json")
            if db.exists() or trace.exists():
                raise RuntimeError(f"unexpected observation files for {view}/{name}")
            sql = inputs["sql"].encode("utf-8")
            buffer = ctypes.create_string_buffer(sql)
            status = function(index, buffer, len(sql))
            if status:
                raise RuntimeError(f"SQLx returned {status} in {view}/{name}")
            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)) as connection:
                rows = [row for row, in connection.execute("SELECT id FROM jobs ORDER BY id")]
            observations[name] = dict(trace=json.loads(trace.read_text()), state=rows)
            db.unlink()
            trace.unlink()
        reports[view] = observations
    return reports


if __name__ == "__main__":
    artifact, *paths = sys.argv[1:]
    if len(paths) == 2:
        views = DEFAULT_VIEWS
    else:
        manifest, *paths = paths
        views = Path(manifest).read_text().splitlines()
    report, input_file = map(Path, paths)
    cases = json.loads(input_file.read_text())
    report.write_text(json.dumps(observe(artifact, views, cases)))
