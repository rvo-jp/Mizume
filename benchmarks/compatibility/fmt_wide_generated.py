"""Release the full fmt revision corpus against independently derived state values."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
from inspect import getsource
import json
import os
from pathlib import Path
import struct
from sys import executable
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from benchmarks.compatibility import fmt_state_revisions as fmt
from benchmarks.compatibility import format_revision_rules as rules
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


def encoded(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def prepare_program(path, source):
    path.write_text(f"#!{executable}\nfrom pathlib import Path\nimport sys\n{source}")
    path.chmod(0o755)
    return dict(executable=str(path), sha256=fmt.digest(path))


def prepare_cases(root, name, cases):
    payload = root / f"{name}.json"
    payload.write_bytes(encoded(cases))
    program = prepare_program(root / name,
                              f"Path(sys.argv[1]).write_bytes(Path({str(payload)!r}).read_bytes())\n")
    return program, fmt.digest(payload), payload


def revision_values(cases):
    changes = {}
    for name, case in cases.items():
        value = bytes(case["state"]["alternate"]).decode("ascii")
        changed = remove_alternate_zero(value)
        if changed != value:
            changes[name] = {"alternate": list(changed.encode("ascii"))}
    return changes


# Both the pinned executable and the independent CI check use this rule.
remove_alternate_zero = rules.remove_alternate_zero


def fixture(root, archives, samples):
    source = root / "authority.cpp"
    source.write_text(fmt.control_source("cpp"))
    library = root / library_name("authority")
    fmt.link_control("cpp", source, archives[fmt.INTERMEDIATE], library)
    outputs = rules.fmt_outputs(ctypes.CDLL(str(library)), rules.FMT_FORMATS, samples)
    old = {}
    for index, value in enumerate(samples):
        key = f"{value:016x}"
        old[f"bits_{key}"] = dict(
            input={"bits": key}, trace=[dict(kind="end")],
            state=dict(alternate=list(outputs["{:#}"][index].encode("ascii")),
                       padded=list(outputs["{:08}"][index].encode("ascii"))),
        )
    prior_program, prior_sha, prior_payload = prepare_cases(root, "prior-cases", old)
    source = "\n".join([
        "import json",
        getsource(remove_alternate_zero),
        getsource(revision_values),
        'prior = json.loads(Path(sys.argv[2]).read_bytes())',
        'Path(sys.argv[1]).write_text(json.dumps(revision_values(prior), separators=(",", ":"), sort_keys=True))',
        "",
    ])
    program = prepare_program(root / "derive-revisions", source)
    revisions_path = root / "revisions.json"
    command([program["executable"], revisions_path, prior_payload], root)
    revisions = json.loads(revisions_path.read_bytes())
    assert revisions == revision_values(old)
    current = fmt.amend(old, revisions)
    current_program, current_sha, current_payload = prepare_cases(root, "current-cases", current)
    witness = next(iter(revisions))
    previous = current[witness]["state"]["alternate"]
    current[witness]["state"]["alternate"] = [ord("X"), *previous[1:]]
    wrong_program, wrong_sha, _ = prepare_cases(root, "incorrect-cases", current)
    current[witness]["state"]["alternate"] = previous
    return current, revisions, dict(
        prior_program=prior_program, prior_sha=prior_sha,
        current_program=current_program, current_sha=current_sha,
        wrong_program=wrong_program, wrong_sha=wrong_sha,
        revision_program=program, revision_sha=fmt.digest(revisions_path),
        corpus_bytes=current_payload.stat().st_size,
        prior_payload=prior_payload,
    )


def publish(root, binary, archives, scope, revisions, probe, *, timings=None):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("fmt.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    dependency, coverage = fmt.seed(binary, graph, archives[fmt.INTERMEDIATE])
    anchor = checkpoint(graph, "Pin the prior fmt archive")
    views = {name: dict(mode="stream", state=group) for name, group in fmt.ROOT_VIEWS.items()}

    def ship(label, version, events, programs, *, reject=None):
        started = perf_counter()
        policy.write_bytes(encoded(dict(format=1, artifact="dylib", preserve_from=anchor,
                                        native_probe=dict(probe, c_exports_using=coverage, events=events,
                                                          export_event_contract=True, **programs))))
        before = graph.read_bytes()
        output = root / library_name(label)
        graph_before = json.loads(before)
        archive = dict(kind="native_archive", name="fmt", sha256=archives[version].stem)
        edit = [] if graph_before["nodes"][str(dependency)] == archive else [
            dict(op="replace", id=dependency, node=archive),
        ]
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives[version].parent),
                                     "MIZUME_RELEASE_POLICY": str(policy)}):
            reply, result = call(binary, graph, "deliver",
                                 dict(revision=graph_before["revision"], edits=edit,
                                      output=output.name, receipt="summary"))
        if reject:
            assert reply["isError"] and before == graph.read_bytes() and not output.exists(), result
            issue, = result["diagnostics"]
            assert issue["code"] == reject, issue
            if timings is not None:
                timings[label] = perf_counter() - started
            return issue
        assert not reply["isError"] and result["artifact"]["status"] == "published", result
        assert fmt.digest(output) == result["native_probe"]["artifact_sha256"]
        if timings is not None:
            timings[label] = perf_counter() - started
        return result["native_probe"]

    original = dict(generated_cases_sha256=scope["prior_sha"], views=views, follow_exports=True)
    baseline = ship("original", fmt.INTERMEDIATE, original, dict(case_generator=scope["prior_program"]))
    def retain(receipt, message):
        started = perf_counter()
        approval.write_bytes(encoded(receipt["event_contract"]))
        git(root, "add", "--", approval.name)
        return checkpoint(graph, message), perf_counter() - started

    anchor, retention = retain(baseline, "Approve the full prior corpus")
    if timings is not None:
        timings["original"] += retention
    transition = dict(baseline=dict(file=approval.name, generated_revision_sha256=scope["revision_sha"]),
                      replace_generated_cases_sha256=scope["current_sha"])
    programs = dict(case_generator=scope["current_program"], previous_case_generator=scope["prior_program"],
                    revision_generator=scope["revision_program"])
    calibration = {}
    if timings is None:
        changed_values = ship("changed_values", fmt.ALTERNATE,
                              dict(transition, replace_generated_cases_sha256=scope["wrong_sha"]),
                              dict(programs, case_generator=scope["wrong_program"]), reject="release_probe_contract_changed")
        unpinned_rule = ship("unpinned_rule", fmt.ALTERNATE,
                             dict(transition, baseline=dict(transition["baseline"], generated_revision_sha256="0" * 64)),
                             programs, reject="release_probe_generated_cases_changed")
        calibration = dict(incorrect_value=changed_values["code"], unpinned_rule=unpinned_rule["code"])
    fault = ship("fault", fmt.FAULT, transition, programs,
                 reject="release_probe_event_mismatch")["release_probe_events"]
    assert bytes([fault["actual"]]) == b"2" and bytes([fault["expected"]]) == b"1", fault
    accepted = ship("accepted", fmt.ALTERNATE, transition, programs)
    assert accepted["generated_revised_states_count"] == len(revisions)
    assert "revised_event_states" not in accepted
    assert accepted["event_contract"]["events"]["generated_cases_sha256"] == scope["current_sha"]
    assert accepted["checked_event_cases"] == baseline["checked_event_cases"]
    if timings is not None:
        _, retention = retain(accepted, "Approve the verified successor corpus")
        timings["accepted"] += retention
    named_approval = dict(transition, baseline=dict(file=approval.name,
                                                   revise_generated_states={case: list(groups) for case, groups in revisions.items()}))
    return dict(checked=accepted["checked_event_cases"], generated_revisions=accepted["generated_revised_states_count"],
                revision_policy_bytes=policy.stat().st_size,
                derived_event_config_bytes=len(encoded(transition)), named_event_config_bytes=len(encoded(named_approval)),
                fault=fault, accepted_receipt_bytes=len(encoded(accepted)), **calibration)


def controls(root, archives, samples, expected):
    output = {}
    symbols = {name: name for name in fmt.ALL_VIEWS}
    for arm in ("cpp", "rust"):
        extension = "cpp" if arm == "cpp" else "rs"
        source = root / f"control-{arm}.{extension}"
        source.write_text(fmt.control_source(arm))
        stages = {}
        for version in (fmt.ALTERNATE, fmt.FAULT):
            image = root / library_name(f"{arm}-{version}")
            fmt.link_control(arm, source, archives[version], image)
            measured = rules.fmt_outputs(ctypes.CDLL(str(image)), symbols, samples)
            mismatches = {}
            for symbol, group in fmt.ALL_VIEWS.items():
                values = (bytes(case["state"][group]).decode("ascii") for case in expected.values())
                bad = [f"bits_{bits:016x}" for bits, actual, wanted in zip(samples, measured[symbol], values, strict=True)
                       if actual != wanted]
                if bad:
                    mismatches[symbol] = bad
            if version == fmt.ALTERNATE:
                assert not mismatches, (arm, mismatches)
            else:
                bits, = rules.input_bits((1e23,))
                failure = [f"bits_{bits:016x}"]
                assert mismatches == {"report_number": failure, "report_number_compat": failure}, (arm, mismatches)
            stages[version] = dict(checked=len(samples) * len(symbols), mismatches=mismatches)
        output[arm] = stages
    assert output["rust"] == output["cpp"]
    return output


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-fmt-wide-") as directory:
        root = Path(directory).resolve()
        archives = fmt.prepare(root, args.archives.resolve())
        samples = rules.fmt_samples()
        expected, revisions, scope = fixture(root, archives, samples)
        probe = prepare_program(root / "fmt-probe", (fmt.HERE / "fmt_state_probe.py").read_text())
        kernel = publish(root / "mizume", args.binary.resolve(), archives, scope, revisions, probe)
        source = controls(root, archives, samples, expected)
        assert kernel["checked"] == len(samples) * len(fmt.ALL_VIEWS) and len(revisions) == 16_501
        print(json.dumps(dict(inputs=rules.sample_receipt(samples), corpus_bytes=scope["corpus_bytes"],
                              mizume=kernel, source_controls=source), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
