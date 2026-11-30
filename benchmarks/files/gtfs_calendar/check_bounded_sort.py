"""Check ordinal preservation and failure containment in the bounded-sort study."""

from argparse import ArgumentParser
import json
import os
from pathlib import Path
import shlex
from shutil import which
import signal
from subprocess import PIPE, Popen, run
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep


HEADER = 'trip_id,stop_sequence,stop_id,arrival_time,departure_time\n'
BEFORE = HEADER + 'A!,2,S,,\n"A",010,F,25:00:00,\nA,2,"Q""z",,\nA,004,Removed,,\n'
AFTER = HEADER + 'A,10,F,25:00:00,\nN,1,New,,\n"A!",02,S,,\nA,02,"Q""z",0:00:00,\n'
DUPLICATE = HEADER + 'A,0010,F,25:00:00,\nN,1,New,,\n"A",10,L,,\n'
EXPECTED = {"matched": 2, "changed": 1, "left_only": 1, "right_only": 1}


def executable(path, script):
    path.write_text("#!/bin/sh\nset -eu\n" + script)
    path.chmod(0o700)
    return path


def require_refusal(result, scratch, diagnostic):
    assert (result.returncode, result.stdout) == (1, b""), result
    assert diagnostic in result.stderr, result
    assert not list(scratch.iterdir()), list(scratch.iterdir())


def no_active_child(marker):
    pid = int(marker.read_text())
    status = run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, timeout=2)
    assert not status.stdout.strip() or status.stdout.lstrip().startswith(b"Z"), status
    marker.unlink()


def check(projector, dirpath, codec):
    before, after = dirpath / "before.csv", dirpath / "after.csv"
    scratch = dirpath / "scratch"
    scratch.mkdir()
    before.write_text(BEFORE)
    after.write_text(AFTER)
    command = [
        sys.executable, "-m", "benchmarks.files.gtfs_calendar.compare_bounded",
        "--projector", projector, "--scratch", scratch, before, after,
    ]
    codec_arg = ["--codec", codec]
    control = [sys.executable, "-m", "benchmarks.files.gtfs_calendar.compare_unsorted", *command[3:]]
    for mode in (control, command, [*command, *codec_arg]):
        result = run(mode, capture_output=True, check=True, timeout=12)
        assert not result.stderr and json.loads(result.stdout) == EXPECTED, result

    after.write_text(DUPLICATE)
    issue = b"duplicate_stop_key in after at original record 4"
    require_refusal(run(control, capture_output=True, timeout=12), scratch, issue)
    proxies = dirpath / "proxies"
    proxies.mkdir()
    native_sort = shlex.quote(which("sort"))
    replacement = dirpath / "replacement.csv"
    replacement.write_text(AFTER)
    executable(proxies / "sort", f'''if test -f after.stage; then
  mv {shlex.quote(str(replacement))} {shlex.quote(str(after))}
fi
exec {native_sort} "$@"
''')
    env = {**os.environ, "PATH": str(proxies) + os.pathsep + os.environ["PATH"]}
    require_refusal(run([*command, *codec_arg], capture_output=True, timeout=12, env=env), scratch, issue)
    assert after.read_text() == AFTER and not replacement.exists()

    after.write_text(HEADER + 'A,10,F,25:00:00,\nN,1,bad"quote,,\n')
    require_refusal(run([*command, *codec_arg], capture_output=True, timeout=12),
                    scratch, b"invalid_csv")
    after.write_text(AFTER)

    actual_codec = shlex.quote(str(codec))
    corruption = executable(dirpath / "codec-crc", f'''if test "$#" = 4 && test "$4" = after.stage; then
  {shlex.quote(sys.executable)} - "$4" <<'PYCODE'
from pathlib import Path
import sys
with Path(sys.argv[1]).open("r+b") as frame:
    frame.seek(-1, 2)
    tail = frame.read(1)
    frame.seek(-1, 2)
    frame.write(bytes([tail[0] ^ 1]))
PYCODE
fi
exec {actual_codec} "$@"
''')
    require_refusal(run([*command, "--codec", corruption], capture_output=True, timeout=12),
                    scratch, b"contentChecksum")

    fail_late = executable(dirpath / "codec-late", f'''if test "$#" = 4 && test "$4" = after.stage; then
  {actual_codec} "$@"
  exit 79
fi
exec {actual_codec} "$@"
''')
    require_refusal(run([*command, "--codec", fail_late], capture_output=True, timeout=12),
                    scratch, b"exit status 79")

    executable(proxies / "sort", f'''printf 'compressor fell back to raw runs\\n' >&2
exec {native_sort} "$@"
''')
    require_refusal(run([*command, *codec_arg], env=env, capture_output=True, timeout=12),
                    scratch, b"compressor fell back to raw runs")

    marker = dirpath / "waiting-pid"
    blocked = executable(dirpath / "codec-blocked", f'''if test "$#" = 4 && test "$4" = after.stage; then
  printf '%s\\n' "$$" > {shlex.quote(str(marker))}
  exec sleep 120
fi
exec {actual_codec} "$@"
''')
    controlled = [*command, "--codec", blocked]
    result = run([*controlled, "--timeout", "2"], capture_output=True, timeout=12)
    require_refusal(result, scratch, b"comparison exceeded")
    no_active_child(marker)

    with Popen(controlled, stdout=PIPE, stderr=PIPE) as parent:
        try:
            limit = monotonic() + 5
            while not marker.exists():
                if parent.poll() is not None or monotonic() >= limit:
                    raise ValueError("decoder did not reach the interruption point")
                sleep(0.02)
            parent.send_signal(signal.SIGTERM)
            output, diagnostic = parent.communicate(timeout=5)
            assert parent.returncode == 130 and not output and b"interrupted" in diagnostic
            assert not list(scratch.iterdir())
            no_active_child(marker)
        finally:
            if parent.poll() is None:
                parent.kill()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("projector", type=lambda argument: Path(argument).resolve(strict=True))
    parser.add_argument("codec", type=lambda argument: Path(argument).resolve(strict=True))
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-bounded-sort-check-") as directory:
        check(args.projector, Path(directory), args.codec)
    print("counts, original record, invalid CSV, frame CRC, late failure, fallback, deadline and interruption checked")


if __name__ == "__main__":
    main()
