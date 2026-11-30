"""Project stop-time values with the native component and put them in database order."""

import os
from pathlib import Path
from shutil import copyfileobj
from subprocess import run
from tempfile import TemporaryDirectory


def append_stop_times(projector, source, output):
    with TemporaryDirectory(prefix="sort-stops-", dir=output.parent) as temporary:
        projected = Path(temporary) / "source.tsv"
        result = run([projector, source, projected], capture_output=True, text=True, timeout=120)
        if result.returncode or result.stdout or result.stderr:
            diagnostic = result.stderr.strip() or f"exit {result.returncode}"
            raise ValueError(f"stop_times projection failed: {diagnostic}")
        count = int(run(["wc", "-l", projected], capture_output=True, timeout=30, check=True).stdout.split()[0])
        order = ["sort", "-s", "-t", "\t", "-k2,2", "-k3,3n"]
        locale = {**os.environ, "LC_ALL": "C"}
        check = run([*order, "-C", projected], env=locale, timeout=120)
        if check.returncode not in (0, 1):
            check.check_returncode()
        with output.open("ab") as handle:
            if check.returncode == 0:
                with projected.open("rb") as raw:
                    copyfileobj(raw, handle)
            else:
                run([*order, projected], stdout=handle, env=locale, timeout=120, check=True)
    return {"rows": count, "already_ordered": check.returncode == 0}
