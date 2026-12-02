"""Check the installed wheel in a consumer environment that has only nanoarrow."""
import importlib.util
import json
import sys

import nanoarrow as arrow

from mizume_arrow_cents import MAX_BATCH, ZoneTotal, aggregate


def columns(zones, amounts):
    return arrow.c_array(zones, arrow.int32()), arrow.c_array(amounts, arrow.float64())


def check():
    for name in ("pyarrow", "benchmarks"):
        if importlib.util.find_spec(name) is not None:
            raise RuntimeError(f"{name} must be absent from the consumer environment")
    assert MAX_BATCH == 65_536
    assert aggregate([]) == ()
    assert aggregate([
        columns([1, 1, 2], [1.25, None, -2.50]),
        columns([None, 1, 265], [3.0, 0.125, -0.375]),
    ]) == (
        ZoneTotal(1, 3, 2, 137),
        ZoneTotal(2, 1, 1, -250),
        ZoneTotal(265, 1, 1, -38),
        ZoneTotal(None, 1, 1, 300),
    )
    good = columns([1], [1.25])
    malformed = arrow.c_array([1], arrow.int64()), good[1]
    for invalid, kind in ((malformed, TypeError), (columns([1], [float("inf")]), ValueError)):
        try:
            aggregate([good, invalid])
        except kind:
            pass
        else:
            raise AssertionError(f"expected {kind.__name__}")
    return {"python": sys.version.split()[0], "nanoarrow": arrow.__version__,
            "checks": ["empty", "nullable_and_negative", "type_error", "late_failure"]}


if __name__ == "__main__":
    print(json.dumps(check()))
