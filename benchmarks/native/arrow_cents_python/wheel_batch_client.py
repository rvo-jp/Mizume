"""Check a named-batch caller after upgrading an installed Mizume wheel."""
import importlib.util
import json
import sys

import nanoarrow as arrow

from mizume_arrow_cents import ZoneTotal, aggregate_batches


def batch(name="PULocationID"):
    schema = arrow.struct({"total_amount": arrow.float64(), "unused": arrow.int32(),
                           name: arrow.int32()}, nullable=False)
    columns = [
        arrow.c_array([1.25, None, -2.50], arrow.float64()),
        arrow.c_array([101, 102, 103], arrow.int32()),
        arrow.c_array([1, 1, None], arrow.int32()),
    ]
    return arrow.c_array_from_buffers(schema, 3, [None], null_count=0, children=columns)


def check():
    for name in ("pyarrow", "benchmarks"):
        if importlib.util.find_spec(name) is not None:
            raise RuntimeError(f"{name} must be absent from the consumer environment")
    assert aggregate_batches(iter([batch(), batch()])) == (
        ZoneTotal(1, 4, 2, 250), ZoneTotal(None, 2, 2, -500),
    )
    try:
        aggregate_batches(iter([batch(), batch("renamed_zone")]))
    except ValueError as error:
        assert "PULocationID" in str(error)
    else:
        raise AssertionError("a missing projected field was accepted")
    return {"python": sys.version.split()[0], "nanoarrow": arrow.__version__,
            "checks": ["named_batches", "extra_field", "late_missing_field"]}


if __name__ == "__main__":
    print(json.dumps(check()))
