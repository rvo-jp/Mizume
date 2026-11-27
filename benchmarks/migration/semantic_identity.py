"""Compare a persisted source-and-index policy with SPG identity across a rename and name reuse."""

import argparse
import ctypes
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name
from benchmarks.recovery.literal_repair_replay import call


DEFAULT = 3
MASK = 131
COLLISION = 97
TEST_INPUTS = (0, 3, 131, 257, 2**31, 2**32 - 1)
COMPATIBLE = "legacy_impl::entry"
REPLACEMENT = "engine::direct"
EXCEPTION = "client::exempt"
MODULE = "client"
MARKERS = dict(legacy="compat", replacement="direct", except_caller="exempt")


class Refusal(ValueError):
    pass


@dataclass
class Definition:
    name: str
    namespace: tuple
    node: dict
    body: dict
    marker: str | None

    @property
    def qualified(self):
        return "::".join((*self.namespace, self.name))


def span(node):
    locations = node["range"]
    end = locations["end"]
    if "offset" not in locations["begin"] or "offset" not in end:
        raise Refusal("unsupported_source_range")
    return locations["begin"]["offset"], end["offset"] + end["tokLen"]


def definitions(source, clang):
    ast = subprocess.run([clang, "-std=c++20", "-fsyntax-only", "-Xclang", "-ast-dump=json", "-x", "c++", "-"],
                         input=source, capture_output=True, check=True, timeout=30)
    namespaces = []

    def marker_of(node):
        markers = []
        for child in node.get("inner", []):
            if child["kind"] == "AnnotateAttr":
                start, end = span(child)
                marker = re.fullmatch(rb'clang::annotate\("policy:([a-z]+)"\)', source[start:end])
                if marker:
                    markers.append(marker[1].decode())
        if len(markers) > 1:
            raise Refusal("ambiguous_identity")
        return next(iter(markers), None)

    def visit(node, scope):
        kind = node["kind"]
        if kind == "NamespaceDecl":
            scope = (*scope, node["name"])
            if tag := marker_of(node):
                namespaces.append((tag, scope))
        elif kind == "FunctionDecl":
            bodies = [child for child in node.get("inner", []) if child["kind"] == "CompoundStmt"]
            if bodies:
                yield Definition(node["name"], scope, node, bodies[0], marker_of(node))
            return
        for child in node.get("inner", []):
            yield from visit(child, scope)

    return list(visit(json.loads(ast.stdout), ())), namespaces


def unwrap(node):
    while node["kind"] in ("ImplicitCastExpr", "ParenExpr"):
        node, = node["inner"]
    return node


def symbol(node):
    return unwrap(node).get("referencedDecl", {}).get("id")


def calls(node):
    if node["kind"] == "CallExpr":
        yield node
    for child in node.get("inner", []):
        yield from calls(child)


def repair_source(source, policy, clang, marker):
    definitions_now, namespaces = definitions(source, clang)
    field = "marker" if marker else "qualified"
    identities = policy["markers" if marker else "names"]
    chosen = {}
    for role, identity in identities.items():
        matches = [item for item in definitions_now if getattr(item, field) == identity]
        if len(matches) != 1:
            raise Refusal("ambiguous_identity")
        chosen[role] = matches[0]
    old, new = (chosen[role] for role in ("legacy", "replacement"))
    params = [child for child in old.node["inner"] if child["kind"] == "ParmVarDecl"]
    statements = old.body.get("inner", [])
    forwarded = list(calls(old.body))
    if len(params) != 1 or len(statements) != 1 or statements[0]["kind"] != "ReturnStmt" or len(forwarded) != 1:
        raise Refusal("delegation_mismatch")
    returned, = statements[0]["inner"]
    callee, *args = forwarded[0]["inner"]
    if (unwrap(returned) is not forwarded[0] or symbol(callee) != new.node["id"] or len(args) != 2
            or symbol(args[0]) != params[0]["id"] or unwrap(args[1])["kind"] != "IntegerLiteral"
            or int(unwrap(args[1])["value"]) != policy["default"]):
        raise Refusal("delegation_mismatch")
    controls = [chosen["except_caller"], *(item for item in definitions_now if item.qualified == "independent::outside")]
    if len(controls) != 2 or any(not any(symbol(site["inner"][0]) == old.node["id"] for site in calls(control.body))
                                 for control in controls):
        raise ValueError("a protected caller stopped using the old entry")
    if marker:
        scopes = [scope for tag, scope in namespaces if tag == policy["scope_marker"]]
        if len(scopes) != 1:
            raise Refusal("ambiguous_identity")
        scope, = scopes
    else:
        scope = (policy["namespace"],)

    changes = []
    for definition in definitions_now:
        if definition.namespace != scope or definition is chosen["except_caller"]:
            continue
        for call_site in calls(definition.body):
            callee, *args = call_site["inner"]
            if symbol(callee) != old.node["id"]:
                continue
            start, end = span(unwrap(callee))
            _, call_end = span(call_site)
            if len(args) != 1 or source[call_end - 1:call_end] != b")":
                raise Refusal("unsupported_source_range")
            changes.extend(((start, end, f"::{new.qualified}".encode()),
                            (call_end - 1, call_end - 1, f", {policy['default']}u".encode())))
    for start, end, replacement in sorted(changes, reverse=True):
        source = source[:start] + replacement + source[end:]
    return source, len(changes) // 2


def clients(count):
    yield from ((f"route_{index}", MODULE, "old", index) for index in range(count))
    yield "exempt", MODULE, "old", 0
    yield "different", MODULE, "decoy", 0
    yield "outside", "independent", "old", 0
    yield "late", MODULE, "new", 0


def cpp_source(count):
    source = f'''using U = unsigned int;
namespace engine {{
[[clang::annotate("policy:direct")]] U direct(U word, U delta) {{ return (word ^ {MASK}u) + delta; }}
}}
namespace legacy_impl {{
[[clang::annotate("policy:compat")]] U entry(U word) {{ return ::engine::direct(word, {DEFAULT}u); }}
}}
namespace alt_impl {{
U entry(U word) {{ return word + {COLLISION}u; }}
}}
namespace [[clang::annotate("policy:scope")]] {MODULE} {{}}
'''
    targets = dict(old="::legacy_impl::entry", new="::engine::direct", decoy="::alt_impl::entry")
    for name, module, target, offset in clients(count):
        suffix = f", {DEFAULT}u" if target == "new" else ""
        tag = '[[clang::annotate("policy:exempt")]] ' if name == "exempt" else ""
        source += f"namespace {module} {{ {tag}U {name}(U w) {{ return {targets[target]}(w + {offset}u{suffix}); }} }}\n"
        source += f'extern "C" U observe_{name}(U word) {{ return ::{module}::{name}(word); }}\n'
    return source.encode()


def grade(library, count):
    image = ctypes.CDLL(str(library))
    observed = []
    for name, _, target, offset in clients(count):
        function = getattr(image, f"observe_{name}")
        function.argtypes = (ctypes.c_uint32,)
        function.restype = ctypes.c_uint32
        for value in TEST_INPUTS:
            word = (value + offset) % 2**32
            expected = (word + COLLISION if target == "decoy" else (word ^ MASK) + DEFAULT) % 2**32
            actual = function(value)
            if actual != expected:
                raise ValueError((name, value, expected, actual))
            observed.append(actual)
    return observed


def build_cpp(clang, source, library):
    subprocess.run([clang, "-std=c++20", "-O2", *SHARED_COMPILER_OPTIONS, source, "-o", library],
                   check=True, capture_output=True, timeout=60)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def accept_source(project, candidate, expected, clang, library, count):
    if digest(project.read_bytes()) != expected:
        raise Refusal("stale_revision")
    with tempfile.TemporaryDirectory(dir=project.parent) as directory:
        stage = Path(directory)
        staged = stage / project.name
        image = stage / library.name
        staged.write_bytes(candidate)
        build_cpp(clang, staged, image)
        observed = grade(image, count)
        if digest(project.read_bytes()) != expected:
            raise Refusal("saved_snapshot_changed")
        staged.replace(project)
        image.replace(library)
        return observed


def check(code, fn):
    try:
        fn()
    except Refusal as issue:
        if str(issue) == code:
            return
        raise
    raise ValueError(f"expected {code}")


def cpp_trials(directory, clang, count):
    directory.mkdir()
    project = directory / "solution.cpp"
    original = cpp_source(count)
    project.write_bytes(original)
    policy = dict(markers=MARKERS, scope_marker="scope", default=DEFAULT)
    names = dict(namespace=MODULE, default=DEFAULT,
                 names=dict(legacy=COMPATIBLE, replacement=REPLACEMENT, except_caller=EXCEPTION))
    policy_file = directory / "approved.json"
    policy_file.write_text(json.dumps(policy, sort_keys=True))

    def migrate(name, candidate, expected, moves):
        start = time.monotonic()
        policy = json.loads(policy_file.read_bytes())
        changed, rewrites = repair_source(candidate, policy, clang, marker=True)
        if rewrites != moves or repair_source(changed, policy, clang, marker=True)[1] != 0:
            raise ValueError("the rewritten source does not enforce the persisted scope")
        observations = accept_source(project, changed, digest(expected), clang, directory / library_name(name), count)
        return dict(rewrites=rewrites, seconds=round(time.monotonic() - start, 6), checks=len(observations))

    name_result, initial_name_count = repair_source(original, names, clang, marker=False)
    if initial_name_count != count:
        raise ValueError("the names must work before the reuse")
    initial = migrate("initial", original, original, count)
    if project.read_bytes() != name_result:
        raise ValueError("the initial solutions differ")
    before = project.read_bytes()
    renamed = before.replace(b"legacy_impl", b"bridge_impl").replace(b"alt_impl", b"legacy_impl")
    renamed = renamed.replace(b'namespace client {', b'namespace audience {').replace(b'::client::', b'::audience::')
    renamed = renamed.replace(b'[[clang::annotate("policy:scope")]] client',
                              b'[[clang::annotate("policy:scope")]] audience')
    renamed = renamed.replace(f"U late(U w) {{ return ::engine::direct(w + 0u, {DEFAULT}u); }}".encode(),
                              b"U late(U w) { return ::bridge_impl::entry(w + 0u); }")
    if b"U late(U w) { return ::bridge_impl::entry" not in renamed:
        raise ValueError("the second phase must add a stale call")
    check("ambiguous_identity", lambda: repair_source(renamed, names, clang, marker=False))
    moved_scope = dict(names, namespace="audience", names=dict(names["names"], except_caller="audience::exempt"))
    check("delegation_mismatch", lambda: repair_source(renamed, moved_scope, clang, marker=False))
    duplicate = renamed.replace(b"U entry(U word) { return word +",
                                b'[[clang::annotate("policy:compat")]] U entry(U word) { return word +')
    check("ambiguous_identity", lambda: repair_source(duplicate, policy, clang, marker=True))
    unmarked = renamed.replace(b'[[clang::annotate("policy:scope")]] ', b'')
    check("ambiguous_identity", lambda: repair_source(unmarked, policy, clang, marker=True))
    after = migrate("renamed", renamed, before, 1)
    stale = project.read_bytes()
    later = stale + b"\n// A concurrent update.\n"
    project.write_bytes(later)
    stale_library = directory / library_name("stale")
    check("stale_revision", lambda: accept_source(project, stale, digest(stale), clang, stale_library, count))
    if project.read_bytes() != later or stale_library.exists():
        raise ValueError("stale publication overwrote the concurrent edit")
    return dict(initial=initial, renamed=after, name_after_rename="ambiguous_identity",
                reused_name_after_scope_update="delegation_mismatch",
                duplicate_marker="ambiguous_identity", missing_scope_marker="ambiguous_identity",
                stale="stale_revision", policy_bytes=policy_file.stat().st_size, source_markers=len(MARKERS) + 1)


def spg_trials(directory, binary, count):
    directory.mkdir()
    project = directory / "solution.spg.json"
    e = GraphEdits()
    word, delta = e.parameters(("word", "delta"))
    mixed = e.binary("bit_xor", e.read(word), e.integer(MASK))
    new = e.function("direct", [word, delta], e.binary("add", mixed, e.read(delta)))
    word, = e.parameters(("word",))
    old = e.function("entry", [word], e.node("call", function=new, args=[e.read(word), e.integer(DEFAULT)]))
    word, = e.parameters(("word",))
    decoy = e.function("entry", [word], e.binary("add", e.read(word), e.integer(COLLISION)))

    def module(name, members):
        return dict(kind="module", name=name, functions=members, exports=members)

    e.node(**module("engine", [new]))
    historical_name = module("legacy_impl", [old])
    original = e.node(**historical_name)
    decoy_name = module("alt_impl", [decoy])
    collision = e.node(**decoy_name)
    selected, independent = [], []
    functions = dict(old=old, new=new, decoy=decoy)
    sites = {}
    for name, scope, target, offset in clients(count):
        word, = e.parameters(("word",))
        adjusted = e.binary("add", e.read(word), e.integer(offset))
        args = [adjusted, e.integer(DEFAULT)] if target == "new" else [adjusted]
        site = e.node("call", function=functions[target], args=args)
        sites[name] = site
        function = e.function(name, [word], site)
        (selected if scope == MODULE else independent).append(function)
        export = e.node("c_export", symbol=f"observe_{name}", function=function,
                        signature=dict(params=["u32"], returns="u32"))
        if name == "late":
            late_call, late_word, late_delta = site, *args
        elif name == "exempt":
            exception = function
            e.node("requirement", statement="A retained native example exercises the old ABI", retained=True,
                   targets=[export], inputs=[0], expected_result=MASK + DEFAULT)
    scope = e.node(**module(MODULE, selected))
    e.node(**module("independent", independent))
    e.node("requirement", statement="The legacy entry supplies the approved default", retained=True,
           targets=[old], delegation=dict(function=new, default=DEFAULT))
    e.commit(binary, project)

    def request(revision, name, edits, code=None):
        library = directory / library_name(name)
        before = project.read_bytes()
        start = time.monotonic()
        reply, report = call(binary, project, "deliver", dict(revision=revision, artifact="dylib",
                                                               output=library.name, edits=edits))
        if code:
            if (not reply["isError"] or report["diagnostics"][0]["code"] != code
                    or project.read_bytes() != before or library.exists()):
                raise ValueError(report)
            return
        if reply["isError"] or report["artifact"]["status"] != "published":
            raise ValueError(report)
        nodes = json.loads(project.read_bytes())["nodes"]
        for caller, target in (("exempt", old), ("outside", old), ("different", decoy), ("late", new)):
            if nodes[str(sites[caller])]["function"] != target:
                raise ValueError(f"the transaction changed the binding of {caller}")
        updated, = (edit["updated_calls"] for edit in report["refactorings"] if "updated_calls" in edit)
        observations = grade(library, count)
        return dict(rewrites=updated, seconds=round(time.monotonic() - start, 6), checks=len(observations))

    rule = dict(kind="requirement", statement="Prefer the explicit default in client code", retained=True,
                targets=[old], forbid_calls=dict(modules=[scope], except_callers=[exception]))
    repair = dict(op="enforce_call_scope", requirement=e.next_id)
    initial = request(1, "initial", [dict(op="insert", node=rule), repair])
    renamed_edits = [
        dict(op="replace", id=original, node=dict(historical_name, name="bridge_impl")),
        dict(op="replace", id=collision, node=dict(decoy_name, name="legacy_impl")),
        dict(op="replace", id=scope, node=module("audience", selected)),
        dict(op="replace", id=late_call, node=dict(kind="call", function=old, args=[late_word])),
        dict(op="remove", id=late_delta),
    ]
    request(2, "without-repair", renamed_edits, "forbidden_call")
    renamed = request(2, "renamed", [*renamed_edits, repair])
    request(2, "stale", [repair], "stale_revision")
    if initial["rewrites"] != count or renamed["rewrites"] != 1:
        raise ValueError((initial, renamed))
    return dict(initial=initial, renamed=renamed, no_repair="forbidden_call", stale="stale_revision")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--clang", default="clang++")
    parser.add_argument("--callers", type=int, default=10)
    args = parser.parse_args()
    if args.callers < 1:
        parser.error("callers must be positive")
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        source = cpp_trials(root / "source", args.clang, args.callers)
        mizume = spg_trials(root / "graph", args.binary.resolve(), args.callers)
    print(json.dumps(dict(callers=args.callers, inputs=TEST_INPUTS, source=source, mizume=mizume), indent=2))


if __name__ == "__main__":
    main()
