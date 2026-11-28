"""Compare one fmt release selection with matching prepared Rust and C++ CI."""

from argparse import ArgumentParser
import json
from pathlib import Path
import platform
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.compatibility.fmt import fmt_release_cost as ci
from benchmarks.compatibility.fmt import fmt_selection_reuse as selection
from benchmarks.compatibility.fmt import fmt_state_revisions as fmt
from benchmarks.compatibility.fmt import fmt_wide_generated as wide
from benchmarks.compatibility.fmt import format_revision_rules as rules
from benchmarks.support import ROOT


class Refused(ValueError):
    pass


def source_trial(root, label, archives, approvals, scope, programs, probe, log, fault_case, *, failure=None):
    root.mkdir()
    arm, _, observer = label.partition("_")
    suffix = "cpp" if arm == "cpp" else "rs"
    source = root / f"adapter.{suffix}"
    source.write_text(fmt.control_source(arm))
    published = root / "selected"
    log.write_text("")
    started = perf_counter()

    old_sha = json.loads(approvals.read_bytes())["events"]["generated_cases_sha256"]
    cases, expected_bytes, expected_sha = ci.prepare_expectations(old_sha, scope, revise=True)
    inputs = ci.approved_inputs(cases)
    prepared = perf_counter()
    checked = 0
    try:
        with TemporaryDirectory(prefix="candidates-", dir=root) as temporary:
            staging = Path(temporary)
            passing = []
            for name, version in (("fault", fmt.FAULT), ("fixed", fmt.ALTERNATE)):
                for program in programs.values():
                    if fmt.digest(Path(program["executable"])) != program["sha256"]:
                        raise Refused("generator_sha256")
                build = staging / name
                build.mkdir()
                candidate = build / "adapter"
                if name == "fixed" and failure == "missing_export":
                    truncated = root / f"reduced.{suffix}"
                    truncated.write_text(fmt.control_source(arm, fmt.ROOT_VIEWS))
                    try:
                        fmt.link_control(arm, truncated, archives[version], candidate)
                    except AssertionError as error:
                        if error.args != ((arm, candidate),):
                            raise
                        raise Refused("missing_export") from error
                    raise AssertionError("the missing public alias was accepted")
                fmt.link_control(arm, source, archives[version], candidate)
                digest = fmt.digest(candidate)
                mismatches = ci.check_observations(
                    build, candidate, inputs, cases, probe if observer == "external" else None,
                )
                checked += 1
                if fmt.digest(candidate) != digest:
                    raise Refused("artifact_sha256")
                if name == "fault":
                    assert mismatches == {"report_number": [fault_case], "report_number_compat": [fault_case]}, mismatches
                elif not mismatches:
                    passing.append((candidate, digest))
            assert len(passing) == 1
            candidate, digest = passing[0]
            assert fmt.digest(candidate) == digest
            ci.publish_bundle(staging, candidate, digest, expected_bytes, expected_sha, published)
        assert failure is None
    except Refused as error:
        assert failure == str(error) and not published.exists() and checked == 1, error
        return dict(code=str(error), observed_candidates=checked)

    elapsed = perf_counter() - started
    assert checked == 2 and published.is_dir()
    if observer == "external":
        probe_records = [line.split()[0] for line in log.read_text().splitlines()]
        assert probe_records == ["native_probe", "native_probe"], probe_records
    return dict(seconds=round(elapsed, 3), approval_seconds=round(prepared - started, 3),
                observed_candidates=checked)


def run(root, binary, archives, repetitions):
    releases = fmt.prepare(root, archives)
    inputs = rules.fmt_samples()
    _, changes, scope = wide.fixture(root, releases, inputs)
    assert len(changes) == 16_501
    log = root / "executions.log"
    programs, observer, probe = selection.configuration(root, scope, log)
    template = root / "baseline"
    seed = selection.seed(template, binary, releases, probe, programs["prior_program"], scope["prior_sha"])
    approval = template / "events.json"
    fault_bits, = rules.input_bits((1e23,))
    fault_case = f"bits_{fault_bits:016x}"
    rows = []
    for index in range(repetitions):
        order = ci.ARMS[index % len(ci.ARMS):] + ci.ARMS[:index % len(ci.ARMS)]
        runs = {}
        for arm in order:
            directory = root / f"{index}-{arm}"
            if arm == "mizume":
                runs[arm] = selection.trial(directory, template, binary, releases, scope, seed,
                                            programs, probe, log, retain_winner=True)
                assert runs[arm]["calls"] == dict(old_cases=1, revision=1, new_cases=1, native_probe=2)
            else:
                runs[arm] = source_trial(directory, arm, releases, approval, scope, programs, probe, log, fault_case)
        rows.append(dict(order=order, runs=runs))
    medians = {arm: round(median(row["runs"][arm]["seconds"] for row in rows), 3) for arm in ci.ARMS}

    coverage = source_trial(root / "coverage", "cpp_external", releases, approval, scope, programs, probe,
                            log, fault_case, failure="missing_export")
    changed = Path(programs["current_program"]["executable"])
    before = changed.read_bytes()
    mutate = f"with Path({str(changed)!r}).open('a') as _program:\n    _program.write('\\n# changed after probing\\n')\n"
    mutation = selection.instrument(root / "changed-probe", "native_probe", observer, log, after=mutate)
    try:
        generator = source_trial(root / "generator", "cpp_external", releases, approval, scope, programs, mutation,
                                 log, fault_case, failure="generator_sha256")
    finally:
        changed.write_bytes(before)
    return dict(machine=platform.machine(), system=platform.system(), repetitions=repetitions,
                binary_sha256=fmt.digest(binary), observations_per_candidate=len(inputs) * len(fmt.ALL_VIEWS),
                inputs=rules.sample_receipt(inputs), median_seconds=medians, runs=rows,
                ci_guards=dict(export_removed=coverage, generator_changed=generator))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=len(ci.ARMS))
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fmt-selection-cost-") as directory:
        result = run(Path(directory).resolve(), args.binary.resolve(), args.archives.resolve(), args.repetitions)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
