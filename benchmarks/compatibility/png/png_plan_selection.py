"""Compare separate Paeth preflights with selection under the same approved plan."""
from argparse import ArgumentParser
from itertools import product
import json
from pathlib import Path
from shutil import copytree
from time import monotonic
from statistics import median
from tempfile import TemporaryDirectory

from benchmarks.compatibility.png.png_paeth_holes import seed
from benchmarks.compatibility.png.png_paeth_recovery_controls import CPP, RUST, build, full_domain
from benchmarks.compatibility.png.png_paeth_selection import VALUES, c_export, decode_predictor, reference
from benchmarks.migration.retained_preflight import approved, confirmation, digest, project
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.support import call, commit, compact


def fixture(root, binary, filename="program.spg.json"):
    root.mkdir()
    graph = root / filename
    request, holes, _ = seed(binary, graph, max_value=1)
    specification, = request["edits"]
    edits = [dict(op="replace", id=node, node=dict(kind="i32", value=1)) for node in holes]
    edits.append(dict(op="insert", node=dict(kind="requirement", retained=True,
        statement="Keep the approved Paeth predictor result", targets=[specification["function"]],
        postcondition=dict(commit=specification["reference_commit"],
                           predicate=specification["predicate"]))))
    reply, receipt = call(binary, graph, "apply", dict(revision=request["revision"], edits=edits))
    if reply["isError"]:
        raise ValueError(receipt)
    plan = commit(root, "Approve the Paeth predictor result and native example")
    requirement, = [item["id"] for item in receipt["inserted"]]
    proposal = dict(revision=receipt["revision"], artifact="dylib",
                    output=library_name("retained_paeth"), edits=[])
    return graph, plan, proposal, holes, requirement


def conventional_trials(root, exhaustive, expected):
    controls = {
        "cpp": (CPP, "cpp", ["clang++", "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS]),
        "rust": (RUST, "rs", ["rustc", "--edition=2024", "--crate-type=cdylib", "-O"]),
    }
    results = {}
    for name, (source, extension, compiler) in controls.items():
        start = monotonic()
        observations = {}
        for candidate in ("broken_ties", "approved_ties"):
            text = source
            if candidate == "broken_ties":
                text = source.replace("b < c || b == c", "b < c").replace(" <= ", " < ")
                assert text != source
            program = (root / candidate).with_suffix(f".{extension}")
            program.write_text(text)
            actual = build(program, f"{name}_{candidate}", compiler)
            failures = exhaustive(actual)
            observations[candidate] = dict(exhaustive_checks=256**3, failures=failures)
            assert (failures == 0) == (candidate == "approved_ties")
            if candidate == "approved_ties":
                assert all(actual(*inputs) == value for inputs, value in expected.items())
                observations[candidate]["libpng_checks"] = len(expected)
        results[name] = dict(seconds=monotonic()-start, candidates=observations)
    return results


def alternatives(base, holes, graph):
    nodes = json.loads(graph.read_bytes())["nodes"]
    correct = [nodes[str(node)]["value"] for node in holes]

    def edits(values):
        return [dict(op="replace", id=node, node=dict(kind="i32", value=value))
                for node, value in zip(holes, values, strict=True)]

    bad = [0] * len(holes)
    if correct == bad:
        raise ValueError("the known tie-order defect matches the approved assignments")
    # The unchanged approval-plan requirements are tested for every proposal.
    candidates = [
        dict(name="broken_ties", edits=edits(bad)),
        dict(name="approved_ties", edits=edits(correct)),
    ]
    return dict(base, edits=[], selection=dict(candidates=candidates))


def trial(root, binary, graph, plan, proposal, requirement, combined):
    copytree(graph.parent, root)
    graph = root / graph.name
    before = graph.read_bytes()
    output = root / proposal["output"]
    policy = approved(root, artifact="dylib", plan_from=plan)
    attempts = []
    with project(binary, graph, policy) as call:
        request = dict(proposal, dry_run=True, retain_preflight=True)
        if combined:
            preview, elapsed = call(request)
            attempts.append((elapsed, len(compact(request)), len(compact(preview))))
            comparison = preview["release_selection"]
            assert comparison["selected"] == "approved_ties"
            rejected, accepted = comparison["candidates"]
            assert rejected["status"] == "rejected" and accepted["status"] == "passed"
            failure, = rejected["diagnostics"]
            assert failure["code"] == "postcondition_failed"
        else:
            choices = request.pop("selection")["candidates"]
            for choice in choices:
                disposition = "postcondition_failed" if choice["name"] == "broken_ties" else None
                arguments = dict(request, edits=choice["edits"])
                observation, elapsed = call(arguments, code=disposition)
                attempts.append((elapsed, len(compact(arguments)), len(compact(observation))))
                if disposition:
                    failure, = observation["diagnostics"]
                else:
                    preview = observation
        assert preview["retained_preflight"] and preview["artifact"]["status"] == "verified"
        assert preview["verified_postconditions"] == [requirement]
        assert preview["planned_requirements"]["satisfied"] == 2
        assert failure["postcondition"]["status"] == "violated" and failure["node"] == requirement
        assert graph.read_bytes() == before and not output.exists()
        published, elapsed = call(confirmation(preview))

    assert published["revision"] == proposal["revision"] + 1
    assert published["artifact"]["status"] == "published"
    assert published["artifact"]["sha256"] == preview["artifact"]["sha256"] == digest(output)
    assert published["verified_postconditions"] == [requirement]
    assert "native_probe" not in preview and "native_probe" not in published
    return dict(preflight_calls=len(attempts), preflight_ms=sum(row[0] for row in attempts),
                preflight_request_bytes=sum(row[1] for row in attempts),
                preflight_reply_bytes=sum(row[2] for row in attempts), confirm_ms=elapsed,
                candidate_status=["rejected", "verified"], condition=failure["postcondition"],
                artifact_sha256=digest(output), snapshot_sha256=digest(graph)), output


def measure(binaries, repeats):
    with TemporaryDirectory(prefix="mizume-plan-selection-") as directory:
        root = Path(directory).resolve()
        graph, plan, base, holes, requirement = fixture(root / "seed", binaries[0])
        proposal = alternatives(base, holes, graph)
        exhaustive = full_domain(root)
        decoder, libpng = reference(root)
        expected = {inputs: decode_predictor(decoder, *inputs) for inputs in product(VALUES, repeat=3)}
        rows = [[], []]
        for repetition in range(repeats):
            for arm in (repetition % 2, 1 - (repetition % 2)):
                result, output = trial(root / f"{repetition}-{arm}", binaries[arm], graph, plan,
                                       proposal, requirement, bool(arm))
                symbol = c_export(output)
                passed = sum(symbol(*inputs) == value for inputs, value in expected.items())
                assert passed == len(expected) and exhaustive(symbol) == 0
                result.update(libpng_checks=passed, exhaustive_checks=256**3)
                rows[arm].append(result)
            for key in ("condition", "artifact_sha256", "snapshot_sha256"):
                assert rows[0][-1][key] == rows[1][-1][key]
        controls = conventional_trials(root, exhaustive, expected)
        return dict(libpng=libpng, plan=plan, conventional_controls=controls, binary_sha256=list(map(digest, binaries)),
                    requirement=requirement, repetitions=repeats, trials=rows,
                    medians=[{key: median(row[key] for row in arm)
                              for key in ("preflight_calls", "preflight_ms", "preflight_request_bytes", "preflight_reply_bytes", "confirm_ms")} for arm in rows])


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    options = parser.parse_args()
    if options.repetitions < 1:
        parser.error("repetitions must be positive")
    binaries = [options.baseline.resolve(), options.candidate.resolve()]
    print(json.dumps(measure(binaries, options.repetitions), indent=2))
