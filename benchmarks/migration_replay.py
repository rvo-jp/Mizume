"""Regrade recorded API migration submissions, using the current independent native checker."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile

from api_migration import ROOT, grade
from compare import ARTIFACTS, version
from public_migration import grade_public, inject_in_copy, verify_fault


def sources(root, arm):
    if arm == "coctra":
        paths = [root / ARTIFACTS[arm]]
    else:
        paths = [p for p in root.rglob("*") if p.is_file()
                 and not {"target", ".git", ".cache"}.intersection(p.relative_to(root).parts)
                 and (p.suffix in {".rs", ".cpp", ".hpp", ".h", ".cc", ".cxx"}
                      or p.name in {"Cargo.toml", "Cargo.lock"} or p.relative_to(root).as_posix() == "tests/check_dependencies.py")]
    if any(path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) for path in paths):
        raise ValueError("benchmark sources must be regular files inside the trial workspace")
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(paths)}


def digest(files):
    h = hashlib.sha256()
    for name, data in sorted(files.items()):
        for part in (name.encode(), data):
            h.update(len(part).to_bytes(8, "big"))
            h.update(part)
    return h.hexdigest()


def source_directory(report):
    return report.with_name(report.name + ".sources")


def archive(directory, files):
    key = digest(files)
    path = directory / (key + ".zip")
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as temp:
            staged = Path(temp.name)
        try:
            with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as output:
                for name, data in sorted(files.items()):
                    output.writestr(name, data)
            os.replace(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    return key


def restore(directory, key, workspace):
    if not isinstance(key, str) or len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("invalid source digest")
    files = {}
    with zipfile.ZipFile(directory / (key + ".zip")) as saved:
        for item in saved.infolist():
            name = item.filename
            path = PurePosixPath(name)
            if (not path.parts or path.is_absolute() or ".." in path.parts or "\\" in name
                    or path.as_posix() != name or name in files):
                raise ValueError("invalid archived source path")
            files[name] = saved.read(item)
    if digest(files) != key:
        raise ValueError("archived source disagrees with the recorded digest")
    for name, data in files.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def check_receipts(trace, base, submitted):
    """Corroborate receipt fields only when their exact revision was archived."""
    observations = []
    for step in trace:
        if "verified_migration" not in step:
            continue
        receipt = step["verified_migration"]
        keys = ("base_revision", "legacy", "variant", "checked_base_nodes", "migrated_calls", "preserved_calls")
        if (any(type(receipt.get(key)) is not int or receipt[key] < 0 for key in keys)
                or step.get("committed_revision") != receipt["base_revision"] + 1
                or not base["revision"] <= receipt["base_revision"] < submitted["revision"]
                or receipt["legacy"] == receipt["variant"]):
            raise ValueError("invalid public migration receipt")
        base_matches = base["revision"] == receipt["base_revision"]
        final_matches = submitted["revision"] == step["committed_revision"]
        legacy, variant = receipt["legacy"], receipt["variant"]
        retained = receipt.get("retained_requirement")
        if "retained_requirement" in receipt and (type(retained) is not int or retained < 1):
            raise ValueError("invalid retained requirement ID")
        if base_matches:
            old = base["nodes"]
            if retained is not None and str(retained) in old:
                raise ValueError("retained migration requirement already present in base")
            calls = {key for key, node in old.items() if node["kind"] == "call" and node["function"] == legacy}
            if (old.get(str(legacy), {}).get("kind") != "function" or str(variant) in old
                    or receipt["checked_base_nodes"] != len(old)
                    or len(calls) != receipt["migrated_calls"] + receipt["preserved_calls"]):
                raise ValueError("migration receipt differs from the archived base")
        if final_matches:
            nodes = submitted["nodes"]
            wrapper = nodes.get(str(legacy), {})
            delegate = nodes.get(str(wrapper.get("result")), {})
            if (wrapper.get("kind") != "function" or nodes.get(str(variant), {}).get("kind") != "function"
                    or delegate.get("kind") != "call" or delegate["function"] != variant):
                raise ValueError("receipt delegation differs from the submitted revision")
            if retained is not None:
                condition = nodes.get(str(retained), {})
                spec = condition.get("delegation", {})
                args = delegate.get("args", [])
                constant = nodes.get(str(args[-1]), {}) if args else {}
                value = spec.get("default")
                if (condition.get("kind") != "requirement" or condition.get("retained") is not True
                        or condition.get("targets") != [legacy] or spec.get("function") != variant
                        or type(value) not in (int, bool) or type(constant.get("value")) is not type(value)
                        or constant["value"] != value or constant.get("kind") != ("bool" if type(value) is bool else "i32")):
                    raise ValueError("retained forwarding contract differs from the submitted revision")
            if base_matches:
                observed = [nodes.get(key, {}) for key in calls]
                moved = sum(n.get("kind") == "call" and n.get("function") == variant for n in observed)
                kept = sum(n.get("kind") == "call" and n.get("function") == legacy for n in observed)
                if (moved, kept) != (receipt["migrated_calls"], receipt["preserved_calls"]):
                    raise ValueError("receipt site counts differ from archived revisions")
        observations.append({"receipt": receipt, "base_snapshot_matched": base_matches,
                             "committed_snapshot_matched": final_matches,
                             "original_call_counts_checked": base_matches and final_matches})
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    args = parser.parse_args()
    binary = args.binary.resolve()
    directory = args.sources or source_directory(args.report)
    with args.report.open() as source:
        config = json.loads(next(source))["config"]
        print(json.dumps({"grader_commit": version(["git", "rev-parse", "HEAD"]),
                          "binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest()}))
        scenario = config.get("scenario", "internal")
        if scenario not in ("public", "internal"):
            raise ValueError("unknown migration scenario")
        grader = grade_public if scenario == "public" else grade
        results = {}
        for line in source:
            row = json.loads(line)
            arm, phase = row["arm"], row["phase"]
            key = row.get("output_sha256")
            evidence = {"arm": arm, "phase": phase, "repetition": row["repetition"], "output_sha256": key}
            if scenario == "public" and phase == "recovery" and row.get("fault_checks") is not None:
                with tempfile.TemporaryDirectory(prefix="public-fault-replay-") as temp:
                    workspace = Path(temp)
                    accepted = workspace / "accepted"
                    accepted.mkdir()
                    restore(directory, row["handoff_sha256"], accepted)
                    inject_in_copy(arm, accepted, binary)
                    if digest(sources(accepted, arm)) != row["input_sha256"]:
                        raise ValueError("faulty source differs from the specified mutation of the accepted project")
                    faulty = workspace / "faulty"
                    faulty.mkdir()
                    restore(directory, row["input_sha256"], faulty)
                    fault = verify_fault(arm, faulty, binary, config["callers"], config["unrelated"])
                    if row["fault_checks"] != fault:
                        raise ValueError("replayed fault disagrees with the original observations")
                    evidence["fault_checks"] = fault
            trace = row.get("coctra_trace", [])
            if (scenario == "public" and arm == "coctra" and phase == "migration" and row.get("passed")
                    and any("verified_migration" in step for step in trace)):
                with tempfile.TemporaryDirectory(prefix="migration-receipts-") as temp:
                    graphs = []
                    for label, sha in (("base", row["input_sha256"]), ("submitted", key)):
                        workspace = Path(temp) / label
                        restore(directory, sha, workspace)
                        graphs.append(json.loads((workspace / ARTIFACTS[arm]).read_bytes()))
                    evidence["migration_receipts"] = check_receipts(trace, *graphs)
            if key is None:
                evidence["status"] = "no_recorded_submission"
            else:
                cache_key = (arm, phase, key)
                if cache_key not in results:
                    with tempfile.TemporaryDirectory(prefix="migration-replay-") as temp:
                        workspace = Path(temp)
                        restore(directory, key, workspace)
                        try:
                            checks = grader(arm, workspace, binary, config["callers"], config["unrelated"], phase)
                            results[cache_key] = {"status": "passed" if all(all(v) for v in checks.values())
                                                  else "failed", "checks": checks}
                        except ValueError as error:
                            results[cache_key] = {"status": "grading_failure", "reason": type(error).__name__}
                evidence.update(results[cache_key])
            print(json.dumps(evidence), flush=True)


if __name__ == "__main__":
    main()
