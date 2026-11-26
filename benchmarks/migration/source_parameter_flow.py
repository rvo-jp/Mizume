"""Calibrate direct-call parameter propagation with Rust and C++ syntax trees."""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from importlib.metadata import version
import json
from pathlib import Path
import platform
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter

from benchmarks.migration.parameter_flow import DEFAULT, check_native
from benchmarks.native.native_format import library_name


POLICY = {
    "target": "encode", "target_parameter": "budget", "name": "budget",
    "previous": DEFAULT, "sources": {"configured": "supplied", "second": "supplied"},
    "retain_parameter_flow": "Forward the selected budget and preserve the shared fallback",
}


def fixture(language, width, *, conflict=False, public_gap=False):
    functions = ["// Example: encode(value, 8)."]

    def function(name, parameters, body, public=False):
        if language == "rust":
            prefix = '#[no_mangle]\npub extern "C" ' if public else ""
            inputs = ", ".join(f"{parameter}: i32" for parameter in parameters)
            code = f"{prefix}fn {name}({inputs}) -> i32 {{ {body} }}"
        else:
            prefix = 'extern "C"' if public else "static"
            inputs = ", ".join(f"int {parameter}" for parameter in parameters)
            code = f"{prefix} int {name}({inputs}) {{ return {body}; }}"
        functions.append(code)
        return name

    def choose(test, yes, no):
        if language == "rust":
            return f"if {test} {{ {yes} }} else {{ {no} }}"
        return f"{test} ? {yes} : {no}"

    function("encode", ("payload", "budget"), "payload + budget * 1000")

    def tree(start, end):
        if end - start == 1:
            previous = DEFAULT + int(conflict and start == 0)
            body = f"encode(value + {start % 13}, {previous})"
        else:
            middle = (start + end) // 2
            left, right = tree(start, middle), tree(middle, end)
            body = choose(f"route < {middle}", f"{left}(route, value)", f"{right}(route, value)")
        return function(f"route_{start}_{end}", ("route", "value"), body,
                        public=public_gap and start == 0 and end == width)

    routes = tree(0, width)
    parameters = ("depth", "route", "value")
    function("walk", parameters,
             choose("depth > 0", "walk(depth - 1, route, value + 1)", f"{routes}(route, value)"))
    for name in POLICY["sources"]:
        function(name, ("supplied", *parameters), "walk(depth, route, value)", public=True)
    function("legacy", parameters, "walk(depth, route, value)", public=True)
    function("independent", ("value",), "encode(value, 47)", public=True)
    return ("\n".join(functions) + "\n").encode()


@dataclass(frozen=True)
class Function:
    name: str
    public: bool
    parameters: tuple
    signature: object
    body: object


@dataclass(frozen=True)
class Call:
    caller: str
    callee: str
    arguments: object


def elements(node):
    return [child for child in node.named_children if not child.is_extra]


def symbol(node):
    if node is None or node.type != "identifier":
        raise ValueError("the calibration requires plain function and parameter names")
    return node.text.decode()


def parse_function(node, language):
    field = node.child_by_field_name
    linked = node.type == "linkage_specification"
    if linked:
        if field("value").text != b'"C"' or field("body").type != "function_definition":
            raise ValueError("only single, directly exported C functions are supported")
        field = field("body").child_by_field_name
    if language == "rust" and node.type == "function_item":
        public = any(child.type == "visibility_modifier" for child in node.named_children)
        name = symbol(field("name"))
        signature = field("parameters")
        kind, parameter_name, primitive = "parameter", "pattern", b"i32"
    elif language == "cpp" and (linked or node.type == "function_definition"):
        public = linked or not any(child.text == b"static" for child in node.named_children)
        declaration = field("declarator")
        if declaration is None or declaration.type != "function_declarator":
            raise ValueError("expected a plain function declarator")
        name = symbol(declaration.child_by_field_name("declarator"))
        signature = declaration.child_by_field_name("parameters")
        kind, parameter_name, primitive = "parameter_declaration", "declarator", b"int"
    else:
        raise ValueError(f"unsupported declaration: {node.type}")
    parameters = []
    for parameter in elements(signature):
        ty = parameter.child_by_field_name("type")
        if parameter.type != kind or ty is None or ty.text != primitive:
            raise ValueError("the calibration assumes plain scalar parameters")
        parameters.append(symbol(parameter.child_by_field_name(parameter_name)))
    if len(set(parameters)) != len(parameters):
        raise ValueError(f"duplicate parameters on {name}")
    return Function(name, public, tuple(parameters), signature, field("body"))


EXPRESSION_NODES = {
    "argument_list", "arguments", "binary_expression", "block", "compound_statement",
    "conditional_expression", "else_clause", "expression_statement", "identifier",
    "if_expression", "integer_literal", "number_literal", "parenthesized_expression",
    "return_statement", "unary_expression",
}


def calls_in(function, functions):
    pending = [function.body]
    while pending:
        node = pending.pop()
        if node.type == "call_expression":
            callee = symbol(node.child_by_field_name("function"))
            arguments = node.child_by_field_name("arguments")
            if callee not in functions or len(elements(arguments)) != len(functions[callee].parameters):
                raise ValueError(f"unresolved call or argument count on {callee}")
            yield Call(function.name, callee, arguments)
            pending.extend(elements(arguments))
        else:
            if node.type not in EXPRESSION_NODES:
                raise ValueError(f"unsupported expression: {node.type}")
            if node.type == "identifier" and symbol(node) not in function.parameters:
                raise ValueError("only parameter reads are supported in the calibration")
            pending.extend(elements(node))


def parse(source, language):
    from tree_sitter import Language, Parser
    import tree_sitter_cpp
    import tree_sitter_rust

    grammar = tree_sitter_rust if language == "rust" else tree_sitter_cpp
    tree = Parser(Language(grammar.language())).parse(source)
    if tree.root_node.has_error:
        raise ValueError("the source contains a syntax error")
    functions = {}
    for node in elements(tree.root_node):
        if language == "rust" and node.type == "attribute_item" and node.text == b"#[no_mangle]":
            continue
        function = parse_function(node, language)
        if function.name in functions:
            raise ValueError(f"ambiguous function: {function.name}")
        functions[function.name] = function
    for function in functions.values():
        if functions.keys() & set(function.parameters):
            raise ValueError(f"a parameter shadows a function in {function.name}")
    calls = [call for function in functions.values() for call in calls_in(function, functions)]
    return functions, calls


def closure(roots, neighbors):
    found = set(roots)
    pending = list(roots)
    while pending:
        for name in neighbors[pending.pop()] - found:
            found.add(name)
            pending.append(name)
    return found


def scope(functions, calls, policy):
    target = policy["target"]
    sources = policy["sources"]
    if not sources or target in sources:
        raise ValueError("provide distinct source functions other than the target")
    for function, parameter in {target: policy["target_parameter"], **sources}.items():
        if function not in functions or parameter not in functions[function].parameters:
            raise ValueError(f"invalid endpoint {function}.{parameter}")
    incoming, outgoing = defaultdict(set), defaultdict(set)
    for call in calls:
        incoming[call.callee].add(call.caller)
        if call.caller != target:
            outgoing[call.caller].add(call.callee)
    upstream = closure([target], incoming)
    if sources.keys() - upstream:
        raise ValueError("a source has no path to the target")
    relays = (closure(sources, outgoing) & upstream) - sources.keys() - {target}
    if any(functions[relay].public for relay in relays):
        raise ValueError("the migration crosses an unselected public boundary")
    return relays


def append_at(list_node, text):
    closing = list_node.children[-1]
    if closing.text != b")":
        raise ValueError("expected a parenthesized list")
    named = elements(list_node)
    separator = b""
    if named:
        suffix = list_node.text[named[-1].end_byte - list_node.start_byte:-1]
        separator = b" " if suffix.strip() == b"," else b", "
    return closing.start_byte, closing.start_byte, separator + text


def solve(source, language, policy):
    functions, calls = parse(source, language)
    relays = scope(functions, calls, policy)
    target = policy["target"]
    target_slot = functions[target].parameters.index(policy["target_parameter"])
    previous = str(policy["previous"]).encode()
    name = policy["name"]
    replacement = name.encode()
    declaration = (f"{name}: i32" if language == "rust" else f"int {name}").encode()
    contexts = {relay: replacement for relay in relays}
    contexts.update({function: binding.encode() for function, binding in policy["sources"].items()})
    if name in functions or any(name in functions[relay].parameters for relay in relays):
        raise ValueError("choose a distinct relay parameter")
    edits = [append_at(functions[relay].signature, declaration) for relay in relays]
    forwarded = fallbacks = targets = 0
    for call in calls:
        if call.callee in relays:
            value = contexts.get(call.caller, previous)
            edits.append(append_at(call.arguments, value))
            forwarded += call.caller in contexts
            fallbacks += call.caller not in contexts
        elif call.callee == target and call.caller in contexts:
            argument = elements(call.arguments)[target_slot]
            if argument.text != previous:
                raise ValueError(f"{call.caller} has an explicit different value at the target")
            edits.append((argument.start_byte, argument.end_byte, contexts[call.caller]))
            targets += 1
    chunks = []
    position = 0
    for start, end, replacement in sorted(edits):
        chunks.extend((source[position:start], replacement))
        position = end
    chunks.append(source[position:])
    return b"".join(chunks), dict(added_parameters=len(relays), forwarded_calls=forwarded,
                                  fallback_calls=fallbacks, target_calls=targets)


def verify(source, language, policy):
    functions, calls = parse(source, language)
    relays = scope(functions, calls, policy)
    target = policy["target"]
    target_slot = functions[target].parameters.index(policy["target_parameter"])
    previous = str(policy["previous"]).encode()
    sources = policy["sources"]
    carriers = {relay: set(enumerate(functions[relay].parameters)) for relay in relays}
    incoming = defaultdict(list)
    for call in calls:
        incoming[call.callee].append((call.caller, tuple(node.text for node in elements(call.arguments))))

    def incoming_values(caller):
        if caller in sources:
            return {sources[caller].encode()}
        if caller in carriers:
            return {name.encode() for _, name in carriers[caller]}
        return {previous}

    pending = list(relays)
    downstream = defaultdict(set)
    for call in calls:
        if call.caller in relays and call.callee in relays:
            downstream[call.caller].add(call.callee)
    queued = set(pending)
    while pending:
        callee = pending.pop()
        queued.remove(callee)
        remaining = {
            (slot, name) for slot, name in carriers[callee]
            if all(arguments[slot] in incoming_values(caller) for caller, arguments in incoming[callee])
        }
        if not remaining:
            raise ValueError(f"no proven parameter at {callee}")
        if remaining != carriers[callee]:
            carriers[callee] = remaining
            jobs = downstream[callee] - queued
            queued.update(jobs)
            pending.extend(jobs)
    for caller, arguments in incoming[target]:
        if caller in sources or caller in carriers:
            if arguments[target_slot] not in incoming_values(caller):
                raise ValueError(f"{caller} does not forward the selected value")


def build_check(root, language, name, source, width, changed):
    suffix = "rs" if language == "rust" else "cpp"
    path = root / f"{name}.{suffix}"
    output = root / library_name(name)
    path.write_bytes(source)
    if language == "rust":
        command = ["rustc", "--edition", "2021", "--crate-name", "scope", "--crate-type", "cdylib", "-O"]
    else:
        library_flag = "-dynamiclib" if platform.system() == "Darwin" else "-shared"
        command = ["clang++", "-std=c++17", library_flag, "-fPIC", "-O2"]
    subprocess.run([*command, path, "-o", output], cwd=root, check=True, capture_output=True)
    return check_native(output, width, changed)


def encoded(value):
    return json.dumps(value, separators=(",", ":")).encode()


def calibrated(language, root, width, repeats):
    before = fixture(language, width)
    first = build_check(root, language, f"{language}-{width}-old", before, width, False)
    request = encoded(POLICY)
    durations = []
    for _ in range(repeats):
        start = perf_counter()
        policy = json.loads(request)
        after, receipt = solve(before, language, policy)
        verify(after, language, policy)
        durations.append(perf_counter() - start)
    expected = dict(added_parameters=2 * width, forwarded_calls=2 * width + 2,
                    fallback_calls=1, target_calls=width)
    if receipt != expected:
        raise ValueError(f"unexpected propagation scope: {receipt}")
    last = build_check(root, language, f"{language}-{width}-new", after, width, True)
    return dict(target_calls=width, results_before=first, results_after=last, prepared_request_bytes=len(request),
                prepared_receipt_bytes=len(encoded(receipt)), in_process_seconds=durations)


def rejects(language):
    scenarios = 0
    for options in (dict(conflict=True), dict(public_gap=True)):
        initial = fixture(language, 2, **options)
        try:
            solve(initial, language, POLICY)
        except ValueError as error:
            expected = "explicit different value" if "conflict" in options else "unselected public boundary"
            if expected not in str(error):
                raise
            scenarios += 1
        else:
            raise ValueError(f"{language} accepted {options}")
    current, _ = solve(fixture(language, 2), language, POLICY)
    faults = (
        (b"encode(value + 0, budget)", b"encode(value + 0, 7)", "does not forward the selected value"),
        (b"walk(depth, route, value, 7)", b"walk(depth, route, value, 8)", "no proven parameter"),
    )
    for old, new, expected in faults:
        if current.count(old) != 1:
            raise ValueError("the seeded regression is ambiguous")
        fault = current.replace(old, new)
        try:
            verify(fault, language, POLICY)
        except ValueError as error:
            if expected not in str(error):
                raise
            scenarios += 1
        else:
            raise ValueError(f"{language} accepted the seeded regression: {new!r}")
    return scenarios


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, nargs="+", default=(1, 20, 200))
    parser.add_argument("--repeats", type=int, default=7)
    args = parser.parse_args()
    if args.repeats < 1 or min(args.calls) < 1 or len(set(args.calls)) != len(args.calls):
        parser.error("select positive, distinct call counts and a positive repeat count")
    with TemporaryDirectory(prefix="mizume-source-flow-") as directory:
        root = Path(directory).resolve()
        languages = {
            language: dict(rejected=rejects(language),
                           cases=[calibrated(language, root, width, args.repeats) for width in args.calls])
            for language in ("rust", "cpp")
        }
    versions = {name: version(name) for name in ("tree-sitter", "tree-sitter-cpp", "tree-sitter-rust")}
    compilers = {name: subprocess.check_output([name, "--version"], text=True).splitlines()[0]
                 for name in ("rustc", "clang++")}
    print(json.dumps(dict(host=platform.platform(), python=platform.python_version(), versions=versions,
                          compilers=compilers, **languages), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
