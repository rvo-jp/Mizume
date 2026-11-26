"""Trace and score one parameter propagation through a shared native call graph."""

import argparse
import ctypes
import json
from hashlib import sha256
from pathlib import Path
import platform
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import library_name
from benchmarks.recovery.draft_recovery import exchange

DEFAULT = 7


def invocation(edits, function, arguments):
    return edits.node("call", function=function, args=arguments)


def result_branch(edits, condition, then_value, else_value):
    initial = edits.node("let", name="chosen", ty="i32", value=edits.integer(0))
    then = edits.node("set", binding=initial, value=then_value)
    otherwise = edits.node("set", binding=initial, value=else_value)
    branch = edits.node("if", condition=condition,
                        then_block=edits.node("block", statements=[then]),
                        else_block=edits.node("block", statements=[otherwise]))
    return edits.node("block", statements=[initial, branch]), edits.read(initial)


def graph(binary, project, width, *, conflict=False, public_gap=False):
    e = GraphEdits()
    payload, budget = e.parameters(("payload", "budget"))
    result = e.binary("add", e.read(payload), e.binary("multiply", e.read(budget), e.integer(1000)))
    sink = e.function("encode", [payload, budget], result)
    functions = [sink]
    first_argument = None

    def tree(start, end):
        nonlocal first_argument
        route, value = e.parameters(("route", "value"))
        if end - start == 1:
            previous = e.integer(DEFAULT + int(conflict and start == 0))
            if first_argument is None:
                first_argument = previous
            total = e.binary("add", e.read(value), e.integer(start % 13))
            result = invocation(e, sink, [total, previous])
            body = e.node("block", statements=[])
        else:
            middle = (start + end) // 2
            left, right = tree(start, middle), tree(middle, end)
            condition = e.binary("less_than", e.read(route), e.integer(middle))
            call = lambda target: invocation(e, target, [e.read(route), e.read(value)])
            body, result = result_branch(e, condition, call(left), call(right))
        function = e.node("function", name=f"route_{start}_{end}", params=[route, value],
                          returns="i32", body=body, result=result)
        functions.append(function)
        return function

    routes = tree(0, width)
    depth, route, value = e.parameters(("depth", "route", "value"))
    # Allocate the function ID before referring to it from its own body.
    declaration = len(e.requests)
    walk_id = e.node("function")
    then = invocation(e, walk_id, [e.binary("subtract", e.read(depth), e.integer(1)),
                                  e.read(route), e.binary("add", e.read(value), e.integer(1))])
    otherwise = invocation(e, routes, [e.read(route), e.read(value)])
    condition = e.binary("less_than", e.integer(0), e.read(depth))
    body, result = result_branch(e, condition, then, otherwise)
    e.requests[declaration]["node"].update(
        name="walk", params=[depth, route, value], returns="i32", body=body, result=result,
    )
    functions.append(walk_id)
    exports = []

    def export(name, params, result):
        function = e.function(name, params, result)
        functions.append(function)
        exports.append(function)
        e.node("c_export", symbol=name, function=function, arity=len(params))
        return function

    sources = []
    for name, active in (("configured", True), ("second", True), ("legacy", False)):
        params = e.parameters(("supplied", "depth", "route", "value") if active else ("depth", "route", "value"))
        function = export(name, params, invocation(e, walk_id, [e.read(arg) for arg in params[-3:]]))
        if active:
            sources.append(dict(function=function, parameter=params[0]))
    outside = e.parameters(("value",))
    export("independent", outside, invocation(e, sink, [e.read(outside[0]), e.integer(47)]))
    e.node("module", name="router", functions=functions, exports=[*exports, *([routes] if public_gap else [])])
    e.commit(binary, project)
    return dict(op="propagate_parameter", target=sink, target_parameter=budget,
                name="budget", previous=DEFAULT, sources=sources), first_argument, routes


def step(binary, project, tool, args, ok=True):
    wire, events, reports = exchange(binary, project, [(tool, args)])
    if events[0]["result"]["isError"] == ok:
        raise ValueError(f"{tool} returned an unexpected status", reports[0])
    return reports[0], wire


def grade(binary, project, name, width, changed):
    directory = project.parent
    output = library_name(name)
    step(binary, project, "build", {"artifact":"dylib","output":output})
    return check_native(directory / output, width, changed)


def check_native(library_path, width, changed):
    library = ctypes.CDLL(str(library_path))
    for symbol, arity in (("configured", 4), ("second", 4), ("legacy", 3), ("independent", 1)):
        function = getattr(library, symbol)
        function.argtypes = (ctypes.c_int32,) * arity
        function.restype = ctypes.c_int32
    compared = 0
    for index in range(width):
        for depth in (0, 3):
            payload = 3 * index - 50
            expected = payload + depth + index % 13
            for name in ("configured", "second"):
                function = getattr(library, name)
                for supplied in (-12, DEFAULT, 32):
                    budget = supplied if changed else DEFAULT
                    if function(supplied, depth, index, payload) != expected + 1000 * budget:
                        raise ValueError("a selected route ignored the supplied budget", name, index)
                    compared += 1
            if library.legacy(depth, index, payload) != expected + 1000 * DEFAULT:
                raise ValueError("an unselected route changed its default", index)
            if library.independent(payload) != payload + 47000:
                raise ValueError("an independent direct call lost its explicit value")
            compared += 2
    return compared


def calibrated(binary, root, width, retain=False):
    project = root / f"route-{width}.spg.json"
    edit, _, _ = graph(binary, project, width)
    initial = grade(binary, project, f"before-{width}", width, False)
    if retain:
        edit["retain_parameter_flow"] = "Forward the selected budget and preserve the shared fallback"
    result, wire = step(binary, project, "apply", dict(revision=1, edits=[edit], receipt="summary"))
    receipt = result["refactorings"][0]["propagated_parameter"]
    expected = dict(target=edit["target"], target_parameter=edit["target_parameter"], sources=2,
                    added_parameters=2 * width, forwarded_calls=2 * width + 2,
                    fallback_calls=1, target_calls=width)
    if retain:
        verified, _ = step(binary, project, "verify", {})
        if verified["structural"] != [receipt["requirement"]]:
            raise ValueError("the retained flow needs to be verified as a structural requirement")
        expected["requirement"] = receipt["requirement"]
    if receipt != expected:
        raise ValueError("unexpected scope of parameter propagation", receipt)
    final = grade(binary, project, f"after-{width}", width, True)
    return dict(target_calls=width, results_before=initial, results_after=final, **wire, propagated=receipt)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--calls", type=int, nargs="+", default=(1, 20, 200))
    parser.add_argument("--retain", action="store_true", help="also check and retain the flow requirement")
    args = parser.parse_args()
    if any(count < 1 for count in args.calls) or len(set(args.calls)) != len(args.calls):
        raise ValueError("select distinct positive call counts")
    binary = args.binary.resolve()
    with TemporaryDirectory(prefix="mizume-parameter-flow-") as directory:
        results = [calibrated(binary, Path(directory).resolve(), count, args.retain) for count in args.calls]
    print(json.dumps(dict(processor_sha256=sha256(binary.read_bytes()).hexdigest(),
                          host=platform.platform(), retained=args.retain, cases=results),
                     sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
