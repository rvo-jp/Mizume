"""Build the current checkout and run its independent regression tests."""

import argparse
import json
import os
from pathlib import Path
from shutil import which
import subprocess
import sys
import unittest

from benchmarks.support import ROOT, TEST_BINARY_ENV


def build_binary():
    result = subprocess.run(
        ["cargo", "build", "--release", "--locked", "--bin", "mizume",
         "--message-format=json-render-diagnostics"],
        cwd=ROOT, text=True, stdout=subprocess.PIPE,
    )
    executable = None
    for line in result.stdout.splitlines():
        event = json.loads(line)
        if event["reason"] == "compiler-message":
            message = event["message"].get("rendered")
            if message:
                print(message, end="", file=sys.stderr)
        if event["reason"] == "compiler-artifact" and event.get("executable"):
            if event["target"]["name"] == "mizume" and "bin" in event["target"]["kind"]:
                executable = Path(event["executable"]).resolve()
    result.check_returncode()
    if executable is None or not executable.is_file():
        raise ValueError("Cargo did not report a Mizume executable for this checkout")
    return executable


def configure_solver(allow_missing):
    override = os.environ.get("MIZUME_Z3")
    if override is not None and (not Path(override).is_absolute() or not which(override)):
        raise ValueError("MIZUME_Z3 must be the absolute path of an executable Z3")
    solver = override or which("z3")
    if solver is None:
        if not allow_missing:
            raise ValueError("Z3 is required. Install it, set MIZUME_Z3, or use --allow-missing-z3.")
        print("Z3 unavailable. Proof-dependent checks can be skipped.", file=sys.stderr)
        return
    solver = str(Path(solver).resolve())
    version = subprocess.check_output([solver, "-version"], text=True, timeout=5).strip()
    if not version.startswith("Z3 version "):
        raise ValueError(f"{solver} did not report a Z3 version")
    os.environ["MIZUME_Z3"] = solver
    print(f"{version} ({solver})", file=sys.stderr)


def test_ids(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from test_ids(test)
        else:
            yield test.id()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", action="append", default=[], metavar="PATTERN",
                        help="Run tests that match a name substring or a pattern containing '*'.")
    parser.add_argument("--list", action="store_true", help="List the selected tests without building.")
    parser.add_argument("--allow-missing-z3", action="store_true",
                        help="Run without Z3 and report that proof-dependent checks may be skipped.")
    args = parser.parse_args()
    try:
        if not args.list:
            configure_solver(args.allow_missing_z3)
            binary = build_binary()
            os.environ[TEST_BINARY_ENV] = str(binary)
            print(f"Testing {binary}", file=sys.stderr)
        loader = unittest.TestLoader()
        loader.testNamePatterns = [p if "*" in p else f"*{p}*" for p in args.k] or None
        suite = loader.discover(str(ROOT / "benchmarks"), pattern="test_*.py", top_level_dir=str(ROOT))
    except (OSError, subprocess.SubprocessError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    if not suite.countTestCases():
        print("No regression tests matched.", file=sys.stderr)
        return 1
    if args.list:
        if loader.errors:
            print("\n".join(loader.errors), file=sys.stderr)
            return 1
        print("\n".join(test_ids(suite)))
        return 0
    return 0 if unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
