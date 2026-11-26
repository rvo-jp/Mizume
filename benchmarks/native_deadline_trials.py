"""Compare wall and CPU deadlines under bounded, controlled scheduling delays."""

import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time


PROGRAM = r"""
#include <errno.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <unistd.h>

static double cpu_seconds(void) {
    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) != 0) _exit(70);
    return usage.ru_utime.tv_sec + usage.ru_utime.tv_usec / 1e6
        + usage.ru_stime.tv_sec + usage.ru_stime.tv_usec / 1e6;
}

int main(int argc, char **argv) {
    if (argc != 3) return 64;
    if (!strcmp(argv[2], "cpu")) {
        struct rlimit limit;
        if (getrlimit(RLIMIT_CPU, &limit) != 0 || limit.rlim_max < 2) return 70;
        limit.rlim_cur = 2;
        if (setrlimit(RLIMIT_CPU, &limit) != 0) return 70;
    }
    if (!strcmp(argv[1], "blocked")) {
        while (pause() == -1 && errno == EINTR) {}
        return 70;
    }
    if (!strcmp(argv[1], "busy")) for (;;) {}
    if (!strcmp(argv[1], "paused") && raise(SIGSTOP) != 0) return 70;
    if (strcmp(argv[1], "quick") && strcmp(argv[1], "paused")) return 64;
    const double finish = cpu_seconds() + 0.12;
    while (cpu_seconds() < finish) {}
    return 41;
}
"""

PROFILES = ("quick", "paused", "busy", "blocked")
POLICIES = {
    "wall_2s": (2, "wall"),
    "wall_4s": (4, "wall"),
    "wall_4s_cpu_2s": (4, "cpu"),
}
RESUME_SECONDS = 2.75
POLL_SECONDS = 0.005


def observe(binary, profile, wall_budget, cpu_policy):
    with subprocess.Popen([binary, profile, cpu_policy], stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as child:
        start = time.monotonic()
        deadline = start + wall_budget
        resume = None
        killed = False
        observed_pause = False
        try:
            while True:
                pid, status, usage = os.wait4(child.pid, os.WNOHANG | os.WUNTRACED)
                if pid and os.WIFSTOPPED(status):
                    if profile != "paused" or observed_pause or os.WSTOPSIG(status) != signal.SIGSTOP:
                        raise RuntimeError("unexpected stop in a deadline trial")
                    observed_pause = True
                    resume = time.monotonic() + RESUME_SECONDS
                elif pid:
                    child.returncode = os.waitstatus_to_exitcode(status)
                    break
                now = time.monotonic()
                if now >= deadline:
                    provisional_pid, status, usage = os.wait4(child.pid, os.WNOHANG)
                    if provisional_pid:
                        child.returncode = os.waitstatus_to_exitcode(status)
                        break
                    os.kill(child.pid, signal.SIGKILL)
                    killed = True
                    _, status, usage = os.wait4(child.pid, 0)
                    child.returncode = os.waitstatus_to_exitcode(status)
                    break
                if resume is not None and now >= resume:
                    os.kill(child.pid, signal.SIGCONT)
                    resume = None
                time.sleep(min(POLL_SECONDS, deadline - now))
        except BaseException:
            if child.returncode is None:
                child.kill()
            raise
        if child.returncode == 41:
            outcome = "completed"
        elif killed and child.returncode == -signal.SIGKILL:
            outcome = "wall_timeout"
        elif child.returncode == -signal.SIGXCPU:
            outcome = "cpu_limit"
        else:
            raise RuntimeError(f"{profile} exited with unexpected status {child.returncode}")
        return {
            "outcome": outcome,
            "wall_seconds": round(time.monotonic() - start, 6),
            "cpu_seconds": round(usage.ru_utime + usage.ru_stime, 6),
            "observed_pause": observed_pause,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repetitions", type=int, default=2)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-native-deadline-") as work:
        path = Path(work)
        source = path / "deadline.c"
        child = path / "deadline"
        source.write_text(PROGRAM)
        subprocess.run(["cc", "-std=c17", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra",
                        "-Werror", source, "-o", child], check=True)
        records = {key: {profile: [] for profile in PROFILES} for key in POLICIES}
        for _ in range(args.repetitions):
            for profile in PROFILES:
                for policy, (wall, cpu) in POLICIES.items():
                    records[policy][profile].append(observe(child, profile, wall, cpu))
    print(json.dumps({"platform": sys.platform, "signal_pause_seconds": RESUME_SECONDS,
                      "trials": records}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
