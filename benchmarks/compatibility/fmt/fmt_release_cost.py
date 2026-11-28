"""Measure prepared fmt release workflows with the same approved rule and corpus."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.compatibility.fmt import fmt_state_revisions as fmt
from benchmarks.compatibility.fmt import fmt_wide_generated as wide
from benchmarks.compatibility.fmt import format_revision_rules as rules
from benchmarks.compatibility.fmt.fmt_state_probe import observe
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.support import ROOT


ARMS = ("mizume", "cpp", "rust_external", "cpp_external", "rust")
STAGES = ("original", "fault", "accepted")


def digest_bytes(value):
    return sha256(value).hexdigest()


def run_external_probe(staging, candidate, inputs, probe):
    program = staging / "approved-probe"
    shutil.copy2(probe["executable"], program)
    if fmt.digest(program) != probe["sha256"]:
        raise ValueError("the staged probe differs from its approved SHA-256")
    manifest, cases, output = (staging / name for name in ("exports.txt", "inputs.json", "events.json"))
    manifest.write_text("\n".join(sorted(fmt.ALL_VIEWS)) + "\n")
    approved_inputs = wide.encoded(inputs)
    cases.write_bytes(approved_inputs)
    command([program, candidate, manifest, output, cases], staging)
    if cases.read_bytes() != approved_inputs:
        raise ValueError("the approved probe inputs changed during verification")
    return json.loads(output.read_bytes())


def prepare_expectations(approved_sha, scope, *, revise):
    bytes_before = scope["prior_payload"].read_bytes()
    if digest_bytes(bytes_before) != approved_sha:
        raise ValueError("the old corpus differs from its accepted SHA-256")
    old = json.loads(bytes_before)
    expected_sha256 = approved_sha
    if revise:
        revisions = wide.revision_values(old)
        if digest_bytes(wide.encoded(revisions)) != scope["revision_sha"]:
            raise ValueError("derived states differ from their accepted SHA-256")
        for name, groups in revisions.items():
            old[name]["state"].update(groups)
        expected_sha256 = scope["current_sha"]
    expected_bytes = wide.encoded(old)
    if digest_bytes(expected_bytes) != expected_sha256:
        raise ValueError("the derived corpus differs from the intended approved SHA-256")
    return old, expected_bytes, expected_sha256


def approved_inputs(cases):
    return {name: case["input"] for name, case in cases.items()}


def check_observations(staging, candidate, inputs, old, probe):
    observed = (run_external_probe(staging, candidate, inputs, probe) if probe is not None
                else observe(candidate, fmt.ALL_VIEWS, inputs))
    if observed.keys() != fmt.ALL_VIEWS.keys():
        raise ValueError("the probe missed approved public entries")
    mismatches = {}
    for symbol, group in fmt.ALL_VIEWS.items():
        if observed[symbol].keys() != old.keys():
            raise ValueError("the probe missed approved cases")
        bad = [
            name for name, result in observed[symbol].items()
            if result["trace"] != old[name]["trace"] or result["state"] != old[name]["state"][group]
        ]
        if bad:
            mismatches[symbol] = bad
    return mismatches


def publish_bundle(staging, candidate, original_sha, expected_bytes, expected_sha256, published):
    # Publish the checked archive and its successor approval together.
    bundle = staging / "release"
    bundle.mkdir()
    os.link(candidate, bundle / "adapter")
    (bundle / "cases.json").write_bytes(expected_bytes)
    (bundle / "approval.json").write_bytes(wide.encoded(dict(
        artifact_sha256=original_sha, cases_sha256=expected_sha256,
    )))
    bundle.rename(published)
    assert fmt.digest(published / "adapter") == original_sha
    assert fmt.digest(published / "cases.json") == expected_sha256


def source_release(root, label, archives, scope, fault_case, probe):
    arm, _, observer = label.partition("_")
    root.mkdir()
    source = root / ("adapter.cpp" if arm == "cpp" else "adapter.rs")
    source.write_text(fmt.control_source(arm))
    approval = root / "approval.json"
    approval.write_bytes(wide.encoded(dict(cases_sha256=scope["prior_sha"])))
    timings = {}

    for stage, version in zip(STAGES, (fmt.INTERMEDIATE, fmt.FAULT, fmt.ALTERNATE), strict=True):
        started = perf_counter()
        approved = json.loads(approval.read_bytes())
        old, expected_bytes, expected_sha256 = prepare_expectations(
            approved["cases_sha256"], scope, revise=stage != "original",
        )
        inputs = approved_inputs(old)
        prepared = perf_counter()

        with TemporaryDirectory(prefix=f"{stage}-", dir=root) as temporary:
            staging = Path(temporary)
            candidate = staging / "adapter"
            fmt.link_control(arm, source, archives[version], candidate)
            original_sha = fmt.digest(candidate)
            linked = perf_counter()

            mismatches = check_observations(staging, candidate, inputs, old,
                                            probe if observer == "external" else None)
            if fmt.digest(candidate) != original_sha:
                raise ValueError("the candidate changed during verification")
            verified = perf_counter()

            published = root / stage
            if stage == "fault":
                assert mismatches == {"report_number": [fault_case], "report_number_compat": [fault_case]}, mismatches
                assert not published.exists()
            else:
                assert not mismatches, (arm, stage, mismatches)
                publish_bundle(staging, candidate, original_sha, expected_bytes, expected_sha256, published)

        timings[stage] = dict(total=perf_counter() - started, approval=prepared - started,
                              link=linked - prepared, verify=verified - linked)
    return timings


def summarize(rows):
    result = {}
    for arm in ARMS:
        tests = [row["runs"][arm] for row in rows]
        result[arm] = {stage: round(median(run[stage]["total"] for run in tests), 3) for stage in STAGES}
        result[arm]["fault_and_accepted"] = round(median(
            run["fault"]["total"] + run["accepted"]["total"] for run in tests
        ), 3)
        if arm != "mizume":
            result[arm]["accepted_phase_seconds"] = {
                phase: round(median(run["accepted"][phase] for run in tests), 3)
                for phase in ("approval", "link", "verify")
            }
    return result


def run(root, binary, sources, repetitions):
    archives = fmt.prepare(root, sources)
    samples = rules.fmt_samples()
    started = perf_counter()
    _, revisions, scope = wide.fixture(root, archives, samples)
    common_preparation = round(perf_counter() - started, 3)
    probe = wide.prepare_program(root / "fmt-probe", (fmt.HERE / "fmt_state_probe.py").read_text())
    fault_bits, = rules.input_bits((1e23,))
    fault_case = f"bits_{fault_bits:016x}"
    rows = []
    for index in range(repetitions):
        order = ARMS[index % len(ARMS):] + ARMS[:index % len(ARMS)]
        runs = {}
        for arm in order:
            directory = root / f"{index}-{arm}"
            if arm == "mizume":
                timings = {}
                release = wide.publish(directory, binary, archives, scope, revisions, probe, timings=timings)
                assert release["checked"] == len(samples) * len(fmt.ALL_VIEWS)
                assert release["fault"]["case"] == fault_case
                runs[arm] = {stage: {"total": timings[stage]} for stage in STAGES}
            else:
                runs[arm] = source_release(directory, arm, archives, scope, fault_case, probe)
        # Keep every trial so median shifts and order effects remain visible.
        rows.append(dict(order=order, runs=runs))
    medians = summarize(rows)
    for row in rows:
        for arm in ARMS:
            for stage in STAGES:
                row["runs"][arm][stage] = {name: round(value, 3) for name, value in row["runs"][arm][stage].items()}
    return dict(machine=platform.machine(), system=platform.system(), repetitions=repetitions,
                inputs=rules.sample_receipt(samples), observations_per_candidate=len(samples) * len(fmt.ALL_VIEWS),
                common_preparation_seconds=common_preparation, median_seconds=medians, runs=rows)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=len(ARMS))
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fmt-cost-") as directory:
        result = run(Path(directory).resolve(), args.binary.resolve(), args.archives.resolve(), args.repetitions)
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
