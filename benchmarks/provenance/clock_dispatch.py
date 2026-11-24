"""Audit named clock callback slots and compare two revisions of a pure rate calculation."""
import argparse
from collections import Counter
from itertools import permutations
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from clock_topology import declarations, parse
from scope import declarator_name, spelling, walk


def slots(tree):
    for ty, name, value in declarations(tree):
        if ty != "struct clk_ops" or value.type != "initializer_list" or not name:
            continue
        if any(e.type != "initializer_pair" and e.type != "comment" for e in value.named_children):
            continue
        fields = []
        for e in value.named_children:
            field = spelling(e.child_by_field_name("designator"))
            if field in {".round_rate", ".determine_rate"}:
                fields.append((field[1:], spelling(e.child_by_field_name("value"))))
        yield name, fields


def functions(tree):
    defs = {}
    for node in walk(tree):
        if node.type == "function_definition":
            name = declarator_name(node.child_by_field_name("declarator"))
            defs.setdefault(name, []).append(node)
    return defs


def census(root):
    counts, both = Counter(), []
    named_reads = []
    digest = hashlib.sha256()
    files = sorted((root / "drivers/clk").rglob("*.c"))
    for path in files:
        data = path.read_bytes()
        digest.update(path.relative_to(root).as_posix().encode() + b"\0" + hashlib.sha256(data).digest())
        if b"clk_ops" not in data and b"round_rate" not in data:
            continue
        tree = parse(data.decode(errors="replace"))
        for name, fields in slots(tree):
            present = {k for k, _ in fields}
            counts["+".join(sorted(present)) or "neither"] += 1
            if len(present) == 2:
                both.append(f"{path.relative_to(root)}:{name}")
        for node in walk(tree):
            if node.type == "field_expression" and spelling(node.child_by_field_name("field")) == "round_rate":
                obj = node.child_by_field_name("argument")
                if obj.type == "identifier" and spelling(node.child_by_field_name("operator")) == ".":
                    named_reads.append((spelling(obj), str(path.relative_to(root)), node.start_point.row + 1))
    names = {entry.split(":")[1] for entry in both}
    return dict(c_sources=len(files), sha256=digest.hexdigest(), counts=counts, both=both,
                named_legacy_member_uses=[row for row in named_reads if row[0] in names])


def adapt(source):
    """Retire the slot in this translation unit, keeping the previously selected callbacks."""
    data = source.encode()
    tree = parse(source)
    edits, wrappers, shadowed = [], {}, set()
    for ty, _, init in declarations(tree):
        if ty != "struct clk_ops" or init.type != "initializer_list":
            continue
        pairs = [p for p in init.named_children if p.type != "comment"]
        fields = {spelling(p.child_by_field_name("designator")): p for p in pairs}
        if "" in fields or len(fields) != len(pairs):
            raise ValueError("indirect or repeated slot requires review")
        legacy = fields.get(".round_rate")
        if legacy is None:
            continue
        symbol = spelling(legacy.child_by_field_name("value"))
        if symbol == "NULL" or not re.fullmatch(r"[a-zA-Z_]\w*", symbol):
            raise ValueError(f"indirect callback requires review: {symbol}")
        if ".determine_rate" in fields:
            winner = spelling(fields[".determine_rate"].child_by_field_name("value"))
            if winner == "NULL" or not re.fullmatch(r"[a-zA-Z_]\w*", winner):
                raise ValueError("unknown active callback")
            comma = legacy.next_sibling
            end = comma.end_byte if comma and comma.type == "," else legacy.end_byte
            edits.append((legacy.start_byte, end, b""))
            shadowed.add(symbol)
        else:
            wrapper = "adapt_" + symbol
            if symbol not in wrappers:
                if re.search(r"\b" + wrapper + r"\b", source):
                    raise ValueError(f"name in use: {wrapper}")
                decl = init.parent.parent
                body = f"""static int {wrapper}(struct clk_hw *hw, struct clk_rate_request *req)
{{
    long rate = {symbol}(hw, req->rate, &req->best_parent_rate);
    if (rate < 0)
        return rate;
    req->rate = rate;
    return 0;
}}

"""
                edits.append((decl.start_byte, decl.start_byte, body.encode()))
                wrappers[symbol] = wrapper
            edits.append((legacy.start_byte, legacy.end_byte, f".determine_rate = {wrapper}".encode()))
    for start, end, insert in sorted(edits, reverse=True):
        data = data[:start] + insert + data[end:]
    for name in sorted(shadowed):
        # Leave any helper with another textual reference in place.
        if len(re.findall(rb"\b" + name.encode() + rb"\b", data)) == 1:
            fn, = functions(parse(data.decode()))[name]
            if fn.text.startswith(b"static long "):
                data = data[:fn.start_byte] + data[fn.end_byte:]
    return data.decode(), wrappers


def check_adapters(source, wrappers):
    # Exercise the actual generated functions independently of the rate-calculation fixture.
    defs = functions(parse(source))
    unit = """
struct clk_hw { long result; };
struct clk_rate_request { unsigned long rate, best_parent_rate; };
"""
    for old, wrapper in wrappers.items():
        unit += f"""
static long {old}(struct clk_hw *hw, unsigned long rate, unsigned long *parent)
{{ *parent += rate; return hw->result; }}
""" + spelling(defs[wrapper][0]) + "\n"
    unit += "int main(void) {\n"
    for wrapper in wrappers.values():
        unit += f"""
    for (long result = -1; result <= 1; ++result) {{
        struct clk_hw hw = {{result}};
        struct clk_rate_request req = {{12, 24}};
        int status = {wrapper}(&hw, &req);
        if (status != (result < 0 ? result : 0) || req.best_parent_rate != 36 ||
            req.rate != (unsigned long)(result < 0 ? 12 : result)) return 1;
    }}
"""
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "adapters"
        subprocess.run(["clang", "-std=c11", "-O2", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                       input=unit + "return 0; }", text=True, check=True)
        subprocess.run([exe], check=True)


def table_control(fields):
    # Compile just the rate slots in their original order. Return the selected function identifier.
    tokens = list(dict.fromkeys(symbol for _, symbol in fields))
    unit = "#include <stdio.h>\nstruct ops { int (*round_rate)(void), (*determine_rate)(void); };\n"
    for i, symbol in enumerate(tokens):
        unit += f"static int {symbol}(void) {{ return {i}; }}\n"
    pairs = ", ".join(f".{name} = {symbol}" for name, symbol in fields)
    unit += "static const struct ops table = {" + pairs + "};\n"
    unit += 'int main(void) { printf("%d\\n", (table.determine_rate ? table.determine_rate : table.round_rate)()); }'
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "slots"
        cmd = ["clang", "-std=c11", "-x", "c", "-", "-o", exe]
        strict = subprocess.run(cmd + ["-Werror=initializer-overrides"], input=unit, text=True, capture_output=True)
        if strict.returncode and "-Winitializer-overrides" not in strict.stderr:
            raise RuntimeError(strict.stderr)
        subprocess.run(cmd + ["-Wno-initializer-overrides"], input=unit, text=True, check=True)
        marker = int(subprocess.check_output([exe], text=True))
    return dict(strict_accepts=strict.returncode == 0, winner=tokens[marker])


def native_outputs(source, inputs):
    defs = functions(parse(source))
    names = ["roclk_calc_rate", "roclk_calc_div_trim", "roclk_round_rate", "roclk_determine_rate"]
    block = []
    for name in names:
        found = defs.get(name, [])
        if name == "roclk_round_rate" and not found:
            continue
        fn, = found
        block.append(spelling(fn))
    macros = [re.search(r"^#define " + n + r"\s+\w+", source, re.M)[0] for n in ("REFO_TRIM_MAX", "REFO_DIV_MASK")]
    unit = """
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
typedef uint32_t u32;
typedef uint64_t u64;
struct clk_hw { unsigned long rate; struct clk_hw *parents; };
struct clk_rate_request { unsigned long rate, best_parent_rate; struct clk_hw *best_parent_hw; };
#define do_div(x,y) ((x) /= (uint32_t)(y))
#define abs(x) labs((long)(x))
#define clk_hw_get_num_parents(hw) 2
#define clk_hw_get_parent_by_index(hw,i) (&(hw)->parents[i])
#define clk_hw_get_rate(hw) ((hw)->rate)
#define pr_err(...) ((void)0)
#define pr_debug(...) ((void)0)
""" + "\n".join(macros + block) + """
int main(void) {
    struct clk_hw parents[2] = {0};
    struct clk_hw hw = {12000000, parents};
    unsigned long target;
    int current;
    while (scanf("%lu %lu %d %lu", &parents[0].rate, &parents[1].rate, &current, &target) == 4) {
        struct clk_rate_request req = {target, parents[current].rate, parents + current};
        int ret = roclk_determine_rate(&hw, &req);
        printf("%d %lu %lu %td\\n", ret, req.rate, req.best_parent_rate, req.best_parent_hw - parents);
    }
}
"""
    with tempfile.TemporaryDirectory() as temp:
        exe = Path(temp) / "rate"
        subprocess.run(["clang", "-O2", "-Werror", "-std=c11", "-x", "c", "-", "-o", exe], input=unit, text=True, check=True)
        data = "".join("%d %d %d %d\n" % case for case in inputs)
        out = subprocess.run([exe], input=data, text=True, capture_output=True, check=True).stdout
    return [tuple(map(int, line.split())) for line in out.splitlines()]


def report(root):
    old = (root / "old.c").read_text()
    framework = (root / "framework.c").read_text()
    if old != (root / "drivers/clk/microchip/clk-core.c").read_text() or framework != (root / "drivers/clk/clk.c").read_text():
        raise ValueError("migration parent and census must agree")
    dispatcher, = functions(parse(framework))["clk_core_determine_round_nolock"]
    dispatch = re.sub(r"\s+", "", spelling(dispatcher))
    old_paths = ("returncore->ops->determine_rate(core->hw,req);}elseif(core->ops->round_rate){"
                 "rate=core->ops->round_rate(core->hw,req->rate,&req->best_parent_rate);"
                 "if(rate<0)returnrate;req->rate=rate;}else{return-EINVAL;}return0;}")
    if not dispatch.endswith(old_paths):
        raise ValueError("review dispatch order, error handling and request updates")
    stages = {}
    candidate, wrappers = adapt(old)
    if adapt(candidate)[0] != candidate:
        raise ValueError("migration is not idempotent")
    check_adapters(candidate, wrappers)
    if (root / "function_fix.c").read_bytes() != (root / "before_fix.c").read_bytes():
        raise ValueError("inspect intervening changes in the driver")
    for k in ("old", "converted", "before_fix", "fixed", "candidate"):
        data = candidate.encode() if k == "candidate" else (root / f"{k}.c").read_bytes()
        tree = parse(data.decode())
        defs = functions(tree)
        fields = dict(slots(tree))
        stages[k] = dict(sha256=hashlib.sha256(data).hexdigest(), slots=fields,
                         duplicate_definitions=sorted(n for n, f in defs.items() if len(f) > 1 and n),
                         system_clock=table_control(fields["pic32_sclk_ops"]))
    inputs = [(a * 10**6, b * 10**6, cur, target * 10**6)
              for a, b in permutations((12, 16, 24, 25, 48), 2)
              for cur in (0, 1) for target in range(1, min(a, b) + 1)]
    left = native_outputs(old, inputs)
    right = native_outputs((root / "fixed.c").read_text(), inputs)
    adapted = native_outputs(candidate, inputs)
    changes = [(case, x, y) for case, x, y in zip(inputs, left, right, strict=True) if x != y]
    return dict(census=census(root), stages=stages, wrappers=wrappers,
                reference_clock=dict(inputs=len(inputs), different=len(changes),
                                     different_parent=sum(x[3] != y[3] for _, x, y in changes),
                                     candidate_different=sum(x != y for x, y in zip(left, adapted, strict=True)),
                                     example=next(iter(changes), None)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    print(json.dumps(report(cli.parse_args().source), indent=2, sort_keys=True))
