"""Create matched API migration projects and independently grade their native behavior."""

import argparse
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.agents.compare import ARTIFACTS, MATCH_EXIT, ROOT, build_case, inspect_solution, run, submit
from benchmarks.agents.workloads import Case


COMPARISON_MODEL = "gpt-6.2-sol"
PHASES = ("seed", "uniform", "exception")
INPUTS = ((0, 1), (17, -2), (-23, 9), (-2**31, 2**31 - 1), (2**31 - 1, -2**31))


class GraphEdits:
    def __init__(self, revision=0, next_id=1):
        self.requests = [{"op": "begin", "revision": revision}]
        self.next_id = next_id

    def node(self, kind, **fields):
        identifier = self.next_id
        self.next_id += 1
        self.requests.append({"op": "insert", "node": {"kind": kind, **fields}})
        return identifier

    def integer(self, value):
        return self.node("i32", value=value)

    def read(self, binding):
        return self.node("read", binding=binding)

    def binary(self, op, left, right):
        return self.node("binary", op=op, left=left, right=right)

    def parameters(self, names):
        return [self.node("parameter", name=name, ty="i32") for name in names]

    def function(self, name, params, result):
        return self.node("function", name=name, params=params, body=self.node("block", statements=[]),
                         returns="i32", result=result)

    def byte_fold(self, name, step, state_type="i32"):
        seed = self.node("parameter", name="seed", ty=state_type)
        data = self.node("parameter", name="data", ty="byte_view")
        state = self.node("let", name="state", ty=state_type, value=self.read(seed))
        offset = self.node("let", name="offset", ty="size", value=self.node("size", value=0))
        length = self.node("view_len", view=self.read(data))
        condition = self.binary("size_less_than", self.read(offset), length)
        byte = self.node("view_byte", view=self.read(data), index=self.read(offset))
        invocation = dict(kind="call", function=step, args=[self.read(state), byte])
        call_id = self.node(**invocation)
        update = self.node("set", binding=state, value=call_id)
        one = self.node("size", value=1)
        advance = self.node("set", binding=offset, value=self.binary("size_add", self.read(offset), one))
        repeat = self.node("while", condition=condition, body=self.node("block", statements=[update,advance]))
        function = self.node("function", name=name, params=[seed,data], returns=state_type,
                              body=self.node("block", statements=[state,offset,repeat]), result=self.read(state))
        return function, call_id, invocation, one

    def commit(self, binary, source):
        submit(binary, source, [*self.requests, {"op": "commit"}])


def write_project(arm, root, binary, callers, unrelated, phase="seed"):
    """Reference answers use the same project layout. Agent trials receive only seed."""
    changed = phase != "seed"
    source = root / ARTIFACTS[arm]
    graph = GraphEdits()
    fee_args = graph.parameters(("n", "delta") if changed else ("n",))
    default = graph.read(fee_args[1]) if changed else graph.integer(3)
    fee = graph.function("fee", fee_args, graph.binary("add", graph.read(fee_args[0]), default))
    rust = ['#[path = "rates.rs"] mod rates;']
    cpp = ['#include "rates.hpp"']
    for group, count in (("route", callers), ("reserve", unrelated)):
        for i in range(count):
            name = f"{group}_{i:04d}"
            n, = graph.parameters(("n",))
            if group == "route":
                args = [graph.binary("add", graph.read(n), graph.integer(i))]
                suffix = ""
                if changed:
                    delta = -2 if phase == "exception" and i == callers - 1 else 3
                    args.append(graph.integer(delta))
                    suffix = f", {delta}"
                expr = graph.node("call", function=fee, args=args)
                rs, cc = f"rates::fee(n.wrapping_add({i}){suffix})", f"rates::fee(n + {i}{suffix})"
            else:
                expr = graph.binary("subtract", graph.read(n), graph.integer(i))
                rs, cc = f"n.wrapping_sub({i})", f"n - {i}"
            graph.function(name, [n], expr)
            rust.append(f"pub fn {name}(n: i32) -> i32 {{ {rs} }}")
            cpp.append(f"std::int32_t {name}(std::int32_t n) {{ return {cc}; }}")
    if arm == "mizume":
        graph.commit(binary, source)
    elif arm == "rust":
        source.write_text("\n".join(rust) + "\n")
        (root / "rates.rs").write_text(
            f"pub(super) fn fee(n: i32{', delta: i32' if changed else ''}) -> i32 "
            f"{{ n.wrapping_add({'delta' if changed else '3'}) }}\n")
        (root / "Cargo.toml").write_text('[package]\nname="billing"\nversion="0.1.0"\nedition="2024"\n'
                                        '[lib]\npath="solution.rs"\n')
    else:
        source.write_text("\n".join(cpp) + "\n")
        (root / "rates.hpp").write_text(
            '#pragma once\n#include <cstdint>\nnamespace rates {\n'
            f"inline std::int32_t fee(std::int32_t n{', std::int32_t delta' if changed else ''}) "
            f"{{ return n + {'delta' if changed else '3'}; }}\n}}\n")
        (root / "compile_commands.json").write_text(json.dumps([{
            "directory": str(root.resolve()), "file": source.name,
            "arguments": ["clang++", "-std=c++20", "-fwrapv", "-c", source.name],
        }], indent=2) + "\n")


def expected_calls(callers, unrelated, phase):
    """Name, offset to n, fee argument. None denotes an unrelated return of n + offset."""
    for i in range(callers):
        yield f"route_{i:04d}", i, -2 if phase == "exception" and i == callers - 1 else 3
    for i in range(unrelated):
        yield f"reserve_{i:04d}", -i, None


def graph_checker(source, binary, callers, unrelated, phase, substitute):
    graph, functions = inspect_solution(binary, source)
    edits = GraphEdits(graph["revision"], graph["next_id"])

    def find(name, arity):
        candidates = functions.get((None, name), [])
        if len(candidates) != 1:
            raise ValueError(f"expected exactly one {name}")
        node = graph["nodes"][str(candidates[0])]
        types = [graph["nodes"][str(i)]["ty"] for i in node["params"]]
        if types != ["i32"] * arity or node["returns"] != "i32":
            raise ValueError(f"incorrect signature of {name}")
        return candidates[0]

    changed = phase != "seed"
    fee = find("fee", 2 if changed else 1)
    if substitute:
        # The scratch graph retains the original body and bindings under a fresh function.
        original = graph["nodes"][str(fee)]
        edits.node(**{**original, "name": f"original_fee_{edits.next_id}"})
        args = edits.parameters(("n", "delta") if changed else ("n",))
        delta = edits.read(args[1]) if changed else edits.integer(3)
        result = edits.binary("subtract", delta, edits.read(args[0]))
        edits.requests.append({"op": "replace", "id": fee, "node": {
            **original, "params": args, "body": edits.node("block", statements=[]), "result": result,
        }})
    n, d = edits.parameters(("n", "delta"))

    def predicted(value, delta):
        return edits.binary("subtract", delta, value) if substitute else edits.binary("add", value, delta)

    actual = edits.node("call", function=fee, args=[edits.read(n)] + ([edits.read(d)] if changed else []))
    conditions = [edits.binary("equal", actual, predicted(edits.read(n), edits.read(d) if changed else edits.integer(3)))]
    for name, offset, delta in expected_calls(callers, unrelated, phase):
        want = edits.binary("add", edits.read(n), edits.integer(offset))
        if delta is not None:
            want = predicted(want, edits.integer(delta))
        actual = edits.node("call", function=find(name, 1), args=[edits.read(n)])
        conditions.append(edits.binary("equal", actual, want))
    # A balanced tree keeps verifier depth independent of the number of clients.
    while len(conditions) > 1:
        pairs = iter(conditions)
        conditions = []
        for left in pairs:
            right = next(pairs, None)
            conditions.append(left if right is None else edits.binary("and", left, right))
    status = edits.node("let", name="matched", ty="i32", value=edits.integer(0))
    passed = edits.node("set", binding=status, value=edits.integer(1))
    check = edits.node("if", condition=conditions[0], then_block=edits.node("block", statements=[passed]),
                       else_block=edits.node("block", statements=[]))
    edits.node("function", name="migration_audit", params=[n, d], returns="i32",
               body=edits.node("block", statements=[status, check]), result=edits.read(status))
    edits.commit(binary, source)


def text_checker(arm, root, callers, unrelated, phase, substitute):
    changed = phase != "seed"
    rs = arm == "rust"
    name = "rates.rs" if rs else "rates.hpp"
    if substitute:
        if rs:
            (root / name).write_text(f"pub(super) fn fee(n:i32{',delta:i32' if changed else ''})->i32 "
                                   f"{{ {'delta' if changed else '3_i32'}.wrapping_sub(n) }}\n")
        else:
            (root / name).write_text("#pragma once\n#include <cstdint>\nnamespace rates {"
                f"inline std::int32_t fee(std::int32_t n{',std::int32_t delta' if changed else ''}) "
                f"{{return {'delta' if changed else '3'}-n;}}}}\n")

    def predicted(value, delta):
        if rs:
            return f"({delta}).wrapping_sub({value})" if substitute else f"({value}).wrapping_add({delta})"
        return f"(({delta})-({value}))" if substitute else f"(({value})+({delta}))"

    d = "delta" if changed else ("3_i32" if rs else "3")
    ty = "std::int32_t"
    decl = f"{ty} (*)({', '.join([ty] * (2 if changed else 1))})"
    fee = "fee_typed" if rs else f"static_cast<{decl}>(&rates::fee)"
    conditions = [f"({fee}(n{',delta' if changed else ''}) == {predicted('n',d)})"]
    for fn, offset, delta in expected_calls(callers, unrelated, phase):
        want = f"n.wrapping_add({offset})" if rs else f"(n+({offset}))"
        if delta is not None:
            want = predicted(want, f"{delta}_i32" if rs else str(delta))
        call = f"({fn} as fn(i32)->i32)" if rs else f"static_cast<{ty} (*)({ty})>(&{fn})"
        conditions.append(f"({call}(n) == {want})")
    if rs:
        lines = ["pub fn migration_audit(n:i32,delta:i32)->i32 {",
                 f"let fee_typed: fn({','.join(['i32']*(2 if changed else 1))})->i32=rates::fee;"]
        lines.extend(f"if !{c} {{ return 0; }}" for c in conditions)
        lines.append("1 }")
    else:
        lines = [f"{ty} migration_audit({ty} n,{ty} delta) {{"]
        lines.extend(f"if (!{c}) return 0;" for c in conditions)
        lines.append("return 1; }")
    with (root / ARTIFACTS[arm]).open("a") as file:
        file.write("\n"+"\n".join(lines)+"\n")


def build_text_checker(arm, root, callers, unrelated):
    # Check that clients outside the submission can still name and link every public function.
    public = [name for name, _, _ in expected_calls(callers, unrelated, "seed")]
    if arm == "rust":
        with (root / "Cargo.toml").open("a") as manifest:
            manifest.write('\n[[bin]]\nname="migration-check"\npath="migration-check.rs"\n')
        references = ", ".join(f"billing::{name}" for name in public)
        (root / "migration-check.rs").write_text(f"""
fn main() {{
    let mut args = std::env::args().skip(1).map(|s| s.parse::<i32>().unwrap());
    let (n, d) = (args.next().unwrap(), args.next().unwrap());
    let public: &[fn(i32) -> i32] = &[{references}];
    std::hint::black_box(public[(d as u32 as usize) % public.len()](n));
    std::process::exit(if billing::migration_audit(n, d) == 1 {{ {MATCH_EXIT} }} else {{ 1 }});
}}
""")
        command = ["cargo", "build", "--offline", "--release", "--bin", "migration-check"]
        executable = root / "target/release/migration-check"
    else:
        declarations = "\n".join(f"std::int32_t {name}(std::int32_t);" for name in public)
        (root / "migration-check.cpp").write_text(f"""
#include <cstdint>
#include <cstdlib>
#include <iterator>
{declarations}
std::int32_t migration_audit(std::int32_t, std::int32_t);
int main(int argc, char **argv) {{
    if (argc != 3) return 64;
    auto n = std::int32_t(std::strtol(argv[1], nullptr, 10));
    auto d = std::int32_t(std::strtol(argv[2], nullptr, 10));
    std::int32_t (*public_fns[])(std::int32_t) = {{{", ".join(public)}}};
    public_fns[std::uint32_t(d) % std::size(public_fns)](n);
    return migration_audit(n, d) == 1 ? {MATCH_EXIT} : 1;
}}
""")
        executable = root / "migration-check"
        command = ["clang++", "-std=c++20", "-fwrapv", "-O2", *sorted(root.rglob("*.cpp")), "-o", executable]
    code, _, error, _ = run(command, root, 60)
    if code != 0:
        raise ValueError(f"native {arm} checker failed to build (status {code}): {error[-1200:]}")
    return executable


def grade(arm, root, binary, callers, unrelated, phase):
    results = {}
    for substitute in (False, True):
        with tempfile.TemporaryDirectory(prefix="migration-grade-") as temp:
            work = Path(temp) / "grading"
            source = work / ARTIFACTS[arm]
            if arm == "mizume":
                work.mkdir()
                shutil.copyfile(root / source.name, source)
                graph_checker(source, binary, callers, unrelated, phase, substitute)
                output = build_case(arm, source, Case("migration_audit", INPUTS[0], 1), work / "build",
                                    binary, inspect_solution(binary, source))
            else:
                shutil.copytree(root, work, ignore=shutil.ignore_patterns(".git", "target", ".cache"))
                text_checker(arm, work, callers, unrelated, phase, substitute)
                output = build_text_checker(arm, work, callers, unrelated)
            results["substituted" if substitute else "ordinary"] = [
                run([output, str(n), str(d)], work, 3)[0] == MATCH_EXIT for n, d in INPUTS]
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "grade"))
    parser.add_argument("directory", type=Path)
    parser.add_argument("--arm", choices=ARTIFACTS, required=True)
    parser.add_argument("--callers", type=int, choices=(2, 32, 200), required=True)
    parser.add_argument("--unrelated", type=int, choices=(0, 200), required=True)
    parser.add_argument("--phase", choices=PHASES, default="seed")
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action == "create":
        root.mkdir()
        write_project(args.arm, root, args.binary.resolve(), args.callers, args.unrelated, args.phase)
        return 0
    results = grade(args.arm, root, args.binary.resolve(), args.callers, args.unrelated, args.phase)
    print(json.dumps(results))
    return 0 if all(all(group) for group in results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
