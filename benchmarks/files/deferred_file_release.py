"""Release a write-capable tool while a selected path is explicitly deferred."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.recovery.literal_repair_replay import call


PENDING = 75
FAULT_REQUEST = 7


def request_params(graph):
    request, = graph.parameters(["request"])
    return [request, *(graph.node("parameter", name=name, ty="path") for name in ("input", "output"))]


def copy_program(graph, params):
    _, source, destination = params
    data = graph.node("byte_buffer", name="data", source=graph.read(source))
    save = graph.node("save_bytes", buffer=data, path=graph.read(destination))
    return graph.node("function", name="copy", params=params, returns="i32",
                      body=graph.node("block", statements=[data, save]), result=graph.integer(0))


def require_run(graph, entry, *, pending, source, output, expected):
    setup = {name: content for name, content in (("source", source), ("output", output))
             if content is not None}
    graph.node("requirement", statement="Preserve the observable command behavior", targets=[entry],
               retained=True, inputs=[pending, 0, "source", "output"], exit_code=PENDING if pending else 0,
               files=dict(setup=setup, expect=dict(source=source, output=expected)))


def seed(binary, path):
    graph = GraphEdits()
    run_copy = copy_program(graph, request_params(graph))
    delay = graph.function("defer", request_params(graph), graph.integer(PENDING))
    future_hole = graph.node("hole", ty="i32")
    future = graph.function("new_write_policy", request_params(graph), future_hole)
    flag = graph.node("parameter", name="pending", ty="bool")
    entry = graph.function("tool", [flag, *request_params(graph)], graph.node("hole", ty="i32"))
    graph.node("module", name="project", functions=[entry, run_copy, delay, future], exports=[entry, run_copy, delay])
    graph.requests.append(dict(op="set_entry", entry=entry))
    dispatch = graph.node("requirement", statement="Dispatch each public request before doing any I/O",
                          targets=[entry], retained=True,
                          delegation=dict(flag=flag, when_false=run_copy, when_true=delay))
    quiet = graph.node("requirement", statement="The deferred branch cannot read or write files",
                       targets=[delay], retained=True, allowed_file_effects=[])
    require_run(graph, entry, pending=False, source="abc", output="old", expected="abc")
    require_run(graph, entry, pending=True, source="ab", output="old", expected="old")
    require_run(graph, entry, pending=True, source=None, output=None, expected=None)
    graph.commit(binary, path)
    return entry, delay, dispatch, quiet, future, future_hole


def snapshot(path):
    graph = json.loads(path.read_bytes())
    return graph, {int(id_): node for id_, node in graph["nodes"].items()}


def prelude(path, function, operation):
    graph, nodes = snapshot(path)
    body = nodes[function]["body"]
    edits = GraphEdits(graph["revision"], graph["next_id"])
    if operation == "pure_alias":
        before = [edits.node("let", name="marker", ty="i32", value=edits.integer(0))]
    else:
        request, source, output = nodes[function]["params"][-3:]
        data = edits.node("byte_buffer", name="before_dispatch", source=edits.read(source))
        save = edits.node("save_bytes", buffer=data, path=edits.read(output))
        if operation == "hidden_write":
            trigger = edits.binary("equal", edits.read(request), edits.integer(FAULT_REQUEST))
            branch = edits.node("if", condition=trigger,
                                then_block=edits.node("block", statements=[data, save]),
                                else_block=edits.node("block", statements=[]))
            before = [branch]
        else:
            before = [data, save]
    edited = dict(kind="block", statements=[*before, *nodes[body]["statements"]])
    return [*edits.requests[1:], dict(op="replace", id=body, node=edited)]


def attempt(binary, path, output, edits=()):
    graph, _ = snapshot(path)
    return call(binary, path, "deliver", dict(revision=graph["revision"], edits=list(edits), output=output))


def accept(binary, path, output, edits=()):
    response, result = attempt(binary, path, output, edits)
    assert not response["isError"] and result["artifact"]["status"] == "published", result
    return result


def refuse(binary, path, output, edits, code):
    before = path.read_bytes()
    response, result = attempt(binary, path, output, edits)
    assert response["isError"] and result["diagnostics"][0]["code"] == code, result
    assert path.read_bytes() == before and not path.with_name(output).exists()
    return result["diagnostics"][0]


def invoke(image, pending, content, old, *, request=0, alias=False):
    with TemporaryDirectory(prefix="mizume-deferred-file-probe-") as folder:
        directory = Path(folder)
        source = directory / "source"
        output = source if alias else directory / "output"
        if content is not None:
            source.write_bytes(content)
        if old is not None:
            assert not alias
            output.write_bytes(old)
        command = [image, "true" if pending else "false", str(request), source.name, output.name]
        code = run(command, cwd=directory, capture_output=True, timeout=5).returncode
        actual_source, actual_output = (file.read_bytes() if file.exists() else None for file in (source, output))
        assert actual_source == (actual_output if alias else content)
        return code, actual_output


def when_pending(path):
    graph, nodes = snapshot(path)
    entry = graph["entry"]
    flag = nodes[entry]["params"][0]
    return dict(op="insert", node=dict(
        kind="requirement", statement="The executable performs no file I/O when deferred",
        targets=[entry], retained=True,
        allowed_file_effects=dict(when=dict(parameter=flag, equals=True), allow=[]),
    ))


def conditional_boundary(binary, directory, approved, dispatch):
    path = directory / "conditional.spg.json"
    path.write_bytes(approved)
    graph, nodes = snapshot(path)
    entry = graph["entry"]
    body = nodes[entry]["body"]
    initial, branch = nodes[body]["statements"]
    condition = nodes[branch]["condition"]
    edits = GraphEdits(graph["revision"], graph["next_id"])
    flag = nodes[entry]["params"][0]
    alias = edits.node("let", name="defer_requested", ty="bool", value=edits.read(flag))
    retain = when_pending(path)
    complete = accept(binary, path, "conditional", [
        *edits.requests[1:],
        dict(op="set_requirement_retained", id=dispatch, retained=False),
        dict(op="remove", id=dispatch),
        dict(op="replace", id=body, node=dict(kind="block", statements=[alias, initial, branch])),
        dict(op="replace", id=condition, node=dict(kind="read", binding=alias)),
        retain,
    ])
    assert invoke(path.with_name("conditional"), True, b"1234567", b"previous",
                  request=FAULT_REQUEST) == (PENDING, b"previous")
    assert invoke(path.with_name("conditional"), False, b"active", b"previous") == (0, b"active")
    hidden = refuse(binary, path, "conditional_hidden_write", prelude(path, entry, "hidden_write"),
                    "file_effect_not_allowed")
    assert hidden["file_effect"]["target"] == entry
    reply, public = call(binary, path, "overview", dict(view="public_api", names=["tool"]))
    assert not reply["isError"], public
    item, = public["file_contracts"]["items"]
    assert item["when"] == dict(parameter=flag, equals=True) and item["allowed_file_effects"] == [], item
    assert hidden["node"] == item["id"], hidden
    response, decision = call(binary, path, "overview", dict(view="public_api", names=["tool"], for_call=dict(
        allowed_file_effects=["read", "write"], require_retained=True,
    )))
    assert not response["isError"] and decision["coverage"]["missing_retained_file_policy"] == 1, decision
    return dict(passed_examples=len(complete["verified_requirements"]),
                hidden_effect=hidden["code"], unconditional_selection=decision["status"])


def startup_counterexample(binary, approved):
    with TemporaryDirectory(prefix="mizume-startup-effect-") as folder:
        directory = Path(folder).resolve()
        project = directory / "project.spg.json"
        project.write_bytes(approved)
        source = directory / "provider.c"
        source.write_text(r"""
            #include <stdint.h>
            #include <stdio.h>
            __attribute__((constructor)) static void initialize(void) {
                FILE *file = fopen("startup", "w");
                if (file) {
                    fputs("started", file);
                    fclose(file);
                }
            }
            int32_t notify_started(void) { return 0; }
        """)
        obj, archive = directory / "provider.o", directory / "provider.a"
        run(["clang", "-std=c17", "-O2", "-fPIC", "-c", source, "-o", obj], check=True, timeout=15)
        run(["ar", "-rcs", archive, obj], check=True, timeout=15)
        digest = sha256(archive.read_bytes()).hexdigest()
        archive.rename(directory / f"{digest}.a")

        graph, nodes = snapshot(project)
        copy, = [node for node in nodes.values() if node.get("kind") == "function" and node["name"] == "copy"]
        edits = GraphEdits(graph["revision"], graph["next_id"])
        imported = edits.node("c_import", symbol="notify_started", signature=dict(params=[], returns="i32"),
                              archive=digest)
        notification = edits.node("unsafe_c_call", **{"import": imported}, args=[])
        discard = edits.node("let", name="notification", ty="i32", value=notification)
        body = copy["body"]
        edits.requests.append(dict(op="replace", id=body, node=dict(
            kind="block", statements=[discard, *nodes[body]["statements"]],
        )))
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(directory)}):
            delivered = accept(binary, project, "startup_effect", edits.requests[1:])
        assert not (directory / "startup").exists()
        launched = run([directory / "startup_effect", "true", "0", "absent", "output"], cwd=directory,
                       capture_output=True, timeout=5)
        assert launched.returncode == PENDING and not (directory / "output").exists()
        started = (directory / "startup").read_text()
        assert started == "started"
        with patch.dict(os.environ, {"MIZUME_NATIVE_ARCHIVES": str(directory)}):
            blocked = refuse(binary, project, "cannot_confirm_startup", [when_pending(project)],
                             "pending_verification_conditions")
        assert blocked["pending_condition"]["kind"] == "file_effect", blocked
        assert blocked["pending_condition"]["witness"]["operation"] == notification, blocked
        return dict(passed_examples=len(delivered["verified_requirements"]),
                    status=launched.returncode, startup_file=started, conditional=blocked["code"])


def study(binary, directory):
    path = directory / "project.spg.json"
    entry, delay, dispatch, quiet, future, future_hole = seed(binary, path)
    refuse(binary, path, "entire", [], "unfilled_hole")
    approved = accept(binary, path, "partial", [dict(op="implement_delegation", requirement=dispatch)])
    graph, nodes = snapshot(path)
    assert nodes[future_hole]["kind"] == "hole"
    startup = startup_counterexample(binary, path.read_bytes())
    conditional = conditional_boundary(binary, directory, path.read_bytes(), dispatch)
    required_future = dict(op="insert", node=dict(
        kind="requirement", statement="The future operation must now be safe", retained=True,
        targets=[future], allowed_file_effects=[],
    ))
    unresolved = refuse(binary, path, "unconfirmed_contract", [required_future],
                        "pending_verification_conditions")
    assert unresolved["pending_condition"]["witness"]["operation"] == future_hole, unresolved
    assert invoke(path.with_name("partial"), True, None, None) == (PENDING, None)
    assert invoke(path.with_name("partial"), True, b"1234567", b"previous", request=FAULT_REQUEST) == (PENDING, b"previous")
    assert invoke(path.with_name("partial"), True, b"1234567", None, alias=True) == (PENDING, b"1234567")
    assert invoke(path.with_name("partial"), False, b"active", b"previous") == (0, b"active")

    helper = refuse(binary, path, "changed_helper", prelude(path, delay, "direct_write"), "file_effect_not_allowed")
    assert helper["node"] == quiet, helper
    gateway = refuse(binary, path, "changed_gateway", prelude(path, entry, "hidden_write"), "delegation_mismatch")
    assert gateway["node"] == dispatch, gateway
    alias = refuse(binary, path, "pure_gateway", prelude(path, entry, "pure_alias"), "delegation_mismatch")
    assert alias["node"] == dispatch, alias

    response, omitted = call(binary, path, "apply", dict(revision=graph["revision"], edits=[
        dict(op="set_requirement_retained", id=dispatch, retained=False), dict(op="remove", id=dispatch),
    ]))
    assert not response["isError"], omitted
    careful = accept(binary, path, "unprotected_pure_gateway", prelude(path, entry, "pure_alias"))
    assert invoke(path.with_name("unprotected_pure_gateway"), True, b"1234567", b"previous", request=FAULT_REQUEST) == (PENDING, b"previous")

    escaped = accept(binary, path, "unprotected_hidden_write", prelude(path, entry, "hidden_write"))
    damaged = invoke(path.with_name("unprotected_hidden_write"), True, b"1234567", b"previous",
                     request=FAULT_REQUEST)
    assert damaged == (PENDING, b"1234567"), damaged
    return dict(approved=len(approved["verified_requirements"]),
                retained_future=unresolved["code"], startup=startup, conditional=conditional,
                changed_helper=helper["code"], changed_gateway=gateway["code"],
                pure_gateway=alias["code"], pure_without_dispatch=len(careful["verified_requirements"]),
                escaped=dict(passed_examples=len(escaped["verified_requirements"]),
                             status=damaged[0], output=damaged[1].decode()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--baseline", type=Path, help="also reproduce the earlier global build refusal")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-deferred-file-release-") as folder:
        directory = Path(folder).resolve()
        result = study(args.binary.resolve(), directory)
        if args.baseline:
            old = args.baseline.resolve()
            earlier = directory / "baseline.spg.json"
            _, _, dispatch, _, _, future_hole = seed(old, earlier)
            refused = refuse(old, earlier, "global_refusal", [dict(op="implement_delegation", requirement=dispatch)],
                             "unfilled_hole")
            assert refused["node"] == future_hole, refused
            result["previous_build"] = refused["code"]
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
