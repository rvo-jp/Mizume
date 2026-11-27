"""Import published jq search tests and replay them at native release gates."""

from argparse import ArgumentParser
from contextlib import chdir
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility.jq_upstream.probe import canonical, events, observe
from benchmarks.compatibility.zlib_count_contract import command
from benchmarks.compatibility.zlib_count_workflow import checkpoint
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_format import (
    SHARED_COMPILER_OPTIONS, installed_names, library_identity_flag, library_name, loader_name,
)
from benchmarks.recovery.literal_repair_replay import call


OLD, NEW = "1.7.1", "1.8.1"
FIXTURE = Path(__file__).resolve().with_name("jq_upstream")
DIGESTS = {
    OLD: dict(binary="0bbe619e663e0de2c550be2fe0d240d076799d6f8a652b70fa04aea8a8362e8a",
              source="478c9ca129fd2e3443fe27314b455e211e0d8c60bc8ff7df703873deeee580c2"),
    NEW: dict(binary="a9fe3ea2f86dfc72f6728417521ec9067b343277152b114f4e98d8cb0e263603",
              source="2be64e7129cecb11d5906290eba10af694fb9e3e7f9fc208a311dc33ca837eb0"),
}
SEARCH = re.compile(r"\b(?:index|rindex|indices)\(")
C_SIGNATURE = dict(params=["const_u8_bytes", "const_u8_bytes"], returns="i32")


@dataclass(frozen=True)
class Case:
    program: str
    input: str
    outputs: tuple[str, ...]

    def params(self):
        return dict(program=self.program, input=self.input)

    def expected(self):
        return [json.loads(line) for line in self.outputs]


def import_cases(file):
    cases = {}
    for block in re.split(r"\n[ \t]*\n", file.read_text(encoding="utf-8")):
        lines = tuple(line for line in block.split("\n") if line.strip() and not line.startswith("#"))
        if not lines or not SEARCH.search(lines[0]):
            continue
        program, data, *outputs = lines
        case = Case(program, data, tuple(outputs))
        key = "jq_" + sha256(program.encode() + b"\0" + canonical(json.loads(data))).hexdigest()[:20]
        if key in cases:
            raise ValueError(f"duplicate jq test {key}")
        for value in case.expected():
            canonical(value)
        cases[key] = case
    return cases


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def prepare_releases(root, inputs):
    assets = root / "archives"
    assets.mkdir()
    builds = {}
    for version, checksums in DIGESTS.items():
        name = f"jq-{version}"
        binary, source = inputs / name, inputs / f"{name}.tar.gz"
        assert digest(binary) == checksums["binary"] and digest(source) == checksums["source"]
        assert command([binary, "--version"], root).decode().strip() == name
        command(["tar", "-xf", source, "-C", root], root)
        checkout = root / name
        cases = import_cases(checkout / "tests/jq.test")
        command(["./configure", "--without-oniguruma", "--disable-shared", "--enable-static", "CFLAGS=-O2"], checkout)
        command(["make", "-j3"], checkout)
        assert command([checkout / "jq", "--version"], checkout).decode().strip() == name
        bridge = checkout / "filter.o"
        command(["clang", "-std=c17", "-O2", "-Wall", "-Wextra", "-Werror",
                 "-I", checkout / "src", "-c", FIXTURE / "bridge.c", "-o", bridge], checkout)
        combined = checkout / "libjq-filter.a"
        command(["libtool", "-static", "-o", combined, bridge, checkout / ".libs/libjq.a"], checkout)
        archive = assets / f"{digest(combined)}.a"
        combined.rename(archive)
        builds[version] = dict(binary=binary, archive=archive, cases=cases)
    return assets, builds


def native_suite(root, label, binary, cases):
    test = root / f"{label}.test"
    test.write_text("\n\n".join("\n".join((case.program, case.input, *case.outputs))
                                for case in cases.values()) + "\n\n", encoding="utf-8")
    result = run([binary, "--run-tests", test], cwd=root, capture_output=True, text=True, timeout=15)
    counts, = re.findall(r"^(\d+) of (\d+) tests passed \((\d+) malformed, (\d+) skipped\)$",
                         result.stdout, re.MULTILINE)
    passed, total, malformed, skipped = map(int, counts)
    assert total == len(cases) and malformed == skipped == 0
    assert (result.returncode == 0) == (passed == total)
    return dict(passed=passed, total=total)


def release_inputs(cases):
    return {name: dict(input=case.params(), trace=events(case.expected())) for name, case in cases.items()}


def initial_graph(binary, graph, archive):
    edits = GraphEdits()
    dependency = edits.node("native_archive", name="jq", sha256=archive.stem)
    declaration = edits.node("c_import", symbol="jq_filter_json", signature=C_SIGNATURE,
                             archive=dict(dependency=dependency))
    params = [edits.node("parameter", name=name, ty="byte_view") for name in ("program", "json")]
    value = edits.node("unsafe_c_call", **{"import": declaration}, args=list(map(edits.read, params)))
    filter_ = edits.function("filter_json", params, value)
    ready = edits.function("library_ready", [], edits.integer(1))
    edits.node("module", name="jq", functions=[filter_, ready], exports=[filter_, ready])
    edits.node("c_export", symbol="filter_json", function=filter_, signature=C_SIGNATURE)
    export = edits.node("c_export", symbol="library_ready", function=ready, arity=0)
    edits.node("requirement", statement="Keep the readiness result", retained=True,
               targets=[export], inputs=[], expected_result=1)
    edits.commit(binary, graph)
    return dependency


def checkpoint_cases(graph, file, contract, message):
    file.write_text(json.dumps(contract, separators=(",", ":")))
    git(graph.parent, "add", "--", file.name)
    return checkpoint(graph, message)


def mizume_release(root, binary, archives, release_archives, old, additions):
    root.mkdir()
    graph, policy, approved = (root / name for name in ("filter.spg.json", "policy.json", "tests.json"))
    observer = root / "observe"
    observer.write_text("#!/usr/bin/env python3\n" + (FIXTURE / "probe.py").read_text())
    observer.chmod(0o755)
    approved_observer = digest(observer)
    with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(archives), "MIZUME_RELEASE_POLICY": str(policy)}):
        dependency = initial_graph(binary, graph, release_archives[OLD])
        git(root, "init", "--quiet")
        original, added = release_inputs(old), release_inputs(additions)
        expectations = dict(cases=original, views={"outputs": {"mode": "stream"}})
        base = checkpoint_cases(graph, approved, dict(events=expectations), "Approve the old upstream tests")

        def deliver(stage, version, cases=None, *, dry_run=False):
            config = dict(baseline=dict(file=approved.name))
            if cases is not None:
                config["add_cases"] = cases
            policy.write_text(json.dumps(dict(
                format=1, artifact="dylib", preserve_from=base,
                native_probe=dict(executable=str(observer), sha256=approved_observer, events=config,
                                  export_event_contract=True))))
            prior = graph.read_bytes()
            snapshot = json.loads(prior)
            current = snapshot["nodes"][str(dependency)]["sha256"]
            target = release_archives[version].stem
            edits = [] if current == target else [
                dict(op="replace", id=dependency, node=dict(kind="native_archive", name="jq", sha256=target)),
            ]
            image = graph.with_name(library_name(stage))
            reply, result = call(binary, graph, "deliver", dict(revision=snapshot["revision"], edits=edits,
                                                                output=image.name, dry_run=dry_run))
            if reply["isError"]:
                assert graph.read_bytes() == prior and not image.exists(), result
                issue, = result["diagnostics"]
                assert issue["code"] == "release_probe_event_mismatch", issue
                return dict(status="rejected", case=issue["release_probe_events"]["case"]), None
            assert result["artifact"]["status"] == ("verified" if dry_run else "published"), result
            receipt = result["native_probe"]
            if dry_run:
                assert graph.read_bytes() == prior and not image.exists()
            else:
                assert digest(image) == receipt["artifact_sha256"]
            return dict(status=result["artifact"]["status"], cases=receipt["checked_event_cases"]), receipt

        first, _ = deliver("initial", OLD)
        preview, _ = deliver("preserved", NEW, dry_run=True)
        old_rejected, _ = deliver("more_tests", OLD, added)
        upgraded, receipt = deliver("upgraded", NEW, added)
        assert receipt is not None, upgraded
        assert receipt["event_contract"]["events"]["cases"] == dict(original, **added)
        assert first == dict(status="published", cases=len(old)) and preview == dict(status="verified", cases=len(old))
        assert upgraded == dict(status="published", cases=len(old) + len(additions))
        assert old_rejected["status"] == "rejected" and old_rejected["case"] in added
        base = checkpoint_cases(graph, approved, receipt["event_contract"], "Approve the new upstream tests")
        rollback, _ = deliver("rollback", OLD)
        assert rollback == old_rejected and digest(observer) == approved_observer
    return dict(initial=first, upgrade_preserve=preview, add_tests_old=old_rejected,
                upgrade=upgraded, rollback=rollback)


def compile_control(arm, work, archive, output):
    identity = library_identity_flag(output.name)
    if arm == "rust":
        source = work / "filter.rs"
        source.write_text(
            'unsafe extern "C" { fn jq_filter_json(a: *const u8, n: usize, b: *const u8, m: usize) -> i32; }\n'
            '#[unsafe(no_mangle)]\npub unsafe extern "C" fn filter_json(a: *const u8, n: usize, b: *const u8, m: usize) -> i32 {\n'
            '    unsafe { jq_filter_json(a, n, b, m) }\n}\n')
        args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", source, "-C", f"link-arg={identity}",
                "-C", f"link-arg={archive}"]
    else:
        source = work / "filter.cpp"
        source.write_text(
            '#include <cstdint>\n#include <cstddef>\n'
            'extern "C" int32_t jq_filter_json(const uint8_t *, size_t, const uint8_t *, size_t);\n'
            'extern "C" int32_t filter_json(const uint8_t *a, size_t n, const uint8_t *b, size_t m) {\n'
            '    return jq_filter_json(a, n, b, m);\n}\n')
        args = ["clang++", "-O2", *SHARED_COMPILER_OPTIONS, identity, source, archive]
    command([*args, "-o", output], work)


def source_controls(root, release_archives, old, new):
    results = {}
    for arm in ("rust", "cpp"):
        controls = {}
        for version, archive in release_archives.items():
            work = root / f"{arm}-{version}"
            work.mkdir()
            output = work / library_name("filter")
            compile_control(arm, work, archive, output)
            before = digest(output)
            with chdir(work):
                observed = observe(output, {name: case.params() for name, case in new.items()})
            assert digest(output) == before and installed_names(output) == [loader_name(output.name)]
            counts = {}
            for label, cases in (("old_tests", old), ("new_tests", new)):
                passed = sum(observed[name] == case.expected() for name, case in cases.items())
                published = work / label / output.name
                if passed == len(cases):
                    published.parent.mkdir()
                    os.link(output, published)
                    assert digest(published) == before
                else:
                    assert not published.exists()
                counts[label] = dict(passed=passed, total=len(cases))
            controls[version] = counts
        results[arm] = controls
    return results


def study(root, binary, inputs):
    archives, builds = prepare_releases(root, inputs)
    old, new = (builds[version]["cases"] for version in (OLD, NEW))
    assert len(old) == 8 and len(new) == 12 and old.items() <= new.items()
    additions = {name: case for name, case in new.items() if name not in old}
    direct = {
        version: {label: native_suite(root, f"{version}-{label}", build["binary"], cases)
                  for label, cases in (("old_tests", old), ("new_tests", new))}
        for version, build in builds.items()
    }
    assert direct == {
        OLD: dict(old_tests=dict(passed=8, total=8), new_tests=dict(passed=8, total=12)),
        NEW: dict(old_tests=dict(passed=8, total=8), new_tests=dict(passed=12, total=12)),
    }
    release_archives = {version: build["archive"] for version, build in builds.items()}
    controls = source_controls(root, release_archives, old, new)
    assert all(control == direct for control in controls.values())
    differences = {}
    for name, case in additions.items():
        earlier = command([builds[OLD]["binary"], "-c", case.program], root,
                          stdin=case.input.encode("utf-8"))
        previous, = [json.loads(line) for line in earlier.splitlines()]
        expected, = case.expected()
        assert previous != expected
        differences[name] = dict(program=case.program, old=previous, new=expected)
    return dict(direct=direct, source_controls=controls, added_outputs=differences,
                mizume=mizume_release(root / "mizume", binary, archives, release_archives, old, additions))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-jq-tests-") as work:
        report = study(Path(work).resolve(), args.binary.resolve(), args.inputs.resolve())
    print(json.dumps(report, sort_keys=True, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
