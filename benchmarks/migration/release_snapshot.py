"""Check that approvals, evidence, and preflight agree on one saved candidate."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from platform import machine, system
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.migration.concurrent_git import git
from benchmarks.migration.migration_transport import rpc_request, tool_body
from benchmarks.migration.release_analysis import seed


def content_hash(data):
    return sha256(data).hexdigest()


def graph_hash(data):
    # Both examples use the JSON snapshot without shared byte fixtures.
    document = json.loads(data)
    assert document["format"] == 1
    return content_hash(json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode())


def release(binary, project, policy, args):
    start = perf_counter()
    result = subprocess.run([binary, "mcp", project], cwd=project.parent, capture_output=True, check=True,
                            input=rpc_request("deliver", args), timeout=60,
                            env={**os.environ, "MIZUME_RELEASE_POLICY": str(policy)})
    elapsed = perf_counter() - start
    _, response = map(json.loads, result.stdout.splitlines())
    if response["result"].get("isError"):
        raise ValueError((str(binary), args, response["result"]["content"]))
    body = tool_body(response["result"])
    fingerprints = body["baseline_evidence"]
    observed_binary = fingerprints["compiler"].pop("mizume_sha256")
    assert observed_binary == content_hash(binary.read_bytes())
    body["artifact"]["output"] = args["output"]
    copy_count = sum(line == "MIZUME_SAVED_GRAPH" for line in result.stderr.decode().splitlines())
    return body, copy_count or None, round(elapsed, 6)


def compare(binaries, functions, repeats, root, track_ids):
    base = root / ("tracked" if track_ids else "untracked")
    scenarios, project_name = seed(binaries[0], base, "dylib", functions)
    request, _ = scenarios["approved"]
    if track_ids:
        subprocess.run([binaries[0], "track-ids", base / project_name],
                       check=True, capture_output=True, timeout=40)
        git(base, "add", project_name)
        git(base, "commit", "--quiet", "-m", "Track allocations in the approved baseline")
    pinned = git(base, "rev-parse", "HEAD").stdout.strip()
    policy = dict(format=1, artifact="dylib", preserve_from=pinned)
    baseline_graph = (base / project_name).read_bytes()
    args = dict(request, preserve_from=pinned, revision=json.loads(baseline_graph)["revision"],
                export_library_evidence=True)
    expected = None
    trials = []
    for index in range(repeats):
        observations = [None, None]
        for arm in (index % 2, 1 - index % 2):
            folder = root / f"{base.name}-{index}-{arm}"
            shutil.copytree(base, folder)
            graph, approval = folder / project_name, folder / "policy.json"
            approval.write_text(json.dumps(policy))
            preview, preview_copies, preview_time = release(binaries[arm], graph, approval, dict(args, dry_run=True))
            assert graph.read_bytes() == baseline_graph and not (folder / args["output"]).exists()
            verification = preview["preflight_sha256"]
            final, final_copies, final_time = release(
                binaries[arm], graph, approval, dict(args, expected_preflight_sha256=verification)
            )
            artifact = content_hash((folder / args["output"]).read_bytes())
            candidate = graph_hash(graph.read_bytes())
            assert final["revision"] == preview["candidate_revision"] == args["revision"] + 1
            assert preview["baseline_evidence"] == final["baseline_evidence"]
            assert preview["baseline_evidence"]["graph_sha256"] == candidate
            assert preview["baseline_evidence"]["library"]["sha256"] == artifact
            assert verification == final["preflight_sha256"]
            digest = content_hash(b"mizume-release-preflight-v1\n" + "".join((
                graph_hash(baseline_graph), candidate, content_hash(approval.read_bytes()), artifact,
            )).encode())
            assert digest == verification
            actual = (preview, final, graph.read_bytes(), artifact)
            if expected is not None and expected != actual:
                raise ValueError("reused graph changed preflight, approval, publication, or result")
            expected = actual
            observations[arm] = dict(preflight_copies=preview_copies, release_copies=final_copies,
                                     preflight_seconds=preview_time, release_seconds=final_time)
            shutil.rmtree(folder)
        trials.append(observations)
    return dict(track_ids=track_ids, functions=functions, graph_sha256=graph_hash(expected[2]),
                artifact_sha256=expected[3], preflight_sha256=expected[0]["preflight_sha256"], trials=trials)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binaries", type=Path, nargs=2)
    parser.add_argument("--functions", type=int, default=2_000)
    parser.add_argument("--repetitions", type=int, default=3)
    args = parser.parse_args()
    if args.functions < 1 or args.repetitions < 1:
        parser.error("functions and repetitions must be positive")
    binaries = [binary.resolve() for binary in args.binaries]
    with TemporaryDirectory() as folder:
        rows = [compare(binaries, args.functions, args.repetitions, Path(folder), tracked)
                for tracked in (False, True)]
    print(json.dumps(dict(host=f"{system()} {machine()}",
                          binaries_sha256=[content_hash(binary.read_bytes()) for binary in binaries],
                          cases=rows), indent=2))


if __name__ == "__main__":
    main()
