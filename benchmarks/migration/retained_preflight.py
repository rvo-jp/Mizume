"""Measure approval of an already verified executable in one MCP connection."""
from argparse import ArgumentParser, Namespace
from contextlib import contextmanager
from ctypes import CDLL
from hashlib import sha256
import json
import os
from pathlib import Path
from platform import machine, system
import shutil
from select import select
import shlex
from subprocess import PIPE, Popen, check_output, run
from tempfile import TemporaryDirectory, TemporaryFile
from time import perf_counter_ns

from benchmarks.migration.api_migration import GraphEdits
from benchmarks.migration.concurrent_git import git
from benchmarks.migration.migration_transport import compact, rpc_requests
from benchmarks.migration.release_analysis import seed
from benchmarks.migration.test_release_probe import initialized_executable


def require(response, code=None):
    body = json.loads(response["content"][0]["text"])
    if code is None:
        assert not response["isError"], body
    else:
        assert response["isError"] and body["diagnostics"][0]["code"] == code, body
    return body


@contextmanager
def project(binary, graph, policy, **environment):
    with TemporaryFile() as errors, Popen(
        [binary, "mcp", graph], cwd=graph.parent, stdin=PIPE, stdout=PIPE, stderr=errors,
        env={**os.environ, "MIZUME_RELEASE_POLICY": str(policy), **environment}, bufsize=0,
    ) as connection:
        def receive(identifier):
            if not select([connection.stdout], [], [], 30)[0]:
                raise TimeoutError("MCP reply timed out")
            reply = json.loads(connection.stdout.readline())
            assert reply["id"] == identifier
            return reply["result"]

        connection.stdin.write(rpc_requests([]))
        receive(1)
        identifier = 1

        def call(arguments, *, tool="deliver", code=None):
            nonlocal identifier
            identifier += 1
            request = dict(jsonrpc="2.0", id=identifier, method="tools/call",
                           params=dict(name=tool, arguments=arguments))
            start = perf_counter_ns()
            connection.stdin.write((compact(request) + "\n").encode())
            result = receive(identifier)
            elapsed = (perf_counter_ns() - start) / 1e6
            return require(result, code), elapsed
        try:
            yield call
        finally:
            connection.stdin.close()
            status = connection.wait(timeout=15)
            if status:
                errors.seek(0)
                raise ValueError(errors.read(400).decode())


def confirmation(preview):
    return {"publish_preflight_sha256": preview["preflight_sha256"]}


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def approved(root, *, artifact="executable", **approvals):
    policy = root / "policy.json"
    fields = dict(format=1, artifact=artifact)
    if artifact == "executable":
        fields["max_fold_buffer_bytes"] = 65536
    fields.update(approvals)
    policy.write_text(json.dumps(fields))
    return policy


def normalize(receipt, mizume_sha256):
    receipt["artifact"]["output"] = Path(receipt["artifact"]["output"]).name
    if "baseline_evidence" in receipt:
        compiler = receipt["baseline_evidence"]["compiler"]
        assert compiler.pop("mizume_sha256") == mizume_sha256
    return receipt


def pinned_proposal(binary, graph, baseline):
    original = graph.read_bytes()
    initial = json.loads(original)
    function = initial["entry"]
    if function is None:
        (target, function), = [(int(key), node["function"]) for key, node in initial["nodes"].items()
                               if node["kind"] == "c_export"]
        case = dict(targets=[target], expected_result=7)
    else:
        case = dict(targets=[function], exit_code=7)
    result = initial["nodes"][str(function)]["result"]
    additions = GraphEdits(initial["revision"], initial["next_id"])
    statement = ("Keep the approved exit result after updating the computation"
                 if "exit_code" in case else "Keep the approved C return value after updating the computation")
    additions.node("requirement", statement=statement, retained=True, **case)
    additions.commit(binary, graph)
    git(graph.parent, "add", graph.name)
    git(graph.parent, "commit", "-qm", "Approve the second executable condition")
    plan = git(graph.parent, "rev-parse", "HEAD").stdout.strip()
    graph.write_bytes(original)
    left, right = additions.integer(3), additions.integer(4)
    additions.requests.append(dict(op="replace", id=result,
                                   node=dict(kind="binary", op="add", left=left, right=right)))
    return dict(preserve_from=baseline, plan_from=plan), additions.requests[1:]


def timings(root, binaries, functions, edits, repeats, *, pinned, artifact):
    compiler_hashes = list(map(digest, binaries))
    fixture = root / "seed"
    conditions, filename = seed(binaries[0], fixture, artifact, functions)
    original = (fixture / filename).read_bytes()
    nodes = json.loads(original)["nodes"]
    targets = [int(node["result"]) for node in nodes.values()
               if node["kind"] == "function" and node["name"].startswith("unrelated_")]
    proposal = dict(conditions["publish"][0], receipt="summary", edits=[
        dict(op="replace", id=target, node=dict(kind="i32", value=-1)) for target in targets[-edits:]
    ])
    approvals = {}
    if pinned:
        baseline = conditions["approved"][0]["preserve_from"]
        approvals, additions = pinned_proposal(binaries[0], fixture / filename, baseline)
        proposal["edits"].extend(additions)
    if artifact == "dylib":
        proposal["export_library_evidence"] = True
    metrics = []
    for index in range(repeats):
        checks, arms = [None, None], [None, None]
        for arm in (index % 2, 1 - index % 2):
            destination = root / f"run-{index}-{arm}"
            if pinned:
                shutil.copytree(fixture, destination)
            else:
                destination.mkdir()
            graph = destination / filename
            graph.write_bytes(original)
            policy = approved(destination, artifact=artifact, **approvals)
            with project(binaries[arm], graph, policy) as call:
                preview_request = dict(proposal, dry_run=True)
                if arm:
                    preview_request["retain_preflight"] = True
                preview, preview_ms = call(preview_request)
                assert preview["artifact"]["status"] == "verified" and graph.read_bytes() == original
                assert preview.pop("retained_preflight", False) == bool(arm)
                if pinned:
                    preservation, planned = preview["preservation"], preview["planned_requirements"]
                    assert preservation["base_commit"] == approvals["preserve_from"]
                    assert preservation["checks"]["baseline_comparison"]["passes_in_both"] == 1
                    assert planned["plan_commit"] == approvals["plan_from"] and planned["satisfied"] == 2
                request = (confirmation(preview) if arm else
                           dict(proposal, expected_preflight_sha256=preview["preflight_sha256"]))
                report, publish_ms = call(request)
            binary = destination / proposal["output"]
            assert report["artifact"]["status"] == "published" and report["revision"] == 2
            assert report["artifact"]["sha256"] == preview["artifact"]["sha256"] == digest(binary)
            if artifact == "dylib":
                assert CDLL(str(binary)).result() == 7
                assert report["baseline_evidence"] == preview["baseline_evidence"]
            else:
                assert run([binary], timeout=5, capture_output=True).returncode == 7
            checks[arm] = (normalize(preview, compiler_hashes[arm]), normalize(report, compiler_hashes[arm]),
                           graph.read_bytes(), digest(binary))
            arms[arm] = dict(preview_ms=preview_ms, approval_ms=publish_ms,
                             approval_bytes=len(compact(request).encode()))
            shutil.rmtree(destination)
        assert checks[0] == checks[1]
        metrics.append(arms)
    return metrics, approvals


def refusal_controls(root, binary):
    root.mkdir()
    graph = initialized_executable(binary, root)
    run([binary, "track-ids", graph], check=True, capture_output=True, timeout=15)
    before = graph.read_bytes()
    data = json.loads(before)
    policy = approved(root)
    original_policy = policy.read_bytes()
    path = root / "approved-result"
    sentinel = root / "deny-compiler"
    compiler_dir = root / "toolchain"
    compiler_dir.mkdir()
    actual_clang = shutil.which("clang")
    assert actual_clang is not None
    wrapper = compiler_dir / "clang"
    wrapper.write_text("#!/bin/sh\nif test -f " + shlex.quote(str(sentinel))
                       + "; then exit 43; fi\nexec " + shlex.quote(actual_clang) + ' "$@"\n')
    wrapper.chmod(0o755)
    proposal = dict(revision=data["revision"], output=path.name, edits=[dict(
        op="insert", node=dict(kind="requirement", statement="Keep the exact inspected allocation",
                               targets=[data["entry"]]))])
    with project(binary, graph, policy, PATH=str(compiler_dir) + os.pathsep + os.environ["PATH"]) as call:
        preview, _ = call(dict(proposal, dry_run=True, retain_preflight=True))
        assert preview["retained_preflight"] and preview["preflight_allocation_nonce"]
        request = confirmation(preview)
        call({"publish_preflight_sha256": "0" * 64}, code="preflight_not_retained")
        policy.write_bytes(original_policy + b"\n")
        call(request, code="release_policy_changed")
        policy.write_bytes(original_policy)
        path.write_bytes(b"reserved")
        call(request, code="output_exists")
        assert path.read_bytes() == b"reserved"
        path.unlink()
        stage, = root.glob("*/program")
        executable = stage.read_bytes()
        stage.write_bytes(executable + b"changed after verification")
        call(request, code="release_preflight_changed")
        assert graph.read_bytes() == before and not path.exists()
        stage.write_bytes(executable)
        call(dict(revision=data["revision"], draft="keep", edits=[dict(op="remove", id=99999)]),
             tool="apply", code="missing_node")
        call(request, code="transaction_active")
        call(dict(revision=data["revision"], draft="discard", edits=[]), tool="apply")
        sentinel.touch()
        replay = dict(proposal, expected_preflight_sha256=preview["preflight_sha256"],
                      preflight_allocation_nonce=preview["preflight_allocation_nonce"])
        compiler_error, _ = call(replay, code="backend_failed")
        assert compiler_error["diagnostics"]
        assert graph.read_bytes() == before and not path.exists()
        receipt, _ = call(request)
        assert receipt["artifact"]["status"] == "published"
        assert receipt["preflight_sha256"] == preview["preflight_sha256"]
        assert receipt["artifact"]["sha256"] == digest(path) == preview["artifact"]["sha256"]
        assert run([path], timeout=5, capture_output=True).returncode == 17
        assert graph.read_bytes() != before and json.loads(graph.read_bytes())["tracked_ids"]["origins"]
        call(request, code="preflight_not_retained")
    final = graph.read_bytes()
    sentinel.unlink()
    next_proposal = dict(proposal, revision=data["revision"] + 1, output="next-result")
    with project(binary, graph, policy) as call:
        held, _ = call(dict(next_proposal, dry_run=True, retain_preflight=True))
    assert not list(root.glob("*/program"))
    with project(binary, graph, policy) as call:
        call(confirmation(held), code="preflight_not_retained")
        prepared, _ = call(dict(next_proposal, dry_run=True, retain_preflight=True))
        switched = json.loads(final)
        requirement = next(node for node in switched["nodes"].values() if node["kind"] == "requirement")
        requirement["statement"] += " on another branch"
        alternate = json.dumps(switched).encode()
        graph.write_bytes(alternate)
        call(confirmation(prepared), code="saved_snapshot_changed")
        assert graph.read_bytes() == alternate and not (root / next_proposal["output"]).exists()
    return dict(wrong_digest_refused=True, policy_change_refused=True, occupied_path_preserved=True,
                altered_artifact_refused=True, held_draft_preserved=True,
                rebuild_failed_with_compiler_disabled=True, retained_publication_passed=True,
                exact_tracked_allocation_retained=True, consumed_only_once=True,
                reconnect_discards_preflight=True, same_revision_change_refused=True)


def agent_smoke(binary, codex):
    from benchmarks.agents.compare import agent_run, codex_metrics
    from benchmarks.migration.api_migration import COMPARISON_MODEL

    args = Namespace(codex=codex, binary=binary, model=COMPARISON_MODEL, seconds=75, token_budget=100_000)
    with TemporaryDirectory() as folder:
        root = Path(folder).resolve()
        graph = root / "solution.spg.json"
        initialized_executable(binary, root).rename(graph)
        expected = json.loads(graph.read_bytes())
        edit = dict(op="insert", node=dict(kind="requirement", targets=[expected["entry"]],
                                          statement="Record the release intent"))
        prepare = dict(revision=1, output="verified", edits=[edit], dry_run=True, retain_preflight=True)
        prompt = (
            "Use only the connected Mizume deliver tool. Perform two tool calls. "
            f"First send these exact arguments: {compact(prepare)}. "
            "If its response reports retained_preflight true, send a second deliver with only "
            '{"publish_preflight_sha256": "the returned preflight_sha256"}. '
            "After the output is published, reply exactly PUBLISHED."
        )
        trial = agent_run(args, "mizume", root, prompt, file_cli=True, mcp_env={
            "MIZUME_RELEASE_POLICY":str(approved(root)), "MIZUME_NATIVE_TIMEOUT_MS":"8000",
        })
        metrics = codex_metrics(trial, args.token_budget)
        expected["revision"] = 2
        expected["nodes"][str(expected["next_id"])] = dict(edit["node"], exit_code=None)
        expected["next_id"] += 1
        exact_graph = json.loads(graph.read_bytes()) == expected
        executable = root / prepare["output"]
        native = executable.is_file() and run([executable], timeout=5, capture_output=True).returncode == 17
        if not exact_graph or not native or metrics["failure"] or metrics["mizume_calls"] != 2:
            raise ValueError(dict(exact_graph=exact_graph, native_match=native, metrics=metrics))
    keys = ("tool_calls", "mizume_calls", "input_tokens", "output_tokens",
            "cached_input_tokens", "observed_only_mizume_tools", "mizume_trace")
    return dict(model=args.model, codex=check_output([codex, "--version"],text=True).strip(),
                binary_sha256=digest(binary), exact_graph=exact_graph, native_match=native,
                seconds=trial[3], **{key:metrics[key] for key in keys})


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--functions", type=int, default=10_000)
    parser.add_argument("--edits", type=int, default=200)
    parser.add_argument("--repetitions", type=int, default=5)
    parser.add_argument("--pinned", action="store_true",
                        help="Replay one affected baseline example and retain two checks from another Git commit.")
    parser.add_argument("--artifact", choices=("executable", "dylib"), default="executable")
    parser.add_argument("--codex", help="Also exercise retained publication through this Codex CLI.")
    args = parser.parse_args()
    edit_limit = 252 if args.pinned else 256
    if not 1 <= args.edits <= min(edit_limit, args.functions) or args.repetitions < 1:
        parser.error(f"provide 1 to {edit_limit} edits, sufficient functions, and positive repetitions")
    if args.artifact == "dylib" and not args.pinned:
        parser.error("a shared library needs the pinned baseline and plan")
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        binaries = [args.baseline.resolve(), args.candidate.resolve()]
        trials, approvals = timings(root, binaries, args.functions, args.edits, args.repetitions,
                                    pinned=args.pinned, artifact=args.artifact)
        controls = refusal_controls(root / "controls", binaries[1])
    result = dict(host=f"{system()} {machine()}", functions=args.functions, edits=args.edits,
                  binaries_sha256=list(map(digest, binaries)), trials=trials, controls=controls)
    if approvals:
        result["pinned_approvals"] = approvals
    if args.artifact == "dylib":
        result["artifact"] = args.artifact
    if args.codex:
        result["agent"] = agent_smoke(binaries[1], args.codex)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
