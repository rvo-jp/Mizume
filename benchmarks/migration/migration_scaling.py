"""Compare completed migration reports one scale axis at a time with a fixed toolchain."""

import argparse
import hashlib
import itertools
import json
from pathlib import Path
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, write_project
from benchmarks.migration.migration_replay import digest, sources
from benchmarks.migration.migration_report import summarize
from benchmarks.migration.public_migration import make_public


SCALES = tuple(itertools.product((2, 32, 200), (0, 200)))


def check_starters(config, rows, binary):
    for arm in ARTIFACTS:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            if config.get("scenario", "internal") == "public":
                make_public(arm, project, binary, config["callers"], config["unrelated"], False)
            else:
                write_project(arm, project, binary, config["callers"], config["unrelated"])
            expected = digest(sources(project, arm))
        if any(row["input_sha256"] != expected for row in rows
               if row["arm"] == arm and row["phase"] in ("uniform", "migration")):
            raise ValueError(f"{arm} starter differs from the registered scale")


def summarize_scales(reports, binary):
    environment = None
    cells = {}
    sessions = set()
    binary_hash = hashlib.sha256(binary.read_bytes()).hexdigest()
    for report in reports:
        data = report.read_bytes()
        header, *rows = map(json.loads, data.splitlines())
        config = header["config"]
        scale = (config["callers"], config["unrelated"])
        shared = {k: v for k, v in config.items() if k not in ("callers", "unrelated")}
        shared.setdefault("scenario", "internal")
        if scale in cells or config["mode"] != "comparison":
            raise ValueError("a scale must have exactly one comparison report")
        versions = config["environment"]
        keys = ("commit", "system", "release", "architecture", "codex", "rustc", "clang", "clangxx",
                "rust_analyzer", "clangd")
        if versions.get("mizume_sha256") != binary_hash or any(not versions.get(k) for k in keys):
            raise ValueError("scale lacks the required toolchain provenance or matching binary")
        if environment is not None and shared != environment:
            raise ValueError("toolchain, scenario or trial settings differ across scales")
        environment = shared
        result = summarize(config, rows)
        observed = {r["session_sha256"] for r in rows if r.get("session_sha256")}
        if not sessions.isdisjoint(observed):
            raise ValueError("session reused across scales")
        sessions.update(observed)
        check_starters(config, rows, binary)
        cells[scale] = {
            "callers": scale[0], "unrelated": scale[1], "report_sha256": hashlib.sha256(data).hexdigest(),
            "stages_recorded": result["stages_recorded"], "assessment": result["assessment"],
            "arms": {arm: {k: v for k, v in info.items() if k != "first_public_edits"}
                     for arm, info in result["summary"].items()},
        }

    differences = []
    for low, high in itertools.combinations(SCALES, 2):
        if low not in cells or high not in cells or (low[0] != high[0] and low[1] != high[1]):
            continue
        if any(cells[s]["arms"][a]["completed"] != 5 for s in (low, high) for a in ARTIFACTS):
            continue
        per_arm = {}
        for arm in ARTIFACTS:
            before = cells[low]["arms"][arm]["median_complete"]
            after = cells[high]["arms"][arm]["median_complete"]
            per_arm[arm] = {metric: after[metric] - value for metric, value in before.items()}
        differences.append({"from": low, "to": high, "axis": "unrelated" if low[0] == high[0] else "callers",
                            "delta_of_medians": per_arm})
    return {"config": environment, "cells": [cells[s] for s in SCALES if s in cells],
            "missing": [s for s in SCALES if s not in cells], "differences": differences}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    parser.add_argument("--binary", type=Path, required=True, help="frozen binary used by all reports")
    args = parser.parse_args()
    print(json.dumps(summarize_scales(args.reports, args.binary.resolve()), indent=2))


if __name__ == "__main__":
    main()
