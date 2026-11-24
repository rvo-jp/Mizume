"""Regrade recorded API migration submissions, using the current independent native checker."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tempfile
import zipfile

from api_migration import ROOT, grade
from compare import version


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
        results = {}
        for line in source:
            row = json.loads(line)
            arm, phase = row["arm"], row["phase"]
            key = row.get("output_sha256")
            evidence = {"arm": arm, "phase": phase, "repetition": row["repetition"], "output_sha256": key}
            if key is None:
                evidence["status"] = "no_recorded_submission"
            else:
                cache_key = (arm, phase, key)
                if cache_key not in results:
                    with tempfile.TemporaryDirectory(prefix="migration-replay-") as temp:
                        workspace = Path(temp)
                        restore(directory, key, workspace)
                        try:
                            checks = grade(arm, workspace, binary, config["callers"], config["unrelated"], phase)
                            results[cache_key] = {"status": "passed" if all(all(v) for v in checks.values())
                                                  else "failed", "checks": checks}
                        except ValueError as error:
                            results[cache_key] = {"status": "grading_failure", "reason": type(error).__name__}
                evidence.update(results[cache_key])
            print(json.dumps(evidence), flush=True)


if __name__ == "__main__":
    main()
