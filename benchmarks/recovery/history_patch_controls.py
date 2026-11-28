"""Use ordinary Git hunks and the same native grader to repair the XXH32 text controls."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from benchmarks.support import ROOT
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.compatibility.xxhash.integrated_maintenance import audit, upstream_client
from benchmarks.migration.migration_replay import digest, restore, write_sources
from benchmarks.compatibility.xxhash.xxhash_trials import files, safe_error


ARMS = ("rust", "cpp")
SOURCE = {".rs", ".h", ".hpp", ".c", ".cc", ".cxx", ".cpp"}
HUNK = re.compile(rb"^@@ [-+]\d+(?:,\d+)? [-+]\d+(?:,\d+)? @@", re.M)


def history(arm, root):
    report = ROOT / f"docs/measurements/integrated-maintenance-{arm}.jsonl"
    rows = list(map(json.loads, report.read_bytes().splitlines()))
    introduction, = [row for row in rows if row.get("phase") == "add_handoff"]
    recovery, = [row for row in rows if row.get("phase") == "recovery" and row.get("passed")]
    old, current = root / "older", root / "fault"
    source = report.with_suffix(".sources")
    restore(source, introduction["output_sha256"], old)
    restore(source, recovery["input_sha256"], current)
    return old, current, recovery["output_sha256"]


def initialize(root, old, current):
    write_sources(root, old)
    git(root, "init", "--quiet")
    git(root, "add", "--force", "--", *sorted(old))
    git(root, "commit", "--quiet", "-m", "Passing release")
    for name in old.keys() - current.keys():
        (root / name).unlink()
    write_sources(root, current)
    git(root, "add", "-A", "--force", "--", ".")
    git(root, "commit", "--quiet", "-m", "Release with regression")
    return git(root, "rev-parse", "HEAD").decode().strip()


def candidates(root, head=None):
    args = ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames"]
    revisions = ("HEAD",) if head is None else (f"{head}^", head)
    paths = git(root, *args, "--name-only", "-z", *revisions, "--")
    for path in paths.decode().split("\0"):
        if not path or Path(path).suffix not in SOURCE:
            continue
        patch = git(root, "--literal-pathspecs", *args, "-U0", *revisions, "--", path)
        offsets = [m.start() for m in HUNK.finditer(patch)]
        if not offsets:
            raise ValueError("expected a text change for " + path)
        offsets.append(len(patch))
        header = patch[:offsets[0]]
        for start, end in zip(offsets, offsets[1:]):
            yield path, patch[start:end].splitlines()[0].decode(), header + patch[start:end]


def observe(arm, root, client, binary, report):
    old, current, expected = history(arm, root)
    prior, fault = files(old), files(current)
    previous_checks = audit(old, arm, "add", binary, client, prior)
    fault_checks = audit(current, arm, "fault", binary, client, fault)
    checkout = root / "history"
    checkout.mkdir()
    head = initialize(checkout, prior, fault)
    started = time.perf_counter()
    repairs = list(candidates(checkout, head))
    if len(repairs) > 8:
        raise ValueError("the source recovery test uses the same eight-candidate limit")
    passing = []
    print(json.dumps({"arm":arm,"head":head,"checked_candidates":len(repairs),"expected_sha256":expected,
                      "previous_checks":previous_checks,"fault_checks":fault_checks}), file=report, flush=True)
    for index, (path, hunk, patch) in enumerate(repairs, 1):
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            project = Path(tmp)
            write_sources(project, fault)
            result = subprocess.run(["git","apply","--reverse","--unidiff-zero","--whitespace=nowarn","-"],
                                    input=patch, cwd=project, capture_output=True, timeout=20)
            if result.returncode:
                raise ValueError("Git could not reverse an isolated hunk from the current revision")
            row = {"arm":arm, "candidate":index,"path":path,"hunk":hunk,
                   "sha256":digest(files(project, fault))}
            try:
                row["checks"] = audit(project, arm, "recovery", binary, client, fault)
                passing.append(row["sha256"])
                row["passed"] = True
            except (ValueError, OSError, KeyError, subprocess.SubprocessError) as error:
                row["passed"] = False
                row["failure"] = safe_error(error)
            print(json.dumps(row), file=report, flush=True)
    print(json.dumps({"arm":arm,"seconds":time.perf_counter() - started,"accepted":passing,
                      "reproduced_accepted_result":passing == [expected]}), file=report, flush=True)
    if passing != [expected]:
        raise ValueError("source candidate did not uniquely reproduce the accepted solution")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("report", type=Path)
    cli.add_argument("--checkout", required=True, type=Path)
    cli.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = cli.parse_args()
    with args.report.open("x") as report, tempfile.TemporaryDirectory(prefix="mizume-git-controls-") as temp:
        root = Path(temp).resolve()
        upstream = root / "upstream"
        upstream.mkdir()
        client = upstream_client(args.checkout.resolve(), upstream)
        for arm in ARMS:
            workspace = root / arm
            workspace.mkdir()
            observe(arm, workspace, client, args.binary.resolve(), report)


if __name__ == "__main__":
    main()
