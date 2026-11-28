"""Compare fold publication when the approved solver is suspended mid-proof."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
from subprocess import check_output, run
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zlib import crc32

from benchmarks.file_folds.file_fold_schedule import file_checksum
from benchmarks.support import GraphEdits, call, git


SOLVER_SHIM = """#!/usr/bin/env python3
from pathlib import Path
from signal import SIGCONT, SIGSTOP
from subprocess import PIPE, Popen
import json
import os
import sys
import time

folder = Path(__file__).parent
arguments = sys.argv[1:]
with Popen([os.environ["MIZUME_TEST_Z3"], *arguments], stdout=PIPE) as child:
    suspended = False
    if (folder / "suspend").exists():
        time.sleep(float(os.environ.get("MIZUME_TEST_Z3_BEFORE_PAUSE", "0.08")))
        if child.poll() is None:
            child.send_signal(SIGSTOP)
            try:
                time.sleep(float(os.environ.get("MIZUME_TEST_Z3_PAUSE", "1.1")))
            finally:
                child.send_signal(SIGCONT)
            suspended = True
    output, _ = child.communicate()
with (folder / "solver.jsonl").open("a") as log:
    print(json.dumps(dict(limit=arguments[1], suspended=suspended,
                          answer=output.decode().splitlines()[0])), file=log)
sys.stdout.buffer.write(output)
sys.exit(child.returncode)
"""


def write_solver_shim(folder):
    solver = folder / "z3"
    solver.write_text(SOLVER_SHIM)
    solver.chmod(0o700)
    return solver


def prepare(binary, folder):
    folder.mkdir()
    graph = folder / "fold.spg.json"
    edit = GraphEdits()
    nodes = file_checksum(edit, [3])
    edit.node("requirement", statement="Compute CRC32 for a retained input", retained=True,
              targets=[nodes["entry"]], inputs=["in", "out"], exit_code=0,
              files=dict(setup={"in": "abc"}, expect=dict(out=str(crc32(b"abc")))))
    edit.commit(binary, graph)
    git(folder, "init", "--quiet")
    git(folder, "add", graph.name)
    git(folder, "commit", "--quiet", "-m", "Approve equivalent byte updates")
    policy = folder / "approved.json"
    baseline = git(folder, "rev-parse", "HEAD").stdout.strip()
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=baseline,
                                      fold_lookup_budget_bytes=1028)))
    return graph, policy, write_solver_shim(folder)


def measure(binary, solver, folder, expected):
    graph, policy, wrapper = prepare(binary, folder)
    unchanged = graph.read_bytes()
    destination = folder / "result"
    request = dict(revision=1, edits=[], output=destination.name)

    with patch.dict(os.environ, {
        "MIZUME_RELEASE_POLICY": str(policy),
        "MIZUME_Z3": str(wrapper),
        "MIZUME_TEST_Z3": str(solver),
    }):
        response, preview = call(binary, graph, "deliver", dict(request, dry_run=True))
        if response["isError"] or preview["fold_lookup"]["proved_updates"] != 1:
            raise ValueError(preview)
        (folder / "suspend").touch()
        response, release = call(binary, graph, "deliver",
                                 dict(request, expected_preflight_sha256=preview["preflight_sha256"]))
    observations = [json.loads(line) for line in (folder / "solver.jsonl").read_text().splitlines()]
    if (len(observations) != 2 or observations[0]["answer"] != "unsat"
            or not observations[1]["suspended"] or graph.read_bytes() != unchanged):
        raise ValueError(observations)
    checks = 0
    if expected == "published":
        if response["isError"] or release["artifact"]["status"] != "published":
            raise ValueError(release)
        digest = sha256(destination.read_bytes()).hexdigest()
        if not digest == preview["artifact"]["sha256"] == release["artifact"]["sha256"]:
            raise ValueError("publication did not use the approved bytes")
        for data in (b"", b"123456789", bytes(range(256)) * 4):
            incoming, outgoing = folder / "input", folder / "output"
            incoming.write_bytes(data)
            run([destination, incoming, outgoing], capture_output=True, check=True, timeout=8)
            if int(outgoing.read_text()) & 0xffffffff != crc32(data):
                raise ValueError("CRC32 differed from the independent calculation")
            checks += 1
    else:
        if not response["isError"] or destination.exists():
            raise ValueError(release)
        diagnostics, = release["diagnostics"]
        if diagnostics["code"] != expected:
            raise ValueError(release)
    return dict(outcome=expected, preview_artifact_sha256=preview["artifact"]["sha256"],
                solver_observations=observations, native_checks=checks)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2, help="baseline then candidate")
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("--repetitions must be positive")
    binaries = [path.resolve() for path in args.binaries]
    solver = args.z3.resolve()
    with TemporaryDirectory() as temp:
        root = Path(temp)
        trials = []
        for index in range(args.repetitions):
            outcomes = [
                measure(binary, solver, root / f"{index}-{arm}", expected)
                for arm, (binary, expected) in enumerate(zip(
                    binaries, ("release_preflight_changed", "published"), strict=True
                ))
            ]
            if outcomes[0]["preview_artifact_sha256"] != outcomes[1]["preview_artifact_sha256"]:
                raise ValueError("the initial proof selected different artifacts")
            trials.append(dict(before=outcomes[0], after=outcomes[1]))
    print(json.dumps(dict(host=f"{system()} {machine()}",
                          z3=check_output([solver, "-version"], text=True).strip(),
                          binaries_sha256=[sha256(path.read_bytes()).hexdigest() for path in binaries],
                          trials=trials), indent=2))


if __name__ == "__main__":
    main()
