"""Approve the already verified Paeth release in one live MCP connection."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import product
import json
import os
from pathlib import Path
import platform
from shlex import quote
from shutil import copytree, which
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory

from benchmarks.compatibility.png.png_paeth_holes import seed
from benchmarks.compatibility.png.png_paeth_recovery_controls import full_domain
from benchmarks.compatibility.png.png_paeth_selection import VALUES, c_export, decode_predictor, reference
from benchmarks.migration.retained_preflight import approved, confirmation, digest, normalize, project
from benchmarks.native.native_format import library_name
from benchmarks.native.native_process import solver_tracker
from benchmarks.compatibility.qoi.qoi_record_proof import checked
from benchmarks.recovery.history_recovery_trials import git


def fixture(root, binary):
    root.mkdir()
    graph = root / "program.spg.json"
    request, holes, _ = seed(binary, graph, max_value=1)
    report = checked(binary, graph, "apply", request)
    completion = report["completed_integer_holes"]
    requirement = completion["requirement"]
    assert report["verified_postconditions"] == [requirement]
    git(root, "add", graph.name)
    git(root, "commit", "-qm", "Pin the proven Paeth result and direct sample")
    commit = git(root, "rev-parse", "HEAD").decode().strip()
    proposal = dict(revision=report["revision"], artifact="dylib", output=library_name("retained_paeth"),
                    edits=[dict(op="insert", node=dict(kind="requirement", statement="Use the Paeth tie order",
                                                       targets=[completion["function"]]))])
    return graph, commit, proposal, holes, requirement


def trial(root, binary, source, plan, proposal, requirement, retained, tracker, solver, observations):
    copytree(source.parent, root)
    graph = root / source.name
    original = graph.read_bytes()
    output = root / proposal["output"]
    policy = approved(root, artifact="dylib", plan_from=plan)
    solver_log = root / "solver.log"
    with project(binary, graph, policy, MIZUME_Z3=str(tracker), MIZUME_SOLVER_BINARY=solver,
                 MIZUME_SOLVER_LOG=str(solver_log)) as call:
        request = dict(proposal, dry_run=True)
        if retained:
            request["retain_preflight"] = True
        preview, preview_ms = call(request)
        assert preview.pop("retained_preflight", False) == retained
        assert not output.exists() and graph.read_bytes() == original
        assert preview["verified_postconditions"] == [requirement]
        assert preview["planned_requirements"]["satisfied"] == 2
        preview_launches = len(solver_log.read_text().splitlines())
        request = (confirmation(preview) if retained else
                   dict(proposal, expected_preflight_sha256=preview["preflight_sha256"]))
        released, approval_ms = call(request)
    assert released["verified_postconditions"] == [requirement]
    assert released["revision"] == proposal["revision"] + 1
    assert released["artifact"]["status"] == "published"
    assert released["artifact"]["sha256"] == preview["artifact"]["sha256"] == digest(output)
    calls = len(solver_log.read_text().splitlines())
    assert preview_launches > 0 and (calls == preview_launches if retained else calls > preview_launches)
    actual = c_export(output)
    exhaustive, expected = observations
    assert all(actual(*inputs) == result for inputs, result in expected.items())
    assert exhaustive(actual) == 0
    item = dict(preview_ms=preview_ms, approval_ms=approval_ms, preview_launches=preview_launches,
                approval_launches=calls-preview_launches)
    return item, (normalize(preview, digest(binary)), normalize(released, digest(binary)), graph.read_bytes())


def refusal_controls(root, binary, source, plan, proposal, holes, solver):
    copytree(source.parent, root)
    graph = root / source.name
    policy = approved(root, artifact="dylib", plan_from=plan)
    original = graph.read_bytes()
    output = root / proposal["output"]
    denied = root / "deny-solver"
    wrapper = root / "z3"
    wrapper.write_text(f"#!/bin/sh\nif test -f {quote(str(denied))}; then exit 43; fi\n"
                       f"exec {quote(solver)} \"$@\"\n")
    wrapper.chmod(0o700)
    with project(binary, graph, policy, MIZUME_Z3=str(wrapper)) as call:
        attempt = dict(proposal, dry_run=True, retain_preflight=True)
        regress = [dict(op="replace", id=hole, node=dict(kind="i32", value=0)) for hole in holes]
        call(dict(attempt, edits=regress), code="postcondition_failed")
        assert graph.read_bytes() == original and not output.exists()
        preview, _ = call(attempt)
        denied.touch()
        replay = dict(proposal, expected_preflight_sha256=preview["preflight_sha256"])
        call(replay, code="postcondition_unresolved")
        assert graph.read_bytes() == original and not output.exists()
        release, _ = call(confirmation(preview))
        assert release["artifact"]["sha256"] == preview["artifact"]["sha256"] == digest(output)
    graph.write_bytes(original)
    output.unlink()
    receipt = root / "proofs.json"
    receipt.write_bytes(check_output([binary, "record-proofs", graph],
                                    env={**os.environ, "MIZUME_Z3": solver}, timeout=30))
    with project(binary, graph, policy, MIZUME_Z3=solver, MIZUME_APPROVED_PROOF_RECEIPT=str(receipt),
                 MIZUME_APPROVED_PROOF_RECEIPT_SHA256=digest(receipt)) as call:
        call(dict(proposal, dry_run=True, retain_preflight=True), code="preflight_retention_unavailable")
        call(dict(proposal, dry_run=True))
    assert graph.read_bytes() == original and not output.exists()
    return dict(regression_refused=True, replay_refused_without_solver=True,
                held_bytes_published_without_solver=True, external_proof_receipt_retention_refused=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--repetitions", type=int, default=5)
    args = parser.parse_args()
    solver = os.environ.get("MIZUME_Z3") or which("z3")
    if not solver or args.repetitions < 1:
        parser.error("provide Z3 and a positive repetition count")
    solver = str(Path(solver).resolve())
    binaries = [args.baseline.resolve(), args.candidate.resolve()]
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        source, plan, proposal, holes, requirement = fixture(root / "seed", binaries[0])
        decoder, libpng = reference(root)
        expected = {inputs: decode_predictor(decoder, *inputs) for inputs in product(VALUES, repeat=3)}
        observations = (full_domain(root), expected)
        tracker = solver_tracker(root)
        rows = [[], []]
        exact = None
        for index in range(args.repetitions):
            for arm in (index % 2, 1 - index % 2):
                timing, receipts = trial(root / f"run-{index}-{arm}", binaries[arm], source, plan, proposal,
                                         requirement, bool(arm), tracker, solver, observations)
                exact = exact or receipts
                assert receipts == exact
                rows[arm].append(timing)
        controls = refusal_controls(root / "controls", binaries[1], source, plan, proposal, holes, solver)
    result = dict(host=platform.platform(), binaries_sha256=list(map(digest, binaries)), libpng=libpng,
                  solver=check_output([solver, "-version"], text=True, timeout=5).strip(),
                  clang=check_output(["clang", "--version"], text=True, timeout=5).splitlines()[0],
                  proof_requirements=[requirement], plan_checks=2, png_checks=len(expected), exhaustive=256**3,
                  trials=rows, medians=[{key: median(row[key] for row in arm) for key in arm[0]} for arm in rows],
                  identical_receipts=True, artifact_sha256=exact[1]["artifact"]["sha256"],
                  snapshot_sha256=sha256(exact[2]).hexdigest(), controls=controls)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
