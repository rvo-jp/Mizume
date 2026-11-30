"""Compare stop-time snapshots while retaining original records in sorted stages."""

from argparse import ArgumentParser
from contextlib import ExitStack, contextmanager
import json
import os
import signal
from pathlib import Path
from shutil import which
import subprocess
import sys
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT, capture_process

from .compare_unsorted import projected_row
from .stop_time_diff import count_differences
from .stop_times import ORDER, project_stop_times


@contextmanager
def child(command, **streams):
    process = subprocess.Popen(command, **streams)
    try:
        yield process
        status = process.wait()
        if status:
            raise subprocess.CalledProcessError(status, command)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()
        if process.stdout is not None:
            process.stdout.close()


def stage(projector, source, destination, codec):
    raw = Path("validated.tsv")
    project_stop_times(projector, source, raw, timeout=None)
    sort = [*ORDER, "-S", "64M", "-T", "."]
    if codec:
        sort += ["--compress-program", codec]
    with raw.open("rb") as data, destination.open("xb") as output, ExitStack() as stack:
        tagged = stack.enter_context(child(
            ["awk", '{printf "%s\\t%d\\n", $0, NR+1}'], stdin=data, stdout=subprocess.PIPE,
        ))
        ordered = stack.enter_context(child(
            sort, stdin=tagged.stdout, stdout=subprocess.PIPE if codec else output,
        ))
        tagged.stdout.close()
        if codec:
            stack.enter_context(child([codec, "-q", "-c"], stdin=ordered.stdout, stdout=output))
            ordered.stdout.close()
    raw.unlink()


def ordered_rows(stream, side):
    previous = None
    for row in stream:
        data, separator, record = row.removesuffix(b"\n").rpartition(b"\t")
        if not row.endswith(b"\n") or not separator or not record.isdigit():
            raise ValueError(f"invalid staged record in {side}")
        key, values = projected_row(data + b"\n", side)
        if key == previous:
            raise ValueError(f"duplicate_stop_key in {side} at original record {int(record)}")
        if previous is not None and key < previous:
            raise ValueError(f"stop-time projection is still unordered in {side}")
        previous = key
        yield key, values


def worker(projector, before, after, codec):
    sources = {"before": Path(before), "after": Path(after)}
    stages = {side: Path(side + ".stage") for side in sources}
    for side, source in sources.items():
        try:
            stage(projector, source, stages[side], codec)
        except ValueError as error:
            raise ValueError(f"{side}: {error}") from error
    with ExitStack() as stack:
        streams = []
        for side, path in stages.items():
            if codec:
                decoder = stack.enter_context(child([codec, "-q", "-d", "-c", path], stdout=subprocess.PIPE))
                stream = decoder.stdout
            else:
                stream = stack.enter_context(path.open("rb"))
            streams.append(ordered_rows(stream, side))
        result = count_differences(*streams)
    print(json.dumps(result, separators=(",", ":")))


def run_worker(*args):
    try:
        worker(*args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def compare_bounded(projector, before, after, *, workspace, codec, timeout):
    # Every worker command joins the worker's process group. Keep scratch owned by
    # the parent so a deadline can kill the worker and its tools before cleanup.
    bootstrap = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from benchmarks.files.gtfs_calendar.compare_bounded import run_worker; "
        "raise SystemExit(run_worker(*sys.argv[1:]))"
    )
    command = [sys.executable, "-I", "-c", bootstrap, ROOT, projector, before, after, codec or ""]
    status, output, stderr, _ = capture_process(command, workspace, timeout, env={**os.environ, "LC_ALL": "C"})
    if status is None:
        raise TimeoutError(f"stop-time comparison exceeded {timeout} seconds")
    if status != 0 or stderr:
        # Some sort implementations warn and fall back to raw spill when the
        # requested compressor cannot start. Treat that warning as failure too.
        raise ValueError(stderr.decode(errors="replace").strip() or f"worker exited {status}")
    return json.loads(output)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--projector", required=True, type=Path)
    parser.add_argument("--scratch", type=Path)
    parser.add_argument("--codec", help="lz4-compatible executable for sort runs and sorted stages")
    parser.add_argument("--timeout", default=120.0, type=float)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    args = parser.parse_args()
    if not 0 < args.timeout < float("inf"):
        parser.error("--timeout must be positive and finite")
    try:
        projector = args.projector.resolve(strict=True)
        before, after = (path.resolve(strict=True) for path in (args.before, args.after))
        codec = which(args.codec) if args.codec else None
        if args.codec and not codec:
            raise ValueError("requested compressor is unavailable")
        codec = Path(codec).resolve(strict=True) if codec else None
        with TemporaryDirectory(prefix="mizume-stop-sort-", dir=args.scratch) as scratch:
            summary = compare_bounded(projector, before, after, workspace=Path(scratch),
                                      codec=codec, timeout=args.timeout)
    except KeyboardInterrupt:
        print("stop-time comparison interrupted", file=sys.stderr)
        return 130
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(json.dumps(summary, separators=(",", ":")))
    return 0


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    raise SystemExit(main())
