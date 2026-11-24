"""Check later upstream initialization calls in paging repairs that passed the public inputs."""
import argparse
import json
import plistlib
import subprocess
from pathlib import Path
import re
import tempfile

from bat_observer_source import argument_ids, relations
from bat_paging import KEYS, official_tests, probe_environment, scenarios, build
from bat_paging_api_edits import diagnostics, historical_substitutions, repair
from bat_paging_history import additional_cases, output_record
from bat_paging_integration import (fingerprint, git, lineage, preparations,
                                    read_sources, remove_relations, write_sources)
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch

INITIALIZER = re.compile(rb"(?m)^(?P<decl>(?P<pad> *)let (?:mut )?(?P<var>\w+) = [^\n;]+;\n)"
                         rb"(?P<body>(?:(?P=pad)//[^\n]*\n)*(?P=pad)(?P<call>(?P=var)\.\w+\(\);)\n)")


def full_integration_suite(project, light_preferences=True):
    # Run Cargo itself with its normal toolchain. Only the test executable
    # and the bat processes it starts see the isolated macOS preferences.
    with tempfile.TemporaryDirectory() as home_dir:
        if light_preferences:
            prefs = Path(home_dir) / "Library/Preferences/.GlobalPreferences.plist"
            prefs.parent.mkdir(parents=True)
            prefs.write_bytes(plistlib.dumps({}))
        runner = json.dumps(["env", "HOME=" + home_dir])
        cmd = ["cargo", "--config", "target.aarch64-apple-darwin.runner=" + runner,
               "test", "--offline", "--locked", "--target-dir", project / "target", "-j3",
               "--test", "integration_tests", "--", "--test-threads=1"]
        test = subprocess.run(cmd, cwd=project, capture_output=True, text=True, timeout=240)
    count, = re.findall(r"^running (\d+) tests$", test.stdout, re.M)
    verdicts = dict(re.findall(r"^test ([\w:]+) \.\.\. (ok|FAILED|ignored)\b", test.stdout, re.M))
    failed = sorted(name for name, verdict in verdicts.items() if verdict == "FAILED")
    if len(verdicts) != int(count) or bool(failed) != bool(test.returncode):
        raise ValueError("could not account for every integration test")
    return dict(total=len(verdicts), failed=failed,
                ignored=sorted(name for name, verdict in verdicts.items() if verdict == "ignored"))


def restore_calls(early, upstream, current):
    """Only use a surviving, unique declaration and its new same-local call."""
    restored = []
    for match in INITIALIZER.finditer(upstream):
        decl, call, block = match["decl"], match["call"], match["body"]
        if call in early or call in current or current.count(decl) != 1 or upstream.count(decl) != 1:
            continue
        current = current.replace(decl, decl + block, 1)
        restored.append(call.decode())
    return current, restored


def run(root, repo):
    report = json.loads((MEASUREMENTS / "bat-paging-integration.json").read_text())
    # Select solely on the reported issue and pre-existing tests.
    eligible = {k for k, row in report["compiled"].items() if all(row["requirements"].values())}
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "bat-tasks.json").read_text())["rows"]}
    first, follow = (tasks[k] for k in KEYS)
    stages = [task["base_commit"] for task in (first, follow)]
    if stages != report["revisions"]:
        raise ValueError("replay uses different base revisions")
    reference = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][KEYS[1]]["states"]["upstream"]["observations"]
    extra = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())["additional_observations"]["graded"]
    cases = scenarios() + additional_cases()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        files, initial = preparations(root, work, first)
        groups, *_ = lineage(repo, work, stages, files, initial)
        before = tuple(git(repo, "show", stages[0] + ":" + p) for p in files)
        upstream = tuple(git(repo, "show", stages[1] + ":" + p) for p in files)
        rules = historical_substitutions(repo, *stages, files)
        project = work / "later"
        extract(root, stages[1], project, "bat")
        patch(project, follow["test_patch"])
        env = probe_environment(work)
        results = {}
        for source in sorted(set.union(*groups.values())):
            prior = report["scores"][fingerprint(source)]
            key = prior.get("without_new_relations")
            if key not in eligible or key in results:
                continue
            write_sources(project, files, source)
            errors, _ = repair(project, rules, diagnostics(project), files)
            if errors:
                raise ValueError("cannot reconstruct selected source")
            edges = relations(project, argument_ids(project, ["--paging=never", "--plain"]))
            removals = [edges[tuple(e)] for e in prior["removed_in_comparison"]]
            remove_relations(removals)
            carried = read_sources(project, files)
            if fingerprint(carried) != key:
                raise ValueError("reconstructed source differs from graded native build")
            initial_suite = full_integration_suite(project)
            changes = {}
            for path, old, new, current in zip(files, before, upstream, carried, strict=True):
                changed, calls = restore_calls(old, new, current)
                if calls:
                    changes[path] = calls
                    (project / path).write_bytes(changed)
            observed = output_record(build(project), env, work, cases)
            results[key] = dict(before_integration=initial_suite, restored=changes, source=fingerprint(read_sources(project, files)),
                                correct=sum(a == b for a,b in zip(observed, reference + extra, strict=True)),
                                official=official_tests(project, follow), integration=full_integration_suite(project))
        if set(results) != eligible:
            raise ValueError("incomplete audit of selected sources")
        write_sources(project, files, upstream)
        patch(project, follow["patch"])
        return dict(revisions=stages, cases=len(cases), results=results,
                    upstream_fix=full_integration_suite(project),
                    upstream_fix_without_preferences=full_integration_suite(project, light_preferences=False))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("history", type=Path)
    args = cli.parse_args()
    print(json.dumps(run(args.root, args.history), indent=2, sort_keys=True))
