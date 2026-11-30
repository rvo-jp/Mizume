"""Project stop-time values with the native component and put them in database order."""

import os
from pathlib import Path
from shutil import copyfileobj
from subprocess import run
from tempfile import TemporaryDirectory


ORDER = ("sort", "-s", "-t", "\t", "-k2,2", "-k3,3n")


def project_stop_times(projector, source, projected, *, timeout=120):
    result = run([projector, source, projected], capture_output=True, text=True, timeout=timeout)
    if result.returncode or result.stdout or result.stderr:
        diagnostic = result.stderr.strip() or f"exit {result.returncode}"
        raise ValueError(f"stop_times projection failed: {diagnostic}")


def already_ordered(projected):
    check = run([*ORDER, "-C", projected], env={**os.environ, "LC_ALL": "C"}, timeout=120)
    if check.returncode not in (0, 1):
        check.check_returncode()
    return check.returncode == 0


def sort_stop_times(projected, destination, *, scratch=None, buffer=None):
    limits = ["-T", scratch] if scratch is not None else []
    if buffer is not None:
        limits += ["-S", buffer]
    run([*ORDER, *limits, projected], stdout=destination,
        env={**os.environ, "LC_ALL": "C"}, timeout=120, check=True)


def append_stop_times(projector, source, output):
    with TemporaryDirectory(prefix="sort-stops-", dir=output.parent) as temporary:
        projected = Path(temporary) / "source.tsv"
        project_stop_times(projector, source, projected)
        count = int(run(["wc", "-l", projected], capture_output=True, timeout=30, check=True).stdout.split()[0])
        ordered = already_ordered(projected)
        with output.open("ab") as handle:
            if ordered:
                with projected.open("rb") as raw:
                    copyfileobj(raw, handle)
            else:
                sort_stop_times(projected, handle)
    return {"rows": count, "already_ordered": ordered}
