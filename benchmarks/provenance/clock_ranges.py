"""Identify which forwarding rules the Linux single-parent rounding examples distinguish."""
import argparse
import hashlib
import itertools
import json
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from tree_sitter import Language, Parser
import tree_sitter_c

from scope import arguments, declarator_name, spelling, walk


PINS = {
    "parent/clk_test.c": "ba50e2d5cbb3cf72dca2c6a9241fd28a3eb490042c7c4f8b9ef8b1cd3d032bf1",
    "fix/clk_test.c": "252d84c949173772fd43eaf3035d16506058129f588e7dcb5127fb11b7507bc9",
    "fix/clk.c": "a744e26d5d4d4abb2305796216a7f8f21fec62c206018e62bfede09edc2a4886",
}
PREFIX = "clk_test_single_parent_mux_set_range_round_rate_"


def bodies(source):
    root = Parser(Language(tree_sitter_c.language())).parse(source).root_node
    return {declarator_name(n.child_by_field_name("declarator")): n.child_by_field_name("body")
            for n in walk(root) if n.type == "function_definition"}


def examples(source):
    constants = {name.decode(): int(a) * int(b) * int(c) for name, a, b, c in
                 re.findall(rb"#define (DUMMY_CLOCK_RATE_[12])\s+\((\d+) \* (\d+) \* (\d+)\)", source)}

    def value(expr):
        match = re.fullmatch(r"(DUMMY_CLOCK_RATE_[12])(?: ([+-]) (\d+))?", expr)
        if not match:
            raise ValueError(expr)
        offset = int(match[3] or 0)
        return constants[match[1]] + (-offset if match[2] == "-" else offset)

    cases = {}
    for name, body in bodies(source).items():
        if not name.startswith(PREFIX):
            continue
        limits = {"clk": (0, 2**64 - 1), "parent": (0, 2**64 - 1)}
        observations = []
        for n in walk(body):
            if n.type != "call_expression":
                continue
            callee = spelling(n.child_by_field_name("function"))
            args = arguments(n)
            if callee == "clk_set_rate_range":
                limits[args[0]] = value(args[1]), value(args[2])
            elif callee == "clk_round_rate" and args[0] == "clk":
                observations.append((limits["clk"], limits["parent"], value(args[1]), {}))
            elif callee in {"KUNIT_EXPECT_GE", "KUNIT_EXPECT_LE"} and args[1] == "rate":
                observations[-1][3][callee] = value(args[2])
            elif callee == "kunit_skip":
                raise ValueError(f"skipped rounding test: {name}")
        cases[name[len(PREFIX):]] = [(child, parent, target,
                                      (checks["KUNIT_EXPECT_GE"], checks["KUNIT_EXPECT_LE"]))
                                     for child, parent, target, checks in observations]
    return cases


def bounds(rule, child, parent):
    if rule == "shorter":
        return min((child, parent), key=lambda r: r[1] - r[0])
    if rule in {"lowest-only", "highest-only"}:
        point = max(child[0], parent[0]) if rule == "lowest-only" else min(child[1], parent[1])
        return point, point
    lo, hi = rule.split("/")
    choices = {"child": child, "parent": parent, "tight": (max(child[0], parent[0]), min(child[1], parent[1]))}
    return choices[lo][0], choices[hi][1]


def surviving(rules, observations):
    def agrees(rule, child, parent, target, expected):
        low, high = bounds(rule, child, parent)
        result = max(low, min(target, high))
        return low <= high and expected[0] <= result <= expected[1]
    return [rule for rule in rules if all(agrees(rule, *obs) for obs in observations)]


def upstream_ranges(source, inputs):
    funcs = bodies(source)
    init = spelling(funcs["clk_core_init_rate_req"])
    forward = spelling(funcs["clk_core_forward_rate_req"])
    unit = """
#include <stdio.h>
#include <stddef.h>
struct clk_hw { int id; };
struct clk_core { struct clk_core *parent; struct clk_hw *hw; unsigned long rate, lo, hi; };
struct clk_rate_request { unsigned long rate,min_rate,max_rate,best_parent_rate; struct clk_hw *best_parent_hw; };
#define WARN_ON(cond) (cond)
#define clk_core_has_parent(child,p) ((child)->parent == (p))
static void clk_core_get_boundaries(struct clk_core *core, unsigned long *lo, unsigned long *hi) {
    *lo = core->lo;
    *hi = core->hi;
}
static void clk_core_init_rate_req(struct clk_core *core, struct clk_rate_request *req, unsigned long rate)
""" + init + """
static void forward(struct clk_core *core, const struct clk_rate_request *old_req, struct clk_core *parent,
                    struct clk_rate_request *req, unsigned long parent_rate)
""" + forward + """
int main(void) {
    struct clk_hw ph = {1}, gh = {2};
    struct clk_core grand = {.hw=&gh, .rate=88}, parent = {.hw=&ph, .parent=&grand, .rate=77};
    struct clk_core child = {.parent=&parent};
    while (scanf("%lu %lu %lu %lu", &child.lo, &child.hi, &parent.lo, &parent.hi) == 4) {
        struct clk_rate_request old_req, next = {0};
        clk_core_init_rate_req(&child, &old_req, 9);
        forward(&child, &old_req, &parent, &next, 12);
        if (next.rate != 12 || next.best_parent_hw != &gh || next.best_parent_rate != 88) return 1;
        printf("%lu %lu\\n", next.min_rate, next.max_rate);
    }
    return 0;
}
"""
    with TemporaryDirectory() as tmp:
        exe = Path(tmp) / "ranges"
        subprocess.run(["clang", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                       input=unit, text=True, check=True)
        data = "".join(f"{c[0]} {c[1]} {p[0]} {p[1]}\n" for c, p in inputs)
        output = subprocess.run([exe], input=data, capture_output=True, text=True, check=True).stdout
    return [tuple(map(int, l.split())) for l in output.splitlines()]


def report(root):
    data = {k: (root / k).read_bytes() for k in PINS}
    for k, source in data.items():
        if hashlib.sha256(source).hexdigest() != PINS[k]:
            raise ValueError(f"unexpected input: {k}")
    old, new = (examples(data[k + "/clk_test.c"]) for k in ("parent", "fix"))
    if any(new.get(k) != v for k, v in old.items()):
        raise ValueError("original cases changed")
    old_obs = list(itertools.chain.from_iterable(old.values()))
    new_obs = list(itertools.chain.from_iterable(new.values()))
    # Only for a transparent child whose rate equals its parent's rate.
    swapped = [(p, c, t, expected) for c, p, t, expected in old_obs]
    roles = ["child", "parent", "tight"]
    rules = [f"{lo}/{hi}" for lo, hi in itertools.product(roles, repeat=2)]
    rules.extend(["shorter", "lowest-only", "highest-only"])
    original = surviving(rules, old_obs)
    extended = surviving(original, swapped)
    after = surviving(rules, new_obs)
    ranges = [(lo, hi) for lo in range(1, 6) for hi in range(lo, 6)]
    inputs = [(c, p) for c, p in itertools.product(ranges, repeat=2) if max(c[0], p[0]) <= min(c[1], p[1])]
    native = upstream_ranges(data["fix/clk.c"], inputs + [(c, p) for c, p, _, _ in new_obs])
    comparisons = list(zip(inputs, native[:len(inputs)], strict=True))
    fixed_assertions = [expected[0] <= max(lo, min(t, hi)) <= expected[1]
                        for (_, _, t, expected), (lo, hi) in zip(new_obs, native[len(inputs):], strict=True)]
    matches = {rule: sum(bounds(rule, c, p) == ref for (c, p), ref in comparisons) for rule in after}
    within, unchanged = [], []
    for c, p in inputs:
        lo, hi = max(c[0], p[0]), min(c[1], p[1])
        for target in range(7):
            within.append((c, p, target, (lo, hi)))
            if lo <= target <= hi:
                unchanged.append((c, p, target, (target, target)))
    contain = surviving(after, within)
    witness = next(dict(child=c, parent=p, candidate=bounds("shorter", c, p), upstream=ref)
                   for (c, p), ref in comparisons if bounds("shorter", c, p) != ref)
    return dict(parent_tests={k: len(v) for k, v in old.items()}, fixed_tests={k: len(v) for k, v in new.items()},
                rules=rules, pass_parent=original, pass_parent_and_swapped=extended, pass_fixed=after,
                pass_containment=contain, pass_containment_and_identity=surviving(contain, unchanged),
                native_fixed_assertions=sum(fixed_assertions),
                native_pairs=len(inputs), matching_pairs=matches, witness=witness)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    print(json.dumps(report(cli.parse_args().source), indent=2))
