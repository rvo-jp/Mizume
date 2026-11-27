"""Carry a generated statement-recovery contract into a native API release."""

from argparse import ArgumentParser
from hashlib import sha256
from inspect import getsource
import json
import os
from pathlib import Path
from sys import executable
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.sqlite.sqlite_finalize import build
from benchmarks.compatibility.sqlite.pdo import gate_probe
from benchmarks.compatibility.sqlite.sqlite_pdo_recovery import (
    ANCHORS, FIXTURES, ISOLATED, SEQUENCES, UNSEEDED_PAIRS, expected, write_sequences,
)
from benchmarks.compatibility.sqlite.sqlite_wrapper_comparison import SQLITE_RELEASE, SQLITE_VERSION
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import LINUX, SHARED_COMPILER_OPTIONS, exported_symbols, library_name
from benchmarks.recovery.literal_repair_replay import call


ENTRY, ALIAS = "insert_sequence", "insert_compat"
SIGNATURE = dict(params=["const_u8_bytes"], returns="i32")
VIEW = dict(mode="stream", channel="status", state="rows")


def cases(group):
    output = {}
    for seeded, keys in group:
        encoded = "".join(map(str, keys))
        name = f"keys_{int(seeded)}_{encoded}"
        result = expected(seeded, keys)
        trace = [dict(kind="value", channel="status", value=status) for status in result["statuses"]]
        output[name] = dict(input=dict(seeded=seeded, keys=encoded), trace=[*trace, dict(kind="end")],
                            state=dict(rows=result["rows"]))
    return output


def graph_setup(binary, graph, archive):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="SQLite", sha256=archive.stem)
    imported = edits.node("c_import", symbol="fixture_insert_sequence",
                          signature=dict(params=[*SIGNATURE["params"], "i32"], returns="i32"),
                          archive=dict(dependency=dependency))
    data = edits.node("parameter", name="operations", ty="byte_view")
    mode = edits.integer(0)
    invocation = edits.node("unsafe_c_call", **{"import": imported}, args=[edits.read(data), mode])
    function = edits.function(ENTRY, [data], invocation)
    export = edits.node("c_export", symbol=ENTRY, function=function, signature=SIGNATURE)
    module = edits.node("module", name="jobs", functions=[function], exports=[function])
    edits.node("requirement", statement="An unused key can be inserted", retained=True,
               targets=[export], inputs=[[0, 1]], expected_result=0)
    edits.commit(binary, graph)
    return export, module, function, mode, imported


def add_alias(snapshot, module, function):
    edits = GraphEdits(snapshot["revision"], snapshot["next_id"])
    data = edits.node("parameter", name="operations", ty="byte_view")
    forwarded = edits.node("call", function=function, args=[edits.read(data)])
    alias = edits.function(ALIAS, [data], forwarded)
    edits.node("c_export", symbol=ALIAS, function=alias, signature=SIGNATURE)
    old = snapshot["nodes"][str(module)]
    members = dict(old, functions=[*old["functions"], alias], exports=[*old["exports"], alias])
    return [*edits.requests[1:], dict(op="replace", id=module, node=members)], forwarded


def stage_generator(root, python):
    generator = root / "generate-cases"
    generator.write_text("\n".join([
        f"#!{python}",
        "from itertools import product\nimport json\nfrom pathlib import Path\nimport sqlite3\nimport sys",
        getsource(write_sequences), getsource(expected), getsource(cases),
        f"anchor = {ANCHORS['first_failure']!r}",
        '''recovery = [*write_sequences(False, 2), *write_sequences(True, 2),
            *write_sequences(False, 3), *write_sequences(True, 3), anchor]
Path(sys.argv[1]).write_text(json.dumps(cases(recovery), separators=(",", ":"), sort_keys=True))
''',
    ]))
    generator.chmod(0o755)
    out = root / "generated.json"
    command([generator, out], root)
    return dict(executable=str(generator), sha256=sha256(generator.read_bytes()).hexdigest()), out


def mizume(root, binary, archive, observer, generator, generated, single, additional, focused):
    root.mkdir()
    graph, approval, policy = (root / name for name in ("jobs.spg.json", "events.json", "policy.json"))
    git(root, "init", "--quiet")
    export, module, function, mode, imported = graph_setup(binary, graph, archive)
    baseline = checkpoint(graph, "Approve the initial SQLite bridge")
    coverage = dict(module=module, abi_from=export)
    pinned = dict(baseline=dict(file=approval.name))
    weak = dict(cases=single, views={ENTRY: VIEW}, follow_exports=True)
    guide = dict(executable=str(observer), sha256=sha256(observer.read_bytes()).hexdigest(),
                 c_exports_using=coverage, export_event_contract=True)

    def replace_mode(value):
        return dict(op="replace", id=mode, node=dict(kind="i32", value=value))

    def ship(label, events, edits=(), *, dry=False, reject=None):
        policy.write_text(json.dumps(dict(format=1, artifact="dylib", preserve_from=baseline,
                                          native_probe=dict(guide, events=events)), separators=(",", ":")))
        before = graph.read_bytes()
        output = library_name(label)
        reply, result = call(binary, graph, "deliver", dict(
            revision=json.loads(before)["revision"], output=output, edits=list(edits), dry_run=dry, receipt="summary",
        ))
        if reject is not None:
            assert reply["isError"] and graph.read_bytes() == before and not (root / output).exists(), result
            issue, = result["diagnostics"]
            assert issue["code"] == reject, result
            return issue
        assert not reply["isError"] and result["artifact"]["status"] == ("verified" if dry else "published"), result
        if dry:
            assert graph.read_bytes() == before and not (root / output).exists(), result
        return result["native_probe"]

    def retain(receipt, message):
        approval.write_text(json.dumps(receipt["event_contract"], separators=(",", ":")))
        git(root, "add", "--", approval.name)
        return checkpoint(graph, message)

    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy), "MIZUME_NATIVE_ARCHIVES": str(archive.parent)}):
        initial = ship("initial", weak)
        still_passes = ship("weak_fault", weak, [replace_mode(1)], dry=True)
        assert initial["checked_event_cases"] == still_passes["checked_event_cases"] == len(single)
        isolated_baseline = baseline = retain(initial, "Approve isolated cases")
        focus_policy = dict(pinned, add_cases=focused)
        focus = ship("focused", focus_policy, dry=True)
        assert focus["checked_event_cases"] == len(single) + len(focused)
        for value in (1, 2):
            ship(f"focused_fault_{value}", focus_policy, [replace_mode(value)], dry=True,
                 reject="release_probe_event_mismatch")
        additions = dict(pinned, add_cases=additional)
        checked = ship("recovery", additions)
        total = len(single) + len(additional)
        assert checked["checked_event_cases"] == total
        assert checked["event_contract"]["events"]["cases"] == dict(single, **additional)
        baseline = retain(checked, "Approve generated recovery cases")
        approval_size = approval.stat().st_size
        seeded_pairs = cases(write_sequences(True, 2))
        size_limit = ship("add_seeded_pairs", dict(pinned, add_cases=seeded_pairs),
                          reject="invalid_release_event_contract_export")

        missing_reset = ship("missing_reset", pinned, [replace_mode(1)], reject="release_probe_event_mismatch")
        missing_row = ship("missing_row", pinned, [replace_mode(2)], reject="release_probe_event_mismatch")
        assert "state" not in missing_reset["release_probe_events"], missing_reset
        assert missing_row["release_probe_events"]["state"] == "rows", missing_row

        # Restart from the approved isolated cases to compare storage formats.
        baseline = isolated_baseline
        guide["case_generator"] = generator
        digest = sha256(generated.read_bytes()).hexdigest()
        assert json.loads(generated.read_bytes()) == dict(additional, **seeded_pairs)
        generated_policy = dict(pinned, add_generated_cases_sha256=digest)
        altered = ship("altered_generation", dict(pinned, add_generated_cases_sha256="0" * 64),
                       reject="release_probe_generated_cases_changed")
        duplicates = ship("duplicate_generated", dict(generated_policy, add_cases=seeded_pairs),
                          reject="invalid_release_probe_generated_cases")
        guide["case_generator"] = dict(generator, sha256="0" * 64)
        altered_program = ship("altered_program", generated_policy, reject="invalid_release_probe_case_generator")
        guide["case_generator"] = generator
        guide.pop("case_generator")
        missing_program = ship("missing_program", generated_policy,
                               reject="invalid_release_probe_case_generator")
        guide["case_generator"] = generator
        generated_only = dict(views=weak["views"], follow_exports=True, generated_cases_sha256=digest)
        assert ship("generate_only", generated_only, dry=True)["checked_event_cases"] == len(additional) + len(seeded_pairs)
        compact = ship("compact", generated_policy)
        compact_contract = compact["event_contract"]["events"]
        assert compact_contract["cases"] == single and compact_contract["generated_cases_sha256"] == digest
        total += len(seeded_pairs)
        assert compact["checked_event_cases"] == total
        baseline = retain(compact, "Approve the generated corpus without copying its cases")
        compact_size = approval.stat().st_size
        materialized = json.loads(approval.read_bytes())
        materialized["events"].pop("generated_cases_sha256")
        materialized["events"]["cases"].update(json.loads(generated.read_bytes()))
        materialized_size = len(json.dumps(materialized, separators=(",", ":")).encode())
        assert materialized_size > 16 * 1024

        replace = ship("replace_corpus", dict(pinned, add_generated_cases_sha256="0" * 64),
                       reject="release_probe_contract_changed")
        dropped = ship("drop_corpus", dict(weak, **pinned), reject="release_probe_contract_changed")
        regenerated_reset = ship("regenerated_reset", pinned, [replace_mode(1)], reject="release_probe_event_mismatch")
        regenerated_row = ship("regenerated_row", pinned, [replace_mode(2)], reject="release_probe_event_mismatch")
        assert "state" not in regenerated_reset["release_probe_events"], regenerated_reset
        assert regenerated_row["release_probe_events"]["state"] == "rows", regenerated_row

        snapshot = json.loads(graph.read_bytes())
        alias_edits, invocation = add_alias(snapshot, module, function)
        receipt = ship("alias", pinned, alias_edits)
        assert receipt["inherited_event_views"] == {ALIAS: ENTRY} and receipt["checked_event_cases"] == 2 * total
        baseline = retain(receipt, "Approve the new forwarding export")

        # A detached implementation of the same shape must be explicitly covered.
        current = json.loads(graph.read_bytes())
        old_call = current["nodes"][str(invocation)]
        args = [*old_call["args"], current["next_id"]]
        direct = dict(op="replace", id=invocation, node=dict(kind="unsafe_c_call", **{"import": imported}, args=args))
        mode_one = dict(op="insert", node=dict(kind="i32", value=1))
        detached = ship("detached_alias", pinned, [mode_one, direct], reject="missing_release_probe_view")
        explicit = dict(pinned, set_views={ALIAS: VIEW})
        alias_reset = ship("explicit_alias", explicit, [mode_one, direct], reject="release_probe_event_mismatch")
        assert alias_reset["release_probe_events"]["view"] == ALIAS, alias_reset

    return dict(isolated=still_passes["checked_event_cases"], focused=focus["checked_event_cases"],
                expanded=dict(cases=checked["checked_event_cases"], bytes=approval_size),
                generated=dict(cases=total, bytes=compact_size, expanded_equivalent_bytes=materialized_size,
                               sha256=digest, program_bytes=Path(generator["executable"]).stat().st_size,
                               altered_data=altered["code"], altered_program=altered_program["code"],
                               missing_program=missing_program["code"], duplicates=duplicates["code"],
                               replaced_approval=replace["code"], removed_approval=dropped["code"]),
                inherited=receipt["inherited_event_views"], alias_cases=receipt["checked_event_cases"],
                rejects=dict(missing_reset=regenerated_reset["release_probe_events"],
                             missing_row=regenerated_row["release_probe_events"],
                             missing_view=detached["code"], alias_reset=alias_reset["release_probe_events"],
                             extra_seeded_pairs=size_limit["code"]))


def control_source(arm, entries):
    if arm == "rust":
        source = ['unsafe extern "C" { fn fixture_insert_sequence(p: *const u8, n: usize, mode: i32) -> i32; }']
        for symbol, target in entries.items():
            call = f"{target}(p, n)" if isinstance(target, str) else f"fixture_insert_sequence(p, n, {target})"
            source.append(f'''#[unsafe(no_mangle)]
pub unsafe extern "C" fn {symbol}(p: *const u8, n: usize) -> i32 {{
    unsafe {{ {call} }}
}}''')
    else:
        source = ['#include <stdint.h>', '#include <stddef.h>',
                  'extern "C" int32_t fixture_insert_sequence(const uint8_t *, size_t, int32_t);']
        for symbol, target in entries.items():
            call = f"{target}(p, n)" if isinstance(target, str) else f"fixture_insert_sequence(p, n, {target})"
            source.append(f'''extern "C" int32_t {symbol}(const uint8_t *p, size_t n) {{
    return {call};
}}''')
    return "\n".join(source) + "\n"


def controls(root, archive, single, additional):
    root.mkdir()
    all_cases = dict(single, **additional)
    stages = dict(
        isolated_fault=({ENTRY: 1}, single, None),
        expected=({ENTRY: 0}, all_cases, None),
        reset_fault=({ENTRY: 1}, all_cases, "trace"),
        state_fault=({ENTRY: 2}, all_cases, "state"),
        alias=({ENTRY: 0, ALIAS: ENTRY}, all_cases, None),
        detached_alias=({ENTRY: 0, ALIAS: 1}, all_cases, "unregistered"),
        alias_fault=({ENTRY: 0, ALIAS: 1}, all_cases, "trace"),
    )
    arms = {}
    for arm in ("rust", "cpp"):
        results = {}
        for label, (entries, contract, first_mismatch) in stages.items():
            views = {ENTRY: VIEW}
            if label == "alias_fault":
                views[ALIAS] = VIEW
            # The source wrappers and their coverage share a single declaration table.
            origins = {symbol: symbol if symbol in views else target for symbol, target in entries.items()}
            unknown = [symbol for symbol, view in origins.items() if view not in views]
            if unknown:
                assert first_mismatch == "unregistered" and unknown == [ALIAS], unknown
                results[label] = dict(unregistered=unknown)
                continue
            work = root / f"{arm}-{label}"
            work.mkdir()
            source = work / ("bridge.rs" if arm == "rust" else "bridge.cpp")
            source.write_text(control_source(arm, entries))
            image = work / library_name("jobs")
            if arm == "rust":
                flags = ["rustc", "--edition=2024", "-O", "--crate-type=cdylib", source, "-C", f"link-arg={archive}"]
                if LINUX:
                    flags.extend(("-C", "link-arg=-lm", "-C", "link-arg=-pthread"))
            else:
                flags = ["clang++", "-std=c++20", *SHARED_COMPILER_OPTIONS, source, archive]
                if LINUX:
                    flags.extend(("-lm", "-pthread"))
            command([*flags, "-o", image], work)
            symbols = {symbol for symbol in exported_symbols(image) if symbol.startswith("insert_")}
            assert symbols == entries.keys()
            inputs = {case: specification["input"] for case, specification in sorted(contract.items())}
            outputs = gate_probe.observe(image, sorted(symbols), inputs)
            differences = []
            for symbol, observed in outputs.items():
                group = views[origins[symbol]]["state"]
                for name, actual in observed.items():
                    case = contract[name]
                    for kind, want in (("trace", case["trace"]), ("state", case["state"][group])):
                        if actual[kind] != want:
                            differences.append(dict(view=symbol, case=name, kind=kind))
            first = differences[0] if differences else None
            assert (first["kind"] if first else None) == first_mismatch, differences[:1]
            if label == "alias_fault":
                assert first["view"] == ALIAS
            counts = {kind: sum(row["kind"] == kind for row in differences) for kind in ("trace", "state")}
            results[label] = dict(cases=len(symbols) * len(inputs), first_mismatch=first, mismatches=counts)
        arms[arm] = results
    assert arms["rust"] == arms["cpp"]
    return arms


def run(root, binary, archives):
    assets = root / "archives"
    assets.mkdir()
    archive, _ = build(archives, root / "sqlite", assets, SQLITE_VERSION, release=SQLITE_RELEASE,
                       threadsafe=1, fixture_source=FIXTURES / "gate_fixture.c")
    observer = root / "observe"
    observer.write_text("#!/usr/bin/env python3\n" + (FIXTURES / "gate_probe.py").read_text())
    observer.chmod(0o755)
    single = cases(ISOLATED)
    additional = cases([*UNSEEDED_PAIRS, *SEQUENCES])
    generator, generated = stage_generator(root, executable)
    kernel = mizume(root / "mizume", binary, archive, observer, generator, generated, single, additional,
                    cases(ANCHORS.values()))
    conventional = controls(root / "source", archive, single, json.loads(generated.read_bytes()))
    for stage, check in (("reset_fault", "missing_reset"), ("state_fault", "missing_row"), ("alias_fault", "alias_reset")):
        diagnostic = kernel["rejects"][check]
        first = conventional["rust"][stage]["first_mismatch"]
        assert diagnostic["case"] == first["case"] and diagnostic["view"] == first["view"]
    return dict(sqlite=SQLITE_VERSION, mizume=kernel, source_controls=conventional)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-pdo-gate-") as directory:
        result = run(Path(directory).resolve(), args.binary.resolve(), args.archives.resolve())
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
