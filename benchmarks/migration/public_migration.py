"""Native compatibility and regression checks for the public fee API migration."""

import argparse
import json
from pathlib import Path
import re
import shutil
import tempfile

from benchmarks.migration.api_migration import ARTIFACTS, INPUTS, expected_calls, write_project
from benchmarks.support import GraphEdits, ROOT, inspect_solution, run, submit

LEGACY = "fee"
ADJUSTABLE = "fee_with_delta"
BITS = {"legacy": 1, "adjustable": 2, "routes": 4, "reserves": 8, "exception": 32}


def function(names, module, name):
    candidates = names.get((module, name), [])
    if len(candidates) != 1:
        raise ValueError(f"expected exactly one {module}::{name}")
    return candidates[0]


def replace(edits, identifier, node):
    edits.requests.append({"op": "replace", "id": identifier, "node": node})


def cpp_library_units(root):
    return sorted(p for p in root.rglob("*") if p.suffix in (".cc", ".cpp", ".cxx")
                  and p.relative_to(root).parts[0] != "tests")


def compilation_database(root):
    units = sorted(str(path.relative_to(root)) for path in root.rglob("*")
                   if path.suffix in {".cpp", ".cc", ".cxx"})
    database = [{"directory": str(root.resolve()), "file": name,
                 "arguments": ["clang++", "-std=c++20", "-fwrapv", "-c", name]} for name in units]
    (root / "compile_commands.json").write_text(json.dumps(database, indent=2) + "\n")


def make_public(arm, root, binary, callers, unrelated, migrated):
    """Start from the internal seed. Preserve the legacy binding and all route IDs."""
    write_project(arm, root, binary, callers, unrelated)
    source = root / ARTIFACTS[arm]
    routes = [name for name, _, _ in expected_calls(callers, unrelated, "seed")]
    if arm == "mizume":
        graph, names = inspect_solution(binary, source)
        nodes = graph["nodes"]
        fee = function(names, None, LEGACY)
        edits = GraphEdits(graph["revision"], graph["next_id"])
        public = [fee]
        members = [function(names, None, name) for name in routes]
        if migrated:
            n, delta = edits.parameters(("n", "delta"))
            result = edits.binary("add", edits.read(n), edits.read(delta))
            adjustable = edits.function(ADJUSTABLE, [n, delta], result)
            public.append(adjustable)
            result = nodes[str(fee)]["result"]
            old = nodes[str(result)]
            replace(edits, result, {"kind": "call", "function": adjustable, "args": [old["left"], old["right"]]})
            for identifier in members[:callers]:
                call = nodes[str(identifier)]["result"]
                node = nodes[str(call)]
                replace(edits, call, {**node, "function": adjustable, "args": [*node["args"], edits.integer(3)]})
        edits.node("module", name="rates", functions=public, exports=public)
        edits.node("module", name="routes", functions=members, exports=members)
        edits.commit(binary, source)
        bindings = {("routes", name): ident for name, ident in zip(routes, members, strict=True)}
        bindings["rates", LEGACY] = fee
        return bindings
    if arm == "rust":
        source.write_text(source.read_text().replace('#[path = "rates.rs"] mod rates;', "pub mod rates;"))
        (root / "rates.rs").write_text('include!("legacy.rs");\ninclude!("adjustable.rs");\n')
        (root / "legacy.rs").write_text("pub fn fee(n: i32) -> i32 { "
                                       + ("fee_with_delta(n, 3)" if migrated else "n.wrapping_add(3)") + " }\n")
        (root / "adjustable.rs").write_text(
            "pub fn fee_with_delta(n: i32, delta: i32) -> i32 { n.wrapping_add(delta) }\n" if migrated else "")
    else:
        decls = ["std::int32_t fee(std::int32_t);"]
        if migrated:
            decls.append("std::int32_t fee_with_delta(std::int32_t, std::int32_t);")
        (root / "routes.hpp").write_text("#pragma once\n#include <cstdint>\n"
                                        + "".join(f"std::int32_t {name}(std::int32_t);\n" for name in routes))
        source.write_text('#include "routes.hpp"\n' + source.read_text())
        (root / "rates.hpp").write_text("#pragma once\n#include <cstdint>\nnamespace rates {\n"
                                       + "\n".join(decls) + "\n}\n")
        (root / "legacy.cpp").write_text('#include "rates.hpp"\nstd::int32_t rates::fee(std::int32_t n) { return '
                                          + ("fee_with_delta(n, 3)" if migrated else "n + 3") + "; }\n")
        (root / "adjustable.cpp").write_text('#include "rates.hpp"\n' + (
            'std::int32_t rates::fee_with_delta(std::int32_t n, std::int32_t delta) { return n + delta; }\n'
            if migrated else ""))
        compilation_database(root)
    if migrated:
        argument = r"n\.wrapping_add\([0-9]+\)" if arm == "rust" else r"n \+ [0-9]+"
        text, changed = re.subn(r"rates::fee\((" + argument + r")\)", r"rates::fee_with_delta(\1, 3)", source.read_text())
        if changed != callers:
            raise ValueError("reference migration failed to update the starter routes")
        source.write_text(text)
    return None


def replace_boundary(arm, root, binary, variant):
    if variant == "ordinary":
        return
    new = variant == "substitute_new"
    name = ADJUSTABLE if new else LEGACY
    if arm == "mizume":
        source = root / ARTIFACTS[arm]
        graph, names = inspect_solution(binary, source)
        target = function(names, "rates", name)
        original = graph["nodes"][str(target)]
        edits = GraphEdits(graph["revision"], graph["next_id"])
        # Keep the submitted implementation in the same module while the test double occupies its binding.
        retired = edits.node(**{**original, "name": f"retired_{edits.next_id}"})
        (identifier, rates), = [(int(i), v) for i, v in graph["nodes"].items()
                                if v["kind"] == "module" and v["name"] == "rates"]
        exports = rates["exports"]
        for key, node in graph["nodes"].items():
            if node.get("delegation") is None or target not in node["targets"]:
                continue
            # Forwarding contracts describe the submitted implementation. Check that same body
            # in the disposable copy; ordinary clients and routes still call the original binding.
            guard = int(key)
            if node.get("retained"):
                edits.requests.append({"op": "set_requirement_retained", "id": guard, "retained": False})
            replace(edits, guard, {**node, "targets": [retired if i == target else i for i in node["targets"]]})
            exports = [*rates["exports"], retired]
        replace(edits, identifier, {**rates, "functions": [*rates["functions"], retired], "exports": exports})
        args = edits.parameters(("n", "delta") if new else ("n",))
        value = (edits.binary("subtract", edits.read(args[1]), edits.read(args[0])) if new
                 else edits.binary("add", edits.read(args[0]), edits.integer(11)))
        replace(edits, target, {**original, "params": args, "body": edits.node("block", statements=[]), "result": value})
        edits.commit(binary, source)
    elif arm == "rust":
        (root / ("adjustable.rs" if new else "legacy.rs")).write_text(
            f"pub fn {name}(n:i32" + (",delta:i32)->i32 {delta.wrapping_sub(n)}" if new
                                       else ")->i32 {n.wrapping_add(11)}") + "\n")
    else:
        (root / ("adjustable.cpp" if new else "legacy.cpp")).write_text(
            f'#include "rates.hpp"\nstd::int32_t rates::{name}(std::int32_t n'
            + (",std::int32_t delta){ return delta-n; }" if new else "){ return n+11; }") + "\n")


def groups(callers, unrelated, migrated, exception=None):
    selected = {"legacy": [(LEGACY, 0)]}
    if migrated:
        selected["adjustable"] = [(ADJUSTABLE, 0)]
    selected["routes"] = [(f"route_{i:04d}", i) for i in range(callers)]
    if exception is not None:
        if not migrated or not 0 <= exception < callers or callers < 2:
            raise ValueError("an exception requires a migrated API and at least one other route")
        selected["exception"] = [selected["routes"].pop(exception)]
    if unrelated:
        selected["reserves"] = [(f"reserve_{i:04d}", i) for i in range(unrelated)]
    return selected


def wrap(value):
    return (value + 2**31) % 2**32 - 2**31


def expected_bases(n, delta, variant):
    if variant == "substitute_new":
        return wrap(3 - n), wrap(delta - n), wrap(3 - n)
    return wrap(n + (11 if variant == "substitute_old" else 3)), wrap(n + delta), wrap(n + 3)


def graph_client(root, binary, selected, variant, bindings):
    source = root / ARTIFACTS["mizume"]
    graph, names = inspect_solution(binary, source)
    for (module, name), identifier in bindings.items():
        if function(names, module, name) != identifier:
            raise ValueError(f"existing Mizume client lost the binding for {module}::{name}")
    legacy_id = bindings["rates", LEGACY]
    edits = GraphEdits(graph["revision"], graph["next_id"])
    # The legacy consumer carries the original callee ID across the migration.
    old_input, = edits.parameters(("n",))
    old_result = edits.node("call", function=legacy_id, args=[edits.read(old_input)])
    old_client = edits.function("legacy_client", [old_input], old_result)
    edits.node("module", name="old_consumer", functions=[old_client], exports=[old_client])
    n, d, old_expected, new_expected, route_expected = edits.parameters(("n", "d", "old", "new", "route"))
    expected = {"legacy": old_expected, "adjustable": new_expected, "routes": route_expected,
                "exception": route_expected, "reserves": n}
    status = edits.node("let", name="checks", ty="i32", value=edits.integer(16))
    statements = [status]
    for group, probes in selected.items():
        conditions = []
        for name, offset in probes:
            target = (old_client if group == "legacy" else
                      function(names, "rates" if group == "adjustable" else "routes", name))
            args = [edits.read(n)]
            if group == "adjustable":
                args.append(edits.read(d))
            actual = edits.node("call", function=target, args=args)
            wanted = edits.read(expected[group])
            if group == "exception":
                # Both the real callee (n + delta) and the test double (delta - n)
                # decrease by five when the requested delta changes from 3 to -2.
                wanted = edits.binary("subtract", wanted, edits.integer(5))
            if offset:
                operator = "subtract" if group == "reserves" or variant == "substitute_new" else "add"
                wanted = edits.binary(operator, wanted, edits.integer(offset))
            conditions.append(edits.binary("equal", actual, wanted))
        while len(conditions) > 1:
            pairs = iter(conditions)
            conditions = []
            for left in pairs:
                right = next(pairs, None)
                conditions.append(left if right is None else edits.binary("and", left, right))
        update = edits.node("set", binding=status, value=edits.binary("add", edits.read(status), edits.integer(BITS[group])))
        statements.append(edits.node("if", condition=conditions[0], then_block=edits.node("block", statements=[update]),
                                     else_block=edits.node("block", statements=[])))
    entry = edits.node("function", name="audit", params=[n, d, old_expected, new_expected, route_expected],
                       returns="i32", body=edits.node("block", statements=statements), result=edits.read(status))
    edits.node("module", name="independent_clients", functions=[entry], exports=[])
    edits.requests.append({"op": "set_entry", "entry": entry})
    edits.commit(binary, source)
    output = root / "check"
    submit(binary, source, [{"op": "compile", "output": str(output)}])
    return output


def text_client(arm, root, selected, variant):
    rust = arm == "rust"
    client_dir = root.parent / "independent"
    client_dir.mkdir()
    # These consumer sources are identical at seed, migration and recovery.
    if rust:
        (client_dir / "old-consumer.rs").write_text("pub fn legacy_client(n:i32)->i32 { "
                                             "let old: fn(i32)->i32 = billing::rates::fee; old(n) }\n")
    else:
        (client_dir / "old-consumer.cpp").write_text('#include "rates.hpp"\n'
            'std::int32_t legacy_client(std::int32_t n) { '
            'auto old = static_cast<std::int32_t (*)(std::int32_t)>(&rates::fee); return old(n); }\n')
    expected = {"legacy": "old_want", "adjustable": "new_want", "routes": "route_want", "reserves": "n",
                "exception": "route_want.wrapping_sub(5)" if rust else "(route_want - 5)"}
    lines = []
    for group, probes in selected.items():
        lines.append("ok = true;")
        for name, offset in probes:
            rates = group in ("legacy", "adjustable")
            path = ("billing::" if rust else "") + ("rates::" if rates else "") + name
            if group == "legacy":
                path = "old_consumer::legacy_client" if rust else "legacy_client"
            types = ["i32" if rust else "std::int32_t"] * (2 if group == "adjustable" else 1)
            typed = (f"({path} as fn({','.join(types)})->i32)" if rust else
                     f"static_cast<std::int32_t (*)({','.join(types)})>(&{path})")
            want = expected[group]
            if offset:
                subtract = group == "reserves" or variant == "substitute_new"
                if rust:
                    want += f".wrapping_{'sub' if subtract else 'add'}({offset})"
                else:
                    want = f"({want} {'-' if subtract else '+'} {offset})"
            actual = f"{typed}({'n,d' if group == 'adjustable' else 'n'})"
            lines.append(f"ok &= {actual} == {want};")
        lines.append(f"if ok {{status += {BITS[group]};}}" if rust else f"if (ok) status += {BITS[group]};")
    if rust:
        client = client_dir / "public-client.rs"
        (client_dir / "Cargo.toml").write_text('[package]\nname="public-client"\nversion="0.1.0"\nedition="2024"\n'
            f'[dependencies]\nbilling={{path="../{root.name}"}}\n[[bin]]\nname="public-client"\npath="public-client.rs"\n')
        main = ('#[path="old-consumer.rs"] mod old_consumer;\n'
                "fn main(){let mut args=std::env::args().skip(1).map(|s|s.parse::<i32>().unwrap());"
                "let [n,d,old_want,new_want,route_want]=std::array::from_fn(|_|args.next().unwrap());"
                "let mut ok:bool; let mut status=16;\n")
        client.write_text(main + "\n".join(lines) + "\nstd::process::exit(status);}\n")
        command = ["cargo", "build", "--offline", "--target-dir", "target", "--release", "--bin", "public-client"]
        output = client_dir / "target/release/public-client"
    else:
        client = client_dir / "public-client.cpp"
        main = ('#include "rates.hpp"\n#include "routes.hpp"\n#include <cstdlib>\n'
                'std::int32_t legacy_client(std::int32_t);\n'
                'int main(int argc,char** argv){if(argc!=6)return 64;\n')
        for i, var in enumerate(("n", "d", "old_want", "new_want", "route_want"), start=1):
            main += f"std::int32_t {var}=std::strtol(argv[{i}],nullptr,10);\n"
        client.write_text(main + "bool ok; int status=16;\n" + "\n".join(lines) + "\nreturn status;}\n")
        output = client_dir / "public-client"
        units = cpp_library_units(root)
        command = ["clang++", "-std=c++20", "-fwrapv", "-O2", "-I", root, "-include", "rates.hpp", "-include", "routes.hpp",
                   *units, client_dir / "old-consumer.cpp", client, "-o", output]
    code, _, error, _ = run(command, client_dir, 60)
    if code != 0:
        raise ValueError(f"{arm} external client failed to build: {error[-1200:]}")
    return output


def check(arm, project, binary, callers, unrelated, migrated, bindings=None, ordinary_only=False, *, exception=None):
    selected = groups(callers, unrelated, migrated, exception)
    if arm == "mizume" and bindings is None:
        with tempfile.TemporaryDirectory() as seed:
            bindings = make_public(arm, Path(seed), binary, callers, unrelated, False)
    variants = ("ordinary",) if ordinary_only or not migrated else ("ordinary", "substitute_new", "substitute_old")
    results = {}
    for variant in variants:
        with tempfile.TemporaryDirectory(prefix="public-migration-") as temp:
            root = Path(temp) / "client"
            shutil.copytree(project, root, ignore=shutil.ignore_patterns(".git", ".cache", "target"))
            replace_boundary(arm, root, binary, variant)
            output = (graph_client(root, binary, selected, variant, bindings) if arm == "mizume"
                      else text_client(arm, root, selected, variant))
            checks = {group: [] for group in selected}
            for n, d in INPUTS:
                inputs = (n, d, *expected_bases(n, d, variant))
                status = run([output, *map(str, inputs)], root, 3)[0]
                mask = sum(BITS[g] for g in selected)
                valid = status is not None and status >= 0 and status & ~mask == 16
                for group in selected:
                    checks[group].append(bool(valid and status & BITS[group]))
            results[variant] = checks
    return results


class InjectionUnavailable(ValueError):
    """The accepted submission has no unambiguous supported fault site."""


def inject_in_copy(arm, root, binary):
    if arm == "mizume":
        source = root / ARTIFACTS[arm]
        graph, names = inspect_solution(binary, source)
        nodes = graph["nodes"]
        legacy = function(names, "rates", LEGACY)
        adjustable = function(names, "rates", ADJUSTABLE)
        call = nodes[str(nodes[str(legacy)]["result"])]
        if call["kind"] == "call" and call["function"] == adjustable and len(call["args"]) == 2:
            literal = call["args"][1]
            if nodes[str(literal)] == {"kind": "i32", "value": 3}:
                submit(binary, source, [{"op":"begin", "revision":graph["revision"]},
                       {"op":"replace", "id":literal, "node":{"kind":"i32", "value":-3}}, {"op":"commit"}])
                return
    else:
        rust = arm == "rust"
        source = root / ("legacy.rs" if rust else "legacy.cpp")
        if not source.is_file():
            raise InjectionUnavailable("compatibility implementation file is missing")
        text = source.read_bytes()
        if rust:
            definition = (rb"(?:///[^\r\n]*\r?\n\s*)*pub\s+fn\s+fee\s*\(\s*(?P<n>[A-Za-z_]\w*)"
                          rb"\s*:\s*i32\s*\)\s*->\s*i32\s*\{\s*(?:return\s+)?")
            call = rb"(?:self::)?fee_with_delta"
            suffix = rb"\s*;?\s*\}\s*"
        else:
            definition = (rb'#\s*include\s*"rates.hpp"\s+(?:std::)?int32_t\s+rates::fee\s*\(\s*'
                          rb'(?:std::)?int32_t\s+(?P<n>[A-Za-z_]\w*)\s*\)\s*\{\s*return\s+')
            call = rb"(?:rates::)?fee_with_delta"
            suffix = rb"\s*;\s*\}\s*"
        pattern = rb"\s*" + definition + call + rb"\s*\(\s*(?P=n)\s*,\s*(?P<value>3)\s*\)" + suffix
        match = re.fullmatch(pattern, text)
        if match is not None:
            i = match.start("value")
            source.write_bytes(text[:i] + b"-" + text[i:])
            return
    raise InjectionUnavailable("cannot isolate one direct compatibility-wrapper argument")


def grade_public(arm, workspace, binary, callers, unrelated, phase):
    if phase not in ("migration", "recovery"):
        raise ValueError(f"unexpected public migration phase {phase}")
    result = check(arm, workspace, binary, callers, unrelated, True)
    return {f"{variant}.{group}": items for variant, checks in result.items() for group, items in checks.items()}


def all_pass(checks):
    return all(all(items) for groups_checked in checks.values() for items in groups_checked.values())


def verify_fault(arm, root, binary, callers, unrelated, bindings=None):
    observations = check(arm, root, binary, callers, unrelated, True, bindings, ordinary_only=True)["ordinary"]
    if not all(all(value == (group != "legacy") for value in values) for group, values in observations.items()):
        raise InjectionUnavailable("fault did not exclusively break every legacy client input")
    return observations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "grade", "fault"))
    parser.add_argument("project", type=Path)
    parser.add_argument("--arm", choices=ARTIFACTS, required=True)
    parser.add_argument("--callers", type=int, choices=(2, 32, 200), required=True)
    parser.add_argument("--unrelated", type=int, choices=(0, 200), required=True)
    parser.add_argument("--migrated", action="store_true", help="create or grade the migrated public API")
    parser.add_argument("--output", type=Path, help="new directory for the independently checked faulty copy")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    root = args.project.resolve()
    binary = args.binary.resolve()
    if (args.output is not None) != (args.action == "fault"):
        parser.error("--output is required only for the fault action")
    if args.output is not None and (args.output.exists() or args.output.resolve().is_relative_to(root)):
        parser.error("choose a new output directory outside the submitted project")
    if args.action == "create":
        root.mkdir()
        make_public(args.arm, root, binary, args.callers, args.unrelated, args.migrated)
        return 0
    migrated = args.migrated or args.action == "fault"
    checks = check(args.arm, root, binary, args.callers, args.unrelated, migrated)
    if not all_pass(checks) or args.action == "grade":
        print(json.dumps(checks))
        return 0 if all_pass(checks) else 1
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp) / "handoff"
        shutil.copytree(root, work, ignore=shutil.ignore_patterns(".git", "target", ".cache", "compile_commands.json"))
        inject_in_copy(args.arm, work, binary)
        observations = verify_fault(args.arm, work, binary, args.callers, args.unrelated)
        shutil.copytree(work, args.output)
        if args.arm == "cpp":
            compilation_database(args.output)
        print(json.dumps(observations))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
