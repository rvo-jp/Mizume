"""Resource usage of a single freshly launched process, including startup."""

import os
import signal
import subprocess
import sys
import time


def solver_tracker(directory):
    tracker = directory / "count-z3"
    tracker.write_text('#!/bin/sh\nprintf "x\\n" >> "$MIZUME_SOLVER_LOG"\nexec "$MIZUME_SOLVER_BINARY" "$@"\n')
    tracker.chmod(0o700)
    return tracker


def measured(command, *, cwd=None, timeout=30, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
    # Called from the main thread of a benchmark CLI. wait4 returns usage for this exact child.
    if sys.platform not in ("darwin", "linux"):
        raise ValueError("peak RSS units are supported on Darwin and Linux")
    start = time.monotonic_ns()
    with subprocess.Popen(command, cwd=cwd, stdin=stdin, stdout=stdout, stderr=stderr) as proc:
        def deadline(signum, frame):
            raise TimeoutError(f"measured process took over {timeout} seconds")

        previous = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(timeout)
        try:
            _, status, usage = os.wait4(proc.pid, 0)
            elapsed = time.monotonic_ns() - start
            proc.returncode = os.waitstatus_to_exitcode(status)
        except TimeoutError:
            proc.kill()
            raise
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
    metrics = {"wall_ns": elapsed, "user_seconds": usage.ru_utime, "system_seconds": usage.ru_stime,
               "max_rss_bytes": usage.ru_maxrss * (1024 if sys.platform == "linux" else 1)}
    return proc.returncode, metrics
