"""Replay neighboring inputs derived from the initial authors' own integration checks."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from bat_paging import KEYS, build
from bat_paging_history import ANCESTOR
from bat_paging_integration import git, preparations, write_sources
from bat_paging_saved_checks import observations, saved_checks
from native_source import extract, patch


def neighboring(suites):
    result = {}
    for name, suite in suites.items():
        added = []
        for settings, args, mode, _ in suite:
            for i, arg in enumerate(args):
                if re.fullmatch(r"-([A-Za-z])\1+", arg):
                    added.append((settings, [*args[:i], arg[:-1], *args[i+1:]], mode, None))
        result[name] = added
    return result


def run(root, repo, fetch):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    first, follow = (tasks[key] for key in KEYS)
    suites, _ = saved_checks(root)
    neighbors = neighboring(suites)
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp).resolve()
        files, initial = preparations(root, work, first)
        old = work / "old"
        recorded = {}
        for name in suites:
            write_sources(old, files, initial[name])
            recorded[name] = observations(build(old), old, work, {name: neighbors[name]})[name]
            if any(code for code, _ in recorded[name]):
                raise ValueError("earlier check did not execute")
        def measure(project):
            binary = build(project)
            original = observations(binary, project, work, suites)
            new = observations(binary, project, work, neighbors)
            return {name: dict(original=[v == (0, case[3]) for v, case in zip(original[name], suite, strict=True)],
                               changed=[i for i, v in enumerate(new[name]) if v != recorded[name][i]],
                               responses=new[name]) for name, suite in suites.items()}
        # These revisions are evaluation checkpoints; they do not select or label inputs.
        mid = work / "intermediate"
        extract(root, ANCESTOR, mid, "bat")
        delta = git(repo, "diff", ANCESTOR + "^", ANCESTOR).decode()
        patch(mid, delta, reverse=True)
        paths = git(repo, "diff", "--name-only", ANCESTOR + "^", ANCESTOR).decode().splitlines()
        if any((mid / p).read_bytes() != git(repo, "show", ANCESTOR + "^:" + p) for p in paths):
            raise ValueError("reconstructed parent differs from Git")
        if fetch:
            subprocess.run(["cargo", "fetch", "--locked"], cwd=mid, check=True)
        results = {"parent": measure(mid)}
        patch(mid, delta)
        results["intermediate"] = measure(mid)
        later = work / "later"
        extract(root, follow["base_commit"], later, "bat")
        results["later"] = measure(later)
        patch(later, follow["patch"])
        results["later_fixed"] = measure(later)
    return dict(initial_observations=recorded, neighbors=neighbors, intermediate=ANCESTOR, results=results)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("history", type=Path)
    cli.add_argument("--fetch", action="store_true")
    args = cli.parse_args()
    print(json.dumps(run(args.root, args.history, args.fetch), indent=2, sort_keys=True))
