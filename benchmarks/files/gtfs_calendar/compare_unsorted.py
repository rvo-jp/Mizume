"""Compare validated stop-time snapshots whose input row order may differ."""

from argparse import ArgumentParser
from contextlib import closing
import json
from pathlib import Path
from subprocess import CalledProcessError, TimeoutExpired
import sys
from tempfile import TemporaryDirectory

from .stop_times import already_ordered, project_stop_times, sort_stop_times
from .stop_time_diff import count_differences


class DuplicateStopKey(ValueError):
    def __init__(self, key, side):
        self.key = key
        self.side = side
        super().__init__(f"duplicate_stop_key in {side}")


def projected_row(row, source):
    kind, trip, sequence, stop, arrival, departure = row.removesuffix(b"\n").split(b"\t")
    if kind != b"stop" or not row.endswith(b"\n"):
        raise ValueError(f"invalid projected stop-time row: {source}")
    return (trip, int(sequence)), (stop, arrival, departure)


def projected_rows(path):
    with path.open("rb") as stream:
        for row in stream:
            yield projected_row(row, path.name)


def unique_rows(path, side):
    prior = None
    for key, fields in projected_rows(path):
        if prior == key:
            raise DuplicateStopKey(key, side)
        if prior is not None and prior > key:
            raise ValueError(f"stop-time projection is still unordered in {side}")
        prior = key
        yield key, fields


def original_duplicate(path, conflict):
    first = False
    for record, (key, _) in enumerate(projected_rows(path), 2):
        if key == conflict.key:
            if first:
                return record
            first = True
    raise ValueError("duplicate key was absent from the validated projection")


def compare_unsorted(projector, before, after, *, workspace, sort_buffer="64M"):
    projected, ordered = {}, {}
    for side, source in (("before", before), ("after", after)):
        raw = workspace / f"{side}.tsv"
        try:
            project_stop_times(projector, source, raw)
        except ValueError as error:
            raise ValueError(f"{side}: {error}") from error
        projected[side] = raw
        if already_ordered(raw):
            ordered[side] = raw
        else:
            arranged = workspace / f"{side}-ordered.tsv"
            with arranged.open("xb") as output:
                sort_stop_times(raw, output, scratch=workspace, buffer=sort_buffer)
            ordered[side] = arranged
    try:
        with closing(unique_rows(ordered["before"], "before")) as left, \
                closing(unique_rows(ordered["after"], "after")) as right:
            return count_differences(left, right)
    except DuplicateStopKey as error:
        record = original_duplicate(projected[error.side], error)
        raise ValueError(f"{error} at original record {record}") from error


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--projector", required=True, type=Path)
    parser.add_argument("--scratch", help="place temporary projections and sort runs here", type=Path)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        before, after = (path.resolve(strict=True) for path in (args.before, args.after))
        projector = args.projector.resolve(strict=True)
        with TemporaryDirectory(prefix="mizume-unordered-stops-", dir=args.scratch) as scratch:
            summary = compare_unsorted(projector, before, after, workspace=Path(scratch))
    except (CalledProcessError, OSError, TimeoutExpired, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(summary, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
