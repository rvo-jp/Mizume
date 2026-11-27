"""Measure reuse of one generated approval across native release candidates."""

from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from statistics import median
from sys import executable
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from benchmarks.compatibility import fmt_state_revisions as fmt
from benchmarks.compatibility import fmt_wide_generated as wide
from benchmarks.compatibility import format_revision_rules as rules
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call


COUNT = 185_133
NAMES = {"prior_program": "old_cases", "revision_program": "revision", "current_program": "new_cases"}


def instrument(path, name, body, log, *, after=""):
    path.write_text(f"#!{executable}\nfrom pathlib import Path\nimport sys\n"
                    f"from time import perf_counter\n_started = perf_counter()\n{body}\n"
                    f"with Path({str(log)!r}).open('a') as _log:\n"
                    f"    _log.write(f'{name} {{perf_counter() - _started}}\\n')\n{after}")
    path.chmod(0o755)
    return dict(executable=str(path), sha256=fmt.digest(path))


def configuration(root, scope, log):
    programs = {}
    for key, name in NAMES.items():
        original = Path(scope[key]["executable"]).read_text().split("\n", 1)[1]
        programs[key] = instrument(root / name, name, original, log)
    observer = (fmt.HERE / "fmt_state_probe.py").read_text()
    probe = instrument(root / "observe", "native_probe", observer, log)
    return programs, observer, probe


def request(binary, graph, policy, archives, arguments):
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives[fmt.INTERMEDIATE].parent),
                                 "MIZUME_RELEASE_POLICY": str(policy)}):
        return call(binary, graph, "deliver", arguments)


def seed(root, binary, archives, probe, old_program, prior_sha):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("fmt.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    dependency, coverage = fmt.seed(binary, graph, archives[fmt.INTERMEDIATE])
    anchor = checkpoint(graph, "Pin the prior fmt archive")
    snapshot = json.loads(graph.read_bytes())
    alias, = [int(id_) for id_, node in snapshot["nodes"].items()
              if node.get("kind") == "c_export" and node.get("symbol") == "report_number_compat"]
    events = dict(generated_cases_sha256=prior_sha, follow_exports=True,
                  views={name: dict(mode="stream", state=group) for name, group in fmt.ROOT_VIEWS.items()})
    policy.write_bytes(wide.encoded(dict(format=1, artifact="dylib", preserve_from=anchor,
                                    native_probe=dict(probe, events=events, c_exports_using=coverage,
                                                      case_generator=old_program, export_event_contract=True))))
    reply, result = request(binary, graph, policy, archives, dict(
        revision=snapshot["revision"], edits=[], output="baseline.dylib", receipt="summary",
    ))
    assert not reply["isError"] and result["native_probe"]["checked_event_cases"] == COUNT, result
    approval.write_bytes(wide.encoded(result["native_probe"]["event_contract"]))
    git(root, "add", "--", approval.name)
    anchor = checkpoint(graph, "Approve the full prior corpus")
    return dependency, alias, coverage, anchor


def trial(root, template, binary, archives, scope, seed_ids, programs, probe, log, *, drop_alias=False, failure=None, retain_winner=False):
    shutil.copytree(template, root)
    dependency, alias, coverage, anchor = seed_ids
    graph, policy = (root / name for name in ("fmt.spg.json", "policy.json"))
    events = dict(baseline=dict(file="events.json", generated_revision_sha256=scope["revision_sha"]),
                  replace_generated_cases_sha256=scope["current_sha"])
    policy.write_bytes(wide.encoded(dict(format=1, artifact="dylib", preserve_from=anchor,
        native_probe=dict(probe, c_exports_using=coverage, events=events, export_event_contract=True,
                          case_generator=programs["current_program"], previous_case_generator=programs["prior_program"],
                          revision_generator=programs["revision_program"]))))
    before = graph.read_bytes()
    candidates = [
        dict(name=label, edits=[dict(op="replace", id=dependency, node=dict(
            kind="native_archive", name="fmt", sha256=archives[version].stem,
        ))])
        for label, version in (("fault", fmt.FAULT), ("fixed", fmt.ALTERNATE))
    ]
    if drop_alias:
        candidates[-1]["edits"].append(dict(op="remove", id=alias))
    log.write_text("")
    started = perf_counter()
    reply, result = request(binary, graph, policy, archives, dict(
        revision=json.loads(before)["revision"], edits=[], output="selected.dylib", receipt="summary",
        selection=dict(candidates=candidates),
    ))
    seconds = perf_counter() - started
    elapsed = [line.split() for line in log.read_text().splitlines()]
    counts = dict(Counter(name for name, _ in elapsed))
    selected = root / "selected.dylib"
    if failure:
        assert reply["isError"] and graph.read_bytes() == before and not selected.exists(), result
        assert result["diagnostics"][0]["code"] == failure, result
        assert counts == {"old_cases": 1, "revision": 1, "new_cases": 1, "native_probe": 1}, counts
        return dict(code=failure, calls=counts)
    assert not reply["isError"] and result["artifact"]["status"] == "published", result
    selection = result["release_selection"]
    assert selection["selected"] == "fixed", selection
    fault, fixed = selection["candidates"]
    assert fault["status"] == "rejected" and fixed["status"] == "passed", selection
    diagnostic, = fault["diagnostics"]
    assert diagnostic["code"] == "release_probe_event_mismatch", diagnostic
    assert diagnostic["release_probe_events"]["case"] == "bits_44b52d02c7e14af6", diagnostic
    receipt = result["native_probe"]
    assert receipt["checked_event_cases"] == COUNT and receipt["generated_revised_states_count"] == 16_501, receipt
    assert receipt["artifact_sha256"] == fmt.digest(selected)
    assert receipt["inherited_event_views"] == {"report_number_compat": "report_number"}
    if retain_winner:
        started = perf_counter()
        approval = root / "events.json"
        approval.write_bytes(wide.encoded(receipt["event_contract"]))
        git(root, "add", "--", approval.name)
        anchor = checkpoint(graph, "Approve the verified successor corpus")
        retained = git(root, "show", f"{anchor}:{approval.name}").stdout
        assert json.loads(retained) == receipt["event_contract"]
        seconds += perf_counter() - started
    return dict(seconds=round(seconds, 3), calls=counts,
                generator_seconds=round(sum(float(value) for name, value in elapsed if name != "native_probe"), 3),
                probe_seconds=round(sum(float(value) for name, value in elapsed if name == "native_probe"), 3))


def run(root, binary, baseline_binary, archive_dir, repetitions):
    archives = fmt.prepare(root, archive_dir)
    _, changes, scope = wide.fixture(root, archives, rules.fmt_samples())
    assert len(changes) == 16_501
    log = root / "executions.log"
    programs, observer, probe = configuration(root, scope, log)
    template = root / "baseline"
    seed_ids = seed(template, baseline_binary, archives, probe, programs["prior_program"], scope["prior_sha"])
    assert log.exists()
    trials = []
    for index in range(repetitions):
        arms = [("before", baseline_binary, 2), ("shared", binary, 1)]
        if index % 2:
            arms.reverse()
        rows = {}
        for label, program, executions in arms:
            rows[label] = trial(root / f"{index}-{label}", template, program, archives, scope, seed_ids,
                                programs, probe, log)
            expected = dict(old_cases=executions, revision=executions, new_cases=executions, native_probe=2)
            assert rows[label]["calls"] == expected, rows[label]
        trials.append(rows)
    coverage = trial(root / "coverage", template, binary, archives, scope, seed_ids, programs, probe, log,
                     drop_alias=True, failure="invalid_release_probe_coverage")
    changed = Path(programs["current_program"]["executable"])
    before = changed.read_bytes()
    mutate = f"with Path({str(changed)!r}).open('a') as _program:\n    _program.write('\\n# changed after probing\\n')\n"
    mutation = instrument(root / "changed-observer", "native_probe", observer, log, after=mutate)
    try:
        changed_program = trial(root / "changed", template, binary, archives, scope, seed_ids, programs, mutation, log,
                                failure="invalid_release_probe_case_generator")
    finally:
        changed.write_bytes(before)
    medians = {label: {key: round(median(row[label][key] for row in trials), 3)
                       for key in ("seconds", "generator_seconds", "probe_seconds")}
               for label in ("before", "shared")}
    return dict(samples=COUNT, binaries_sha256=dict(before=fmt.digest(baseline_binary), shared=fmt.digest(binary)),
                medians=medians, trials=trials, coverage_change=coverage, generator_change=changed_program)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--baseline-binary", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fmt-selection-") as directory:
        result = run(Path(directory).resolve(), args.binary.resolve(), args.baseline_binary.resolve(),
                     args.archives.resolve(), args.repetitions)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
