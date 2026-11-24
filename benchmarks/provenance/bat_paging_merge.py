"""Apply successful first-release patches to the later release with ordinary Git and Cargo."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from bat_paging import KEYS, build, official_tests, probe, probe_environment, scenarios
from bat_paging_controls import HASHES
from bat_paging_history import additional_cases, output_record
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch


def controls(root):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    first, follow = (tasks[k] for k in KEYS)
    patches = {"first_upstream": first["patch"]}
    for run, (digest, _) in HASHES.items():
        raw = (root / f"{run}-{KEYS[0]}.traj.json").read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("unrecognized first-release artifact")
        patches[run] = json.loads(raw)["info"]["submission"]
    extended = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())["additional_observations"]["graded"]
    reference = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][KEYS[1]]["states"]["upstream"]["observations"]
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        old, later = work / "old", work / "later"
        extract(root, first["base_commit"], old, "bat")
        extract(root, follow["base_commit"], later, "bat")
        env = probe_environment(work)
        patch(later, follow["test_patch"])
        for name, delta in patches.items():
            paths = re.findall(r"^\+\+\+ b/(src/\S+\.rs)$", delta, re.M)
            if not paths:
                raise ValueError("no Rust implementation")
            before = {p: (old / p).read_bytes() for p in paths}
            apply = subprocess.run(["git", "apply", "--check", "--include=src/*", "-"], input=delta,
                                   cwd=later, capture_output=True, text=True)
            patch(old, delta)
            direct = output_record(build(old), env, work, additional_cases())
            conflicts, merged = {}, {}
            for p in paths:
                base = work / "ancestor.rs"
                base.write_bytes(before[p])
                run = subprocess.run(["git", "merge-file", "-p", later / p, base, old / p], capture_output=True)
                if run.returncode < 0 or run.returncode > 127 or run.stderr:
                    raise ValueError(("merge-file failed", p, run.stderr))
                if run.returncode:
                    conflicts[p] = run.returncode
                else:
                    merged[p] = run.stdout
            patch(old, delta, reverse=True)
            stats = dict(exact_apply=apply.returncode == 0, conflicted_hunks=conflicts,
                         direct_additional_matches=sum(x == y for x, y in zip(direct, extended, strict=True)))
            if not conflicts:
                originals = {p: (later / p).read_bytes() for p in paths}
                for p, text in merged.items():
                    (later / p).write_bytes(text)
                try:
                    binary = build(later)
                except RuntimeError as error:
                    stats["build_error"] = str(error).splitlines()[0]
                else:
                    all_outputs = probe(binary, env, work, scenarios())["observations"]
                    new_outputs = output_record(binary, env, work, additional_cases())
                    stats["native"] = dict(official=official_tests(later, follow),
                                           standard_matches=sum(x == y for x, y in zip(all_outputs, reference, strict=True)),
                                           additional_matches=sum(x == y for x, y in zip(new_outputs, extended, strict=True)))
                for p, text in originals.items():
                    (later / p).write_bytes(text)
            result[name] = stats
    return result


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    print(json.dumps(controls(cli.parse_args().root), indent=2, sort_keys=True))
