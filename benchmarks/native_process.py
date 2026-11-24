"""Resource usage of a single freshly launched process, including startup."""

import os
import signal
import subprocess
import sys
import time


def measured(command, *, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
    # Called from the main thread of a benchmark CLI. wait4 returns usage for this exact child.
    if sys.platform not in ("darwin", "linux"):
        raise ValueError("peak RSS units are supported on Darwin and Linux")
    start = time.monotonic_ns()
    with subprocess.Popen(command, stdin=stdin, stdout=stdout, stderr=stderr) as proc:
        def deadline(signum, frame):
            raise TimeoutError("measured process took over 30 seconds")

        previous = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(30)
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
