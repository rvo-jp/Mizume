"""Shared requirements, fixtures, and oracles for the paired comparison."""

from dataclasses import dataclass, replace

INPUTS = (-2**31, -5, 0, 1, 2, 5, 8, 9, 31, 2**31 - 1)
PERFORMANCE_INPUT = 2_000_001
TASKS = ("arithmetic", "signature", "recovery", "modules", "module-recovery")
MODULAR_TASKS = ("modules", "module-recovery")
RECOVERY_TASKS = ("recovery", "module-recovery")

INITIAL = (
    "Implement compute(n: i32) -> i32. For n <= 0 return zero. For positive n, "
    "return the sum of positive odd integers <= n, using wrapping signed 32-bit "
    "arithmetic. Accept the entire i32 input domain."
)
CHANGE = (
    INITIAL
    + " Change this implementation so that for n >= 9 the result is doubled "
      "with wrapping 32-bit arithmetic. Preserve all other behavior."
)
SIGNATURE = (
    "Change the existing function adjust(value: i32) -> i32 to "
    "adjust(value: i32, delta: i32) -> i32, returning value + delta with wrapping "
    "signed 32-bit arithmetic. Update both existing callers: primary(n) should pass "
    "3 to adjust, and secondary(n) should keep adjusting n - 1 but pass -2. "
    "Keep compute(n) summing the two callers with wrapping arithmetic. Preserve "
    "the existing functions and leave all unrelated functions unchanged. "
    "The evaluator calls adjust, primary, secondary, compute, and some unrelated functions."
)
RECOVERY = (
    "Recover the previous incomplete signature migration. The evaluator reproduced a build "
    "failure: secondary(n) is missing the second i32 argument to adjust. Complete secondary "
    "so that it passes n - 1 and -2, with wrapping signed 32-bit arithmetic. "
    "Preserve adjust(value, delta) returning value + delta, primary(n) passing 3, "
    "and compute(n) summing both callers. Keep all unrelated functions unchanged."
)
MODULE_SCOPE = (
    " Keep adjust in operations, primary and secondary in clients, and compute in application. "
    "Keep the existing module boundaries and public interfaces, including the unrelated functions in support."
)


@dataclass(frozen=True)
class Case:
    function: str
    args: tuple[int, ...]
    expected: int
    timed: bool = False
    regression: bool = False

    @property
    def key(self):
        return (self.function, self.args)


def wrap(value):
    return (value + 2**31) % 2**32 - 2**31


def signature_module(function):
    return {
        "adjust": "operations", "primary": "clients", "secondary": "clients", "compute": "application",
    }.get(function, "support")


def cases(task, phase, unrelated=64):
    changed = phase == "change" or task in RECOVERY_TASKS
    if task == "arithmetic":
        return [
            Case(
                "compute", (n,), wrap(((max(n, 0) + 1) // 2) ** 2 * (2 if changed and n >= 9 else 1)),
                timed=n == PERFORMANCE_INPUT, regression=n < 9,
            )
            for n in (*INPUTS, PERFORMANCE_INPUT)
        ]
    secondary_delta = -2 if changed else 3
    preserve_adjust = task in RECOVERY_TASKS
    signature_cases = [
        Case("adjust", (7, -5) if changed else (7,), 2 if changed else 10, regression=preserve_adjust),
        Case("adjust", (2**31 - 1, 2) if changed else (2**31 - 1,),
             wrap(2**31 + (1 if changed else 2)), regression=preserve_adjust),
        Case("primary", (2**31 - 1,), wrap(2**31 + 2), regression=True),
        Case("secondary", (-2**31,), wrap(2**31 - 1 + secondary_delta)),
        Case("compute", (0,), wrap(2 + secondary_delta)),
        Case("compute", (-2**31,), wrap(2 * (-2**31) + 2 + secondary_delta)),
        Case("compute", (PERFORMANCE_INPUT,), wrap(2 * PERFORMANCE_INPUT + 2 + secondary_delta), timed=True),
        *(
            Case(f"unrelated_{index:04d}", (17,), wrap(17 + index), regression=True)
            for index in sorted({0, unrelated - 1}) if unrelated > 0
        ),
    ]
    if task in MODULAR_TASKS:
        return [
            replace(case, function=f"{signature_module(case.function)}::{case.function}")
            for case in signature_cases
        ]
    return signature_cases


def signature_seed(unrelated, changed=False, incomplete=False, modular=False):
    """Return text and SPG fixtures for the same function contracts."""
    requests = [{"op": "begin", "revision": 0}]
    definitions = []
    changed = changed or incomplete

    def node(kind, **fields):
        identifier = len(requests)
        requests.append({"op": "insert", "node": {"kind": kind, **fields}})
        return identifier

    def function(name, parameters, result, rust, cpp):
        params = [node("parameter", name=param, ty="i32") for param in parameters]
        parent = node("block", statements=[])
        formula = result(params)
        identifier = node("function", name=name, params=params, body=parent, returns="i32", result=formula)
        definitions.append((name, identifier, rust, cpp))
        return identifier

    def integer(value):
        return node("i32", value=value)

    def read(binding):
        return node("read", binding=binding)

    def binary(op, left, right):
        return node("binary", op=op, left=left, right=right)

    def call(callee, *args):
        return node("call", function=callee, args=args)

    for index in range(unrelated):
        name = f"unrelated_{index:04d}"
        function(name, ("n",), lambda params: binary("add", read(params[0]), integer(index)),
                 f"pub fn {name}(n: i32) -> i32 {{ n.wrapping_add({index}) }}",
                 f"int32_t {name}(int32_t n) {{ return n + {index}; }}")

    adjust_source = (
        "pub fn adjust(value: i32, delta: i32) -> i32 { value.wrapping_add(delta) }"
        if changed else "pub fn adjust(value: i32) -> i32 { value.wrapping_add(3) }"
    )
    adjust = function(
        "adjust", ("value", "delta") if changed else ("value",),
        lambda params: binary("add", read(params[0]), read(params[1]) if changed else integer(3)),
        adjust_source,
        "int32_t adjust(int32_t value, int32_t delta) { return value + delta; }"
        if changed else "int32_t adjust(int32_t value) { return value + 3; }",
    )
    deltas = (3, -2) if changed else (None, None)
    first_suffix, second_suffix = ("" if delta is None else f", {delta}" for delta in deltas)
    if incomplete:
        second_suffix = ", /* missing delta */"
    def adjust_call(first, delta, missing=False):
        if missing:
            return call(adjust, first, node("hole", ty="i32"))
        return call(adjust, first) if delta is None else call(adjust, first, integer(delta))

    primary = function(
        "primary", ("n",), lambda params: adjust_call(read(params[0]), deltas[0]),
        f"pub fn primary(n: i32) -> i32 {{ adjust(n{first_suffix}) }}",
        f"int32_t primary(int32_t n) {{ return adjust(n{first_suffix}); }}",
    )
    secondary = function(
        "secondary", ("n",),
        lambda params: adjust_call(binary("subtract", read(params[0]), integer(1)), deltas[1], incomplete),
        f"pub fn secondary(n: i32) -> i32 {{ adjust(n.wrapping_sub(1){second_suffix}) }}",
        f"int32_t secondary(int32_t n) {{ return adjust(n - 1{'' if incomplete else second_suffix}); }}",
    )
    function(
        "compute", ("n",),
        lambda params: binary("add", call(primary, read(params[0])), call(secondary, read(params[0]))),
        "pub fn compute(n: i32) -> i32 { primary(n).wrapping_add(secondary(n)) }",
        "int32_t compute(int32_t n) { return primary(n) + secondary(n); }",
    )
    rust = []
    cpp = ["#include <cstdint>", "using std::int32_t;", ""]
    if modular:
        by_module = {"support": []}
        for name, identifier, rust_definition, cpp_definition in definitions:
            by_module.setdefault(signature_module(name), []).append((identifier, rust_definition, cpp_definition))
        imports = {
            "clients": "use super::operations::adjust;",
            "application": "use super::clients::{primary, secondary};",
        }
        cpp_imports = {
            "clients": ["using operations::adjust;"],
            "application": ["using clients::primary;", "using clients::secondary;"],
        }
        for module, members in by_module.items():
            ids = [identifier for identifier, _, _ in members]
            node("module", name=module, functions=ids, exports=ids)
            rust.append(f"pub mod {module} {{")
            if module in imports:
                rust.append(f"    {imports[module]}")
            rust.extend(f"    {definition}" for _, definition, _ in members)
            rust.append("}")
            cpp.append(f"namespace {module} {{")
            cpp.extend(f"    {directive}" for directive in cpp_imports.get(module, []))
            cpp.extend(f"    {definition}" for _, _, definition in members)
            cpp.append("}")
    else:
        rust.extend(definition for _, _, definition, _ in definitions)
        cpp.extend(definition for _, _, _, definition in definitions)
    requests.append({"op": "commit"})
    return {"rust": "\n".join(rust) + "\n", "cpp": "\n".join(cpp) + "\n"}, requests
