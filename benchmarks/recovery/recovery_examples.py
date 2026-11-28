"""Prepare and run the same six public examples in each arm of the recovery experiment."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import ROOT, run, submit
from benchmarks.recovery.function_example_replay import examples, install_graph_examples
from benchmarks.migration.migration_replay import digest, restore, sources
from benchmarks.migration.migration_report import summarize
from benchmarks.migration.public_migration import cpp_library_units, make_public, wrap

ORIGIN = ROOT / "docs/measurements/public-migration-comparison-codex-24beab7.jsonl"
SOURCE_DIR = ORIGIN.parent / "migration-sources"
ORIGIN_SHA256 = "404cad9c964a2eb2faafafd37cdf68502e3b2d5b50e44065ceee8da8d9e16f2f"


HINT = {
    "mizume": "Run the saved public examples with verify.",
    "rust": "Run the supplied public examples with cargo test --offline --test public_examples.",
    "cpp": "Run the supplied public examples with clang++ -std=c++20 -O2 -fwrapv -I. solution.cpp legacy.cpp "
           "adjustable.cpp tests/public_examples.cpp -o public-examples && ./public-examples.",
}


def fixture_path(arm):
    return Path("tests") / ("public_examples.rs" if arm == "rust" else "public_examples.cpp")


def fixture_contents(arm, files, identities):
    if arm != "mizume":
        return files.get(str(fixture_path(arm)))
    graph = json.loads(files[ARTIFACTS[arm]])
    return json.dumps([graph["nodes"].get(str(i)) for i, _ in identities], sort_keys=True)


def install(arm, root, binary, cases):
    if arm == "mizume":
        return install_graph_examples(root / ARTIFACTS[arm], binary, cases)
    write_text_examples(root / fixture_path(arm), arm, cases)


def starting_examples(callers, unrelated):
    return [case for case in examples(callers, unrelated) if case[1] != "fee_with_delta"]


def starting_values(cases, phase):
    return [wrap(inputs[0] - 3) if phase == "recovery" and name == "fee" else wanted
            for _, name, inputs, wanted in cases]


def check_supplied(arm, root, binary, cases, identities, original):
    preserved = fixture_contents(arm, sources(root, arm), identities) == original
    result = {"examples_preserved": preserved}
    if preserved:
        result["example_results"] = observe(arm, root, binary, cases, identities)
    return result


def replay_example_start(row, config, directory, binary, cases):
    arm, phase = row["arm"], row["phase"]
    evidence = {}
    with tempfile.TemporaryDirectory() as temp:
        starter = Path(temp) / "seed"
        starter.mkdir()
        make_public(arm, starter, binary, config["callers"], config["unrelated"], False)
        bare = sources(starter, arm)
        identities = install(arm, starter, binary, cases)
        seeded = sources(starter, arm)
        original = fixture_contents(arm, seeded, identities)
        if phase == "migration" and (digest(seeded) != row["input_sha256"] or
                row["example_bytes_added"] != sum(map(len, seeded.values())) - sum(map(len, bare.values()))):
            raise ValueError("starter with supplied examples differs")
        initial = Path(temp) / "initial"
        restore(directory, row["input_sha256"], initial)
        if "starting_examples" in row:
            if arm == "mizume" and json.loads((initial / ARTIFACTS[arm]).read_bytes())["revision"] != row["starting_revision"]:
                raise ValueError("incorrect archived starting revision")
            observed = observe(arm, initial, binary, cases, identities)
            if observed != row["starting_examples"] or fixture_contents(arm, sources(initial, arm), identities) != original:
                raise ValueError("starting examples disagree with archives")
            evidence["starting_examples"] = observed
    return identities, original, evidence


def write_text_examples(test, arm, cases):
    test.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    if arm == "cpp":
        lines.extend(['#include "rates.hpp"', '#include "routes.hpp"', '#include <cstdio>',
                      '', 'int main() {', '    bool ok = true;'])
    for index, (module, name, inputs, wanted) in enumerate(cases):
        path = ("rates::" if module == "rates" else "") + name
        args = ", ".join(map(str, inputs))
        if arm == "rust":
            lines.extend(["#[test]", f"fn {name}_case_{index}() {{",
                          f"    let actual = billing::{path}({args});",
                          f'    println!("public_example {index} {module}::{name} {{actual}} {wanted}");',
                          f"    assert_eq!(actual, {wanted});", "}", ""])
        else:
            lines.extend(["    {", f"        auto actual = {path}({args});",
                          f'        std::printf("public_example {index} {module}::{name} %d {wanted}\\n", actual);',
                          f"        ok &= actual == {wanted};", "    }"])
    if arm == "cpp":
        lines.extend(["    return ok ? 0 : 1;", "}"])
    with test.open("x") as out:
        out.write("\n".join(lines) + "\n")
    return None


def observe(arm, root, binary, cases, identities):
    if arm == "mizume":
        result, = submit(binary, root / ARTIFACTS[arm], [{"op": "verify"}])
        checks = {c["requirement"]: c for c in result["function_checks"]}
        actual = []
        for (requirement, target), (_, _, _, wanted) in zip(identities, cases, strict=True):
            check = checks[requirement]
            if (check["function"] != target or check["expected"] != wanted or type(check["actual"]) is not int
                    or check["execution"] != {"status": "exited", "code": 0} or check["passed"] != (check["actual"] == wanted)):
                raise ValueError("unexpected native graph example")
            actual.append(check["actual"])
        return actual

    if arm == "rust":
        code, stdout, stderr, _ = run(["cargo", "test", "--offline", "--target-dir", "target",
                                       "--test", "public_examples", "--", "--nocapture", "--test-threads=1"], root, 60)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp).resolve() / "public-examples"
            build, _, error, _ = run(["clang++", "-std=c++20", "-O2", "-fwrapv", "-I", root,
                                      *cpp_library_units(root), root / fixture_path(arm), "-o", exe], root, 60)
            if build != 0:
                raise ValueError(f"failed to compile public C++ examples: {error[-500:]}")
            code, stdout, stderr, _ = run([exe], root, 5)
    return parse_observations(cases, code, stdout, stderr, arm)


def parse_observations(cases, code, stdout, stderr, arm):
    failed_exit = 101 if arm == "rust" else 1
    matches = re.findall(r"public_example (\d+) (\w+::\w+) (-?\d+) (-?\d+)\s*$", stdout, re.MULTILINE)
    actual = [None] * len(cases)
    for index, path, got, want in matches:
        i = int(index)
        if not 0 <= i < len(cases) or actual[i] is not None:
            raise ValueError("unexpected or duplicate example")
        module, name, _, expected = cases[i]
        if path != f"{module}::{name}" or int(want) != expected:
            raise ValueError("test label or expected value changed")
        actual[i] = int(got)
    if None in actual or code != (0 if actual == [c[-1] for c in cases] else failed_exit):
        raise ValueError(f"incomplete test observations or unexpected status {code}: {stderr[-500:]}")
    return actual


def handoffs(report):
    data = report.read_bytes()
    if hashlib.sha256(data).hexdigest() != ORIGIN_SHA256:
        raise ValueError("source report differs from the registered cohort")
    header, *rows = map(json.loads, data.splitlines())
    config = header["config"]
    result = summarize(config, rows)
    if ((config.get("scenario"), config["callers"], config["unrelated"]) != ("public", 200, 200)
            or config["environment"]["commit"] != "24beab72565009be3b099db4fe5669f7e26a8adc"
            or any(r["completed"] != 5 for r in result["summary"].values())):
        raise ValueError("expected the registered verified-migration source cohort")
    return {(r["repetition"], r["arm"]): r for r in rows if r["phase"] == "recovery"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    binary = args.binary.resolve()
    cases = examples(200, 200)
    print(json.dumps({"binary_sha256": hashlib.sha256(binary.read_bytes()).hexdigest(),
                      "report_sha256": hashlib.sha256(ORIGIN.read_bytes()).hexdigest(), "examples": cases}))
    for (repeat, arm), row in handoffs(ORIGIN).items():
        for stage, field in (("migration", "handoff_sha256"), ("fault", "input_sha256"), ("recovery", "output_sha256")):
            with tempfile.TemporaryDirectory() as tmp:
                project = Path(tmp).resolve()
                restore(SOURCE_DIR, row[field], project)
                before = sources(project, arm)
                ids = install(arm, project, binary, cases)
                after = sources(project, arm)
                expected = [wrap(inputs[0] - 3) if stage == "fault" and name == "fee" else want
                            for _, name, inputs, want in cases]
                actual = observe(arm, project, binary, cases, ids)
                if actual != expected:
                    raise ValueError(f"{arm} {stage} {repeat} differs from expected behavior")
                print(json.dumps({"repetition": repeat, "arm": arm, "stage": stage, "source_sha256": row[field],
                                  "with_examples_sha256": digest(after), "actual": actual,
                                  "added_bytes": sum(map(len, after.values())) - sum(map(len, before.values()))}),
                      flush=True)


if __name__ == "__main__":
    main()
