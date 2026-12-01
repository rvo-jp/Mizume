"""Control loss of an edit response across CLI, MCP and later committed edits."""

from argparse import ArgumentParser
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from select import select
from shlex import quote
from shutil import copyfile
from statistics import median
from subprocess import PIPE, Popen, run
from tempfile import TemporaryDirectory
from time import monotonic_ns

from benchmarks.support import GraphEdits


def call(binary, graph, tool, arguments, *, stdout=PIPE):
    return run([binary, "call", graph, tool, "-"], input=json.dumps(arguments).encode(),
               stdout=stdout, stderr=PIPE, timeout=15)


def reply(response, *, status=0, code=None):
    assert response.returncode == status, response
    body = json.loads(response.stdout)
    if code:
        assert body["diagnostics"][0]["code"] == code, body
    return body


def setup(binary, graph, *, shared=False):
    edits = GraphEdits()
    entry = edits.function("entry", [], edits.integer(1))
    edits.requests.append(dict(op="set_entry", entry=entry))
    if shared:
        source = edits.node("parameter", name="data", ty="byte_view")
        value = edits.node("view_byte", view=edits.read(source), index=edits.node("size", value=0))
        first = edits.function("first_byte", [source], value)
        edits.node("module", name="samples", functions=[first], exports=[first])
        edits.node("requirement", statement="Preserve shared bytes", retained=True,
                   targets=[first], inputs=[[23, 255] * 4096], expected_result=23)
    reply(call(binary, graph, "apply", dict(revision=0, edits=edits.requests[1:])))
    return entry


def fingerprint(binary, graph):
    return reply(call(binary, graph, "overview", dict(include_snapshot_sha256=True)))["snapshot_sha256"]


def edit(revision, value, operation_id=None, base=None, *, literal_id=1):
    result = dict(revision=revision, edits=[
        dict(op="replace", id=literal_id, node=dict(kind="i32", value=value))
    ])
    if operation_id is not None:
        result["operation_id"] = operation_id
        if base is not None:
            result["snapshot_sha256"] = base
    return result


def send(process, method, params=None, request_id=None, *, read=True):
    request = dict(jsonrpc="2.0", method=method)
    if params is not None:
        request["params"] = params
    if request_id is not None:
        request["id"] = request_id
    process.stdin.write((json.dumps(request) + "\n").encode())
    process.stdin.flush()
    if request_id is not None and read:
        assert select([process.stdout], [], [], 15)[0]
        message = json.loads(process.stdout.readline())
        assert message["id"] == request_id, message
        return message["result"]


@contextmanager
def mcp(binary, graph):
    with Popen([binary, "mcp", graph], stdin=PIPE, stdout=PIPE, stderr=PIPE) as process:
        send(process, "initialize", dict(protocolVersion="2025-06-18", capabilities={},
             clientInfo=dict(name="apply-outcome-control", version="1")), 1)
        send(process, "notifications/initialized")
        yield process
        if process.poll() is None:
            process.stdin.close()
            process.wait(timeout=15)


def tool(process, name, arguments, request_id, *, code=None):
    result = send(process, "tools/call", dict(name=name, arguments=arguments), request_id)
    value = json.loads(result["content"][0]["text"])
    assert result["isError"] == (code is not None), value
    if code:
        assert value["diagnostics"][0]["code"] == code, value
    return value


def lose_ack(binary, graph, arguments, transport):
    if transport == "cli":
        read_end, write_end = os.pipe()
        os.close(read_end)
        with os.fdopen(write_end, "wb") as closed:
            result = call(binary, graph, "apply", arguments, stdout=closed)
        assert result.returncode != 0 and b"Broken pipe" in result.stderr, result
        return result.returncode
    with mcp(binary, graph) as process:
        process.stdout.close()
        send(process, "tools/call", dict(name="apply", arguments=arguments), 2, read=False)
        process.wait(timeout=15)
        assert process.returncode != 0 and b"Broken pipe" in process.stderr.read()
        return process.returncode


def baseline(binary, folder):
    same = []
    status = {}
    for transport in ("cli", "mcp"):
        scope = folder / transport
        scope.mkdir()
        for value in (7, 9):
            graph = scope / f"{value}.spg.json"
            setup(binary, graph)
            status[transport] = lose_ack(binary, graph, edit(1, value), transport)
            assert json.loads(graph.read_bytes())["nodes"]["1"]["value"] == value
            reply(call(binary, graph, "apply", edit(2, 8)))
            reply(call(binary, graph, "apply", edit(1, 7)), status=1, code="stale_revision")
            same.append(graph.read_bytes())
    assert all(raw == same[0] for raw in same)
    return dict(transport_exit=status, indistinguishable_snapshot=sha256(same[0]).hexdigest())


def candidate(binary, old, folder):
    operation = "1" * 64
    query = dict(operation_id=operation)
    results = {}
    for transport in ("cli", "mcp"):
        scope = folder / transport
        scope.mkdir()
        graph = scope / "program.spg.json"
        control = scope / "control.spg.json"
        entry = setup(binary, graph)
        setup(old, control)
        assert graph.read_bytes() == control.read_bytes()
        assert reply(call(binary, graph, "apply_outcome", query)) == {"status": "unknown"}

        base = fingerprint(binary, graph)
        arguments = edit(1, 7, operation, base)
        with mcp(binary, graph) as existing:
            failed_transport = lose_ack(binary, graph, arguments, transport)
            record = tool(existing, "apply_outcome", query, 2)["operation"]
            assert record["revision"] == 2 and record["base_revision"] == 1
            assert fingerprint(binary, graph) == record["snapshot_sha256"]
            stored = json.loads(graph.read_bytes())
            assert stored["format"] == 3 and stored["applied_operations"] == [record]
            assert call(old, graph, "overview", {}).returncode != 0
            changed = json.loads(graph.read_bytes())
            changed["nodes"]["1"]["value"] = 15
            graph.write_text(json.dumps(changed))
            tool(existing, "apply_outcome", query, 6, code="load_failed")
            graph.write_text(json.dumps(stored))

            reply(call(binary, graph, "apply", edit(2, 8)))
            unchanged = graph.read_bytes()
            assert tool(existing, "apply_outcome", query, 3)["operation"] == record
            replay = tool(existing, "apply", arguments, 4)
            assert replay == {"status": "already_committed", "operation": record}
            tool(existing, "apply", edit(1, 9, operation, base), 5, code="operation_id_conflict")
            assert graph.read_bytes() == unchanged

        reply(call(old, control, "apply", edit(1, 9)))
        reply(call(old, control, "apply", edit(2, 8)))
        alternate = reply(call(binary, control, "overview", dict(include_snapshot_sha256=True)))
        latest = reply(call(binary, graph, "overview", dict(include_snapshot_sha256=True)))
        assert latest["snapshot_sha256"] == alternate["snapshot_sha256"]
        assert reply(call(binary, control, "apply_outcome", query)) == {"status": "unknown"}
        conflicting_base = scope / "same-revision-different-content.spg.json"
        setup(old, conflicting_base)
        snapshot = json.loads(conflicting_base.read_bytes())
        snapshot["nodes"]["1"]["value"] = 22
        conflicting_base.write_text(json.dumps(snapshot))
        protected_base = conflicting_base.read_bytes()
        reply(call(binary, conflicting_base, "apply", arguments), status=1, code="stale_snapshot")
        assert conflicting_base.read_bytes() == protected_base

        with mcp(binary, graph) as existing:
            graph.write_text(json.dumps(json.loads(graph.read_bytes())))
            assert tool(existing, "apply", edit(3, 8), 2)["revision"] == 4
        with mcp(binary, graph) as existing:
            altered = json.loads(graph.read_bytes())
            altered["applied_operations"][0]["request_sha256"] = "f" * 64
            graph.write_text(json.dumps(altered))
            altered_bytes = graph.read_bytes()
            tool(existing, "apply", edit(4, 8), 2, code="saved_snapshot_changed")
            assert graph.read_bytes() == altered_bytes
        altered["applied_operations"][0] = record
        graph.write_text(json.dumps(altered))

        requests = [dict(op="begin", revision=4), *edit(4, 8)["edits"], dict(op="commit")]
        session = run([binary, "session", graph],
                      input="".join(json.dumps(item) + "\n" for item in requests).encode(),
                      capture_output=True, check=True, timeout=15)
        assert all(json.loads(line)["ok"] for line in session.stdout.splitlines())
        delivery = reply(call(binary, graph, "deliver", dict(revision=5, output="native-program", edits=[
            dict(op="insert", node=dict(kind="requirement", statement="Exit with the selected value",
                                      targets=[entry], exit_code=8, retained=True)),
        ])))
        assert delivery["artifact"]["status"] == "published"
        assert reply(call(binary, graph, "apply_outcome", query))["operation"] == record
        results[transport] = dict(exit=failed_transport, original_operation=record)

    retained = folder / "retention.spg.json"
    setup(binary, retained)
    base = initial_fingerprint = fingerprint(binary, retained)
    reply(call(binary, retained, "apply", edit(1, 7, operation)), status=1, code="invalid_arguments")
    invalid = edit(1, 7, operation, base)
    invalid["edits"][0]["id"] = 200
    original = retained.read_bytes()
    assert call(binary, retained, "apply", invalid).returncode != 0
    assert retained.read_bytes() == original
    for revision in range(1, 66):
        result = reply(call(binary, retained, "apply", edit(revision, revision, f"{revision:064x}", base)))
        base = result["operation"]["snapshot_sha256"]
    saved = retained.read_bytes()
    assert len(json.loads(saved)["applied_operations"]) == 64
    first = f"{1:064x}"
    assert reply(call(binary, retained, "apply_outcome", dict(operation_id=first))) == {"status": "unknown"}
    reply(call(binary, retained, "apply", edit(1, 1, first, initial_fingerprint)), status=1, code="stale_revision")
    assert retained.read_bytes() == saved

    shared, legacy = (folder / f"{name}.spg.json" for name in ("shared", "legacy"))
    setup(binary, shared, shared=True)
    setup(old, legacy, shared=True)
    assert shared.read_bytes() == legacy.read_bytes()
    shared_format = json.loads(shared.read_bytes())
    assert shared_format["format"] == 2
    reply(call(binary, shared, "apply", edit(1, 7, operation, fingerprint(binary, shared))))
    with_operation = json.loads(shared.read_bytes())
    assert with_operation["format"] == 3 and with_operation["byte_fixtures"] == shared_format["byte_fixtures"]
    verification = reply(call(binary, shared, "verify", {}))
    assert verification["function_checks"][0]["actual"] == 23, verification
    return dict(transport=results, retained_operation_count=64, older_operation="unknown",
                legacy_format1_and_2_match=True, format3_shared_input_verified=True)


def merge_history(binary, old, folder):
    base, current, incoming, plain = (folder / f"{name}.spg.json" for name in ("base", "left", "right", "plain"))
    setup(binary, base)
    additional = GraphEdits(revision=1, next_id=4)
    other_value = additional.integer(2)
    additional.function("other", [], other_value)
    retained = additional.function("retained", [], additional.integer(23))
    additional.node("module", name="examples", functions=[retained], exports=[retained])
    additional.node("requirement", statement="Retain public result", retained=True,
                    targets=[retained], inputs=[], expected_result=23)
    reply(call(binary, base, "apply", dict(revision=1, edits=additional.requests[1:])))
    tracked = reply(run([binary, "track-ids", base], capture_output=True, timeout=15))
    revision = tracked["revision"]
    for target in (current, incoming, plain):
        copyfile(base, target)
    base_sha256 = fingerprint(binary, base)
    current_id = "1" * 64
    incoming_id = "2" * 64
    original = reply(call(binary, current, "apply", edit(revision, 7, current_id, base_sha256)))["operation"]
    reply(call(binary, incoming, "apply", edit(revision, 9, incoming_id, base_sha256, literal_id=other_value)))
    reply(call(binary, plain, "apply", edit(revision, 7)))
    for target in (current, plain):
        reply(run([binary, "merge-driver", base, target, incoming], capture_output=True, timeout=15))
        merged = json.loads(target.read_bytes())
        assert merged["nodes"]["1"]["value"] == 7 and merged["nodes"][str(other_value)]["value"] == 9
        assert merged["revision"] == revision + 2
        assert reply(call(binary, target, "apply_outcome", dict(operation_id=incoming_id))) == {"status": "unknown"}
    assert reply(call(binary, current, "apply_outcome", dict(operation_id=current_id)))["operation"] == original
    assert reply(call(binary, incoming, "apply_outcome", dict(operation_id=incoming_id)))["status"] == "committed"
    assert call(old, plain, "overview", {}).returncode == 0
    assert fingerprint(binary, current) == fingerprint(binary, plain)

    link = folder / "link.spg.json"
    link.symlink_to(current.name)
    before = current.read_bytes()
    reply(run([binary, "merge-driver", base, link, incoming], capture_output=True, timeout=15),
          status=1, code="load_failed")
    assert link.is_symlink() and current.read_bytes() == before

    repo = folder / "git-merge"
    repo.mkdir()
    graph = repo / "program.spg.json"
    copyfile(base, graph)
    git = git_repository(repo)
    git("config", "merge.mizume.driver", f"{quote(str(binary))} merge-driver %O %A %B %P")
    (repo / ".gitattributes").write_text("*.spg.json merge=mizume\n")
    git("add", graph.name, ".gitattributes")
    git("commit", "--quiet", "-m", "shared graph")
    git("switch", "-q", "-c", "incoming")
    reply(call(binary, graph, "apply", edit(revision, 9, incoming_id, base_sha256, literal_id=other_value)))
    git("commit", "--quiet", "-am", "incoming")
    git("switch", "-q", "-c", "receiving", "base")
    git("branch", "fast-forward")
    sent = reply(call(binary, graph, "apply", edit(revision, 7, current_id, base_sha256)))["operation"]
    git("commit", "--quiet", "-am", "receiving")
    git("merge", "--quiet", "--no-edit", "incoming")
    assert len(git("rev-list", "--parents", "-n1", "HEAD").split()) == 3
    assert fingerprint(binary, graph) == fingerprint(binary, current)
    assert reply(call(binary, graph, "apply_outcome", dict(operation_id=current_id)))["operation"] == sent
    assert reply(call(binary, graph, "apply_outcome", dict(operation_id=incoming_id))) == {"status": "unknown"}
    git("switch", "-q", "fast-forward")
    git("merge", "--quiet", "--ff-only", "incoming")
    assert reply(call(binary, graph, "apply_outcome", dict(operation_id=incoming_id)))["status"] == "committed"
    return dict(keeps_current_outcomes=True, omits_incoming_outcomes=True, merged_graphs_agree=True,
                git_three_way_preserves_receiving_history=True, git_fast_forward_selects_source_history=True,
                symlink_input_rejected=True)


def git_repository(repo):
    config = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
              "GIT_AUTHOR_NAME": "Mizume comparison", "GIT_AUTHOR_EMAIL": "comparison@example.invalid",
              "GIT_COMMITTER_NAME": "Mizume comparison", "GIT_COMMITTER_EMAIL": "comparison@example.invalid"}

    def git(*args, data=None):
        return run(["git", "-C", repo, *args], input=data, capture_output=True,
                   timeout=15, check=True, env=config).stdout

    git("init", "--quiet", "--object-format=sha1", "--initial-branch=base")
    return git


def git_control(compiler, folder):
    """Publish the same edits through a compare-and-swap Git reference."""
    repo = folder / "git-control"
    repo.mkdir()
    graph = repo / "program.spg.json"
    git = git_repository(repo)

    def publish(branch, base, operation):
        blob = git("hash-object", "-w", graph.name).strip()
        tree = git("mktree", data=b"100644 blob " + blob + b"\tprogram.spg.json\n").decode().strip()
        parents = [] if base is None else ["-p", base]
        committed = git("commit-tree", tree, *parents, "-m", operation).decode().strip()
        git("update-ref", f"refs/heads/{branch}", committed, base or "0" * 40)
        return committed

    setup(compiler, graph)
    base = publish("base", None, "setup")
    history = {}
    for name, value in (("dispatched", 7), ("other", 9)):
        git("update-ref", f"refs/heads/{name}", base, "0" * 40)
        graph.write_bytes(git("show", f"{base}:{graph.name}"))
        reply(call(compiler, graph, "apply", edit(1, value)))
        original = publish(name, base, f"operation-{value}")
        reply(call(compiler, graph, "apply", edit(2, 8)))
        publish(name, original, "later edit")
        history[name] = git("log", "--format=%s", f"refs/heads/{name}").decode().splitlines()
    first = git("show", f"refs/heads/dispatched:{graph.name}")
    second = git("show", f"refs/heads/other:{graph.name}")
    assert first == second
    assert "operation-7" in history["dispatched"] and "operation-7" not in history["other"]
    return dict(same_final_snapshot=sha256(first).hexdigest(), distinguishes_original_request=True)


def measure(binary, old, folder):
    graph = folder / "scale.spg.json"
    edits = GraphEdits()
    values = []
    for index in range(10_000):
        value = edits.integer(index)
        values.append(value)
        edits.function(f"f_{index}", [], value)
    edits.commit(old, graph)
    changes = [dict(op="replace", id=identifier, node=dict(kind="i32", value=10_000))
               for identifier in values[:200]]
    request = dict(revision=1, edits=changes)
    operation = "a" * 64
    recorded = dict(request, operation_id=operation, snapshot_sha256=fingerprint(old, graph))
    treatments = [("released", old, request), ("unrecorded", binary, request), ("recorded", binary, recorded)]
    samples = {name: [] for name, *_ in treatments}
    sizes = {}
    for attempt in range(8):
        for offset in range(len(treatments)):
            name, compiler, arguments = treatments[(offset + attempt) % len(treatments)]
            target = folder / f"{name}.spg.json"
            copyfile(graph, target)
            started = monotonic_ns()
            result = call(compiler, target, "apply", arguments)
            elapsed = (monotonic_ns() - started) / 1_000_000
            reply(result)
            if attempt:
                samples[name].append(round(elapsed, 3))
            sizes[name] = target.stat().st_size
    assert (folder / "released.spg.json").read_bytes() == (folder / "unrecorded.spg.json").read_bytes()
    committed = folder / "recorded.spg.json"
    assert fingerprint(binary, committed) == fingerprint(old, folder / "released.spg.json")
    catalog = {name: {flag: len(run([compiler, "tools", flag], capture_output=True, check=True).stdout)
                      for flag in ("--compact", "--full")} for name, compiler in (("released", old), ("candidate", binary))}
    return dict(nodes=edits.next_id-1, edits=len(changes), trials_ms=samples,
                median_ms={name: median(times) for name, times in samples.items()},
                snapshot_bytes=sizes, catalog_bytes=catalog)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=lambda value: Path(value).resolve())
    parser.add_argument("candidate", type=lambda value: Path(value).resolve())
    parser.add_argument("--measure", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-apply-outcome-") as temporary:
        work = Path(temporary)
        (work / "baseline").mkdir()
        (work / "candidate").mkdir()
        report = dict(baseline=baseline(args.baseline, work / "baseline"),
                      candidate=candidate(args.candidate, args.baseline, work / "candidate"),
                      merge_history=merge_history(args.candidate, args.baseline, work),
                      git_control=git_control(args.baseline, work))
        if args.measure:
            report["measurement"] = measure(args.candidate, args.baseline, work)
        print(json.dumps(report, indent=2))
