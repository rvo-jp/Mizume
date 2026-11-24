"""Compare declared GPU clock routes across the two parents of a Linux integration."""
import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from tree_sitter import Language, Parser
import tree_sitter_c

from scope import arguments, declarator_name, spelling, walk


REVISIONS = dict(base="568035b01cfb107af8d2e4bd2fb9aea22cf5b868", board="c461c677a8cb19026fd06741a23ff32d0759342b",
                 parent="589a2004881f0941ca46146a5de68b3666d1d54a", fixed="b05ea3314390e9cb3c27cf2928d48e38fef97050",
                 join="a7b78befbce2e79425224d57c05275083cf7ed61", daily="b9f85101cad3397ef1e509909602a90e257ab9d8",
                 range_before="f8fd4b550caca0413f958a0788ee1c0e215596ce", range_after="72d38ed720e97e0e5fe2ee48b3e5ba573dba193d")
CHIP = Path("drivers/clk/mediatek")
FRAME = CHIP.parent
HEADERS = ["clk-mtk.h", "clk-gate.h", "clk-mux.h", "clk-pll.h"]
CHIPS = ("8192", "8195")


def sources(root):
    tables = {f.relative_to(root) for chip in CHIPS for f in (root / CHIP).glob(f"clk-mt{chip}*.c")}
    return sorted(tables | {CHIP / f for f in HEADERS + ["clk-mux.c", "clk-gate.c", "clk-mtk.c"]}
                  | {FRAME / f for f in ("clk-mux.c", "clk-composite.c", "clk.c")})


def field_map(node):
    return {spelling(p.child_by_field_name("designator")).lstrip("."): spelling(p.child_by_field_name("value"))
            for p in node.named_children if p.type == "initializer_pair"}


def parse(source):
    return Parser(Language(tree_sitter_c.language())).parse(source.encode()).root_node


def declarations(tree):
    for node in walk(tree):
        if node.type == "init_declarator":
            yield (spelling(node.parent.child_by_field_name("type")),
                   declarator_name(node.child_by_field_name("declarator")), node.child_by_field_name("value"))


def callbacks(path):
    return {name: field_map(value).get("determine_rate") for ty, name, value in declarations(parse(path.read_text()))
            if ty == "struct clk_ops"}


def expanded(root, source):
    # Keep table macros and local definitions. Leave IDs, flags and ARRAY_SIZE symbolic.
    def project(include):
        name = include.group(1)
        if name in HEADERS:
            return re.sub(r"(?m)^[ \t]*#include[^\n]*", "", (root / CHIP / name).read_text())
        return ""

    unit = re.sub(r'(?m)^[ \t]*#include[ \t]+(?:"([^"]+)"|<[^>]+>)[^\n]*', project, source.read_text())
    result = subprocess.run(["clang", "-E", "-P", "-nostdinc", "-x", "c", "-"], input=unit,
                            text=True, capture_output=True, check=True)
    return parse(result.stdout)


def tables(root, names):
    clocks = {}

    def record(name, kind, parents, ops):
        name = json.loads(name)
        if name in clocks:
            raise ValueError(f"duplicate clock: {name}")
        clocks[name] = dict(kind=kind, parents=parents, ops=ops)

    for source in names:
        tree = expanded(root, root / CHIP / source)
        defs = list(declarations(tree))
        arrays = {n: [json.loads(spelling(s)) for s in v.named_children] for _, n, v in defs
                  if v.type == "initializer_list" and v.named_children
                  and all(s.type == "string_literal" for s in v.named_children)}
        for ty, _, value in defs:
            if ty not in {"struct mtk_mux", "struct mtk_gate", "struct mtk_composite", "struct mtk_pll_data"}:
                continue
            for entry in value.named_children:
                fields = field_map(entry)
                if not fields.get("name", "").startswith('"'):
                    if ty in {"struct mtk_gate", "struct mtk_mux"} and value.type == "initializer_list":
                        raise ValueError(f"unrecognized {ty} entry in {source}")
                    continue
                if ty == "struct mtk_gate":
                    record(fields["name"], "gate", [json.loads(fields["parent_name"])], fields["ops"].lstrip("&"))
                elif ty == "struct mtk_pll_data":
                    record(fields["name"], "pll", [], None)
                elif "parent_names" in fields:
                    vendor = ty == "struct mtk_mux"
                    if not vendor and fields.get("divider_shift") != "-1":
                        continue
                    ops = fields["ops"].lstrip("&") if vendor else "clk_mux_ops"
                    record(fields["name"], "mediatek_mux" if vendor else "composite_mux",
                           arrays[fields["parent_names"]], ops)
        for call in walk(tree):
            if call.type == "call_expression" and spelling(call.child_by_field_name("function")) == "devm_clk_hw_register_mux":
                args = arguments(call)
                if not (len(args) == 10 and args[1].startswith('"') and args[2] in arrays and args[8] == "0"):
                    raise ValueError(f"unrecognized mux registration in {source}")
                record(args[1], "generic_mux", arrays[args[2]], "clk_mux_ops")
    return clocks


def require(source, pattern):
    if not re.search(pattern, source, re.S):
        raise ValueError(f"registration semantics need review: {pattern}")


def gate_paths(clocks, ops, forward):
    def visit(name, ancestors):
        if name in ancestors:
            raise ValueError(f"cycle at {name}")
        c = clocks.get(name)
        if not c:
            return {("outside_selected_tables",)}
        kind = c["kind"]
        if kind == "pll":
            return {("pll",)}
        symbol = kind + (":determine" if ops[c["ops"]] else ":no_determine")
        return {(symbol, *path) for parent in c["parents"] for path in visit(parent, ancestors | {name})}

    mode = "parent_context" if forward else "reuse_request"
    return {name: {(mode, *p) for p in visit(name, set())} for name, c in clocks.items() if c["kind"] == "gate"}


def snapshot(root):
    ops = {}
    for path in (CHIP / "clk-mux.c", CHIP / "clk-gate.c", FRAME / "clk-mux.c"):
        ops.update(callbacks(root / path))
    # Check the wiring on which our mapping from table fields to callbacks depends.
    require((root / CHIP / "clk-mux.c").read_text(), r"init\.ops\s*=\s*mux->ops;")
    require((root / CHIP / "clk-gate.c").read_text(), r"init\.ops\s*=\s*ops;")
    require((root / CHIP / "clk-mtk.c").read_text(), r"if\s*\(mc->mux_shift\s*>=\s*0\)")
    require((root / CHIP / "clk-mtk.c").read_text(), r"mux_ops\s*=\s*&clk_mux_ops;")
    require((root / FRAME / "clk-composite.c").read_text(), r"if\s*\(mux_ops->determine_rate\)\s*clk_composite_ops->determine_rate\s*=")
    require((root / FRAME / "clk-mux.c").read_text(), r"else\s+init\.ops\s*=\s*&clk_mux_ops;")
    cf = (root / FRAME / "clk.c").read_text()
    forward = bool(re.search(r"clk_core_forward_rate_req\(core,\s*req,\s*core->parent,\s*&parent_req", cf))
    if not forward:
        require(cf, r"return clk_core_round_rate_nolock\(core->parent, req\);")
    out = dict(forward_in_parent_context=forward, chips={})
    paths = {}
    for chip in CHIPS:
        names = sorted(p.name for p in (root / CHIP).glob(f"clk-mt{chip}*.c"))
        clocks = tables(root, names)
        paths[chip] = gate_paths(clocks, ops, forward)
        seen = {}
        pending = ["mfg_bg3d"]
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            c = clocks.get(name)
            if c is None:
                seen[name] = {"kind": "outside_selected_tables"}
                continue
            seen[name] = dict(c, determine_rate=ops[c["ops"]] if c["ops"] else "unexamined")
            pending.extend(c["parents"])
        counts = Counter(c["ops"] for c in clocks.values() if c["kind"] == "mediatek_mux")
        out["chips"][chip] = dict(route=seen, gates=len(paths[chip]), vendor_mux_tables=dict(counts),
                                  without_vendor_callback=sum(n for op, n in counts.items() if not ops[op]))
    return out, paths


def novel_routes(integrated, left, right):
    result = {}
    for chip, gates in integrated.items():
        all_parent_routes = set().union(*left[chip].values(), *right[chip].values())
        local, global_new = {}, {}
        for name, routes in gates.items():
            extra = routes - left[chip].get(name, set()) - right[chip].get(name, set())
            if extra:
                local[name] = sorted(extra)
            if extra - all_parent_routes:
                global_new[name] = sorted(extra - all_parent_routes)
        result[chip] = dict(compared_gates=len(gates), new_for_gate=local, new_for_chip=global_new)
    return result


def run(root):
    files = sources(root / "base")
    states = {}
    for key in REVISIONS:
        if sources(root / key) != files:
            raise ValueError(f"source set changed: {key}")
        states[key] = snapshot(root / key)
    with tempfile.TemporaryDirectory() as tmp:
        replay = Path(tmp)
        evidence = {}
        for right in ("parent", "fixed"):
            different = []
            for path in files:
                parts = [root / role / path for role in ("board", "base", right)]
                merged = subprocess.run(["git", "merge-file", "-p", *parts], capture_output=True, check=True).stdout
                dest = replay / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(merged)
                if merged != (root / "join" / path).read_bytes():
                    different.append(str(path))
            evidence[right] = different
            if right == "parent":
                states["pre_fix_replay"] = snapshot(replay)
                daily_diff = [str(p) for p in files if (replay / p).read_bytes() != (root / "daily" / p).read_bytes()]
            elif different:
                raise ValueError(f"replay differs from the real integration: {different}")
    digests = {}
    for key in REVISIONS:
        digest = hashlib.sha256()
        for p in files:
            digest.update(str(p).encode() + b"\0" + hashlib.sha256((root / key / p).read_bytes()).digest())
        digests[key] = digest.hexdigest()
    novel = {k: novel_routes(states[k][1], states["board"][1], states[r][1])
             for k, r in [("pre_fix_replay", "parent"), ("join", "fixed")]}
    novel["daily"] = novel_routes(states["daily"][1], states["board"][1], states["parent"][1])
    before = states["range_before"]
    after = states["range_after"]
    control = novel_routes(after[1], before[1], before[1])
    control_changes = {chip: sorted(k for k in old["route"].keys() & after[0]["chips"][chip]["route"].keys()
                                    if old["route"][k] != after[0]["chips"][chip]["route"][k])
                       for chip, old in before[0]["chips"].items()}
    return dict(files=len(files), inputs=digests, different_from_actual_merge=evidence,
                different_from_daily=daily_diff, daily_paths_equal=states["daily"][1] == states["pre_fix_replay"][1],
                negative_control=dict(novel=control, changed_shared_nodes_on_reported_route=control_changes),
                novel=novel, snapshots={k: v[0] for k, v in states.items()})


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path, help="directory containing the five revision trees")
    print(json.dumps(run(cli.parse_args().source), indent=2, sort_keys=True))
