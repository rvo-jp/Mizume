"""Generate and check Mizume native streaming transitions from a pinned Unicode specification."""
import argparse
import ctypes
import json
from pathlib import Path
import sys
import tempfile

from machine import compile_rules, runs
from releases import RELEASES, corpus
from specification import Specification

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmarks.migration.api_migration import GraphEdits, submit


def lookup(edits, name, param, boundaries):
    # The supported input domain starts with the first range. LLVM sees one
    # assignment along each path; no mutable table or per-character allocation.
    result = edits.node("let", name="value", ty="i32", value=edits.integer(0))

    def block(lo, hi, leading=()):
        if hi - lo == 1:
            node = edits.node("set", binding=result, value=edits.integer(boundaries[lo][1]))
        else:
            mid = (lo + hi) // 2
            condition = edits.binary("less_than", edits.read(param), edits.integer(boundaries[mid][0]))
            node = edits.node("if", condition=condition, then_block=block(lo, mid),
                              else_block=block(mid, hi))
        return edits.node("block", statements=[*leading, node])

    branch = block(0, len(boundaries), [result])
    return edits.node("function", name=name, params=[param], body=branch, returns="i32",
                      result=edits.read(result))


def class_pages(classes):
    pages = {}
    ids = []
    for start in range(0, len(classes), 256):
        page = classes[start:start + 256]
        ids.append(pages.setdefault(page, len(pages)))
    return ids, list(b"".join(pages))


def classifier(edits, cp, classes):
    ids, data = class_pages(classes)
    high = edits.binary("logical_shift_right", edits.read(cp), edits.integer(8))
    page = edits.node("let", name="page", ty="i32", value=high)
    group = edits.node("i32_table", index=edits.read(page), values=ids, default=0)
    start = edits.binary("multiply", group, edits.integer(256))
    base = edits.binary("multiply", edits.read(page), edits.integer(256))
    low = edits.binary("subtract", edits.read(cp), base)
    offset = edits.binary("add", start, low)
    result = edits.node("i32_table", index=offset, values=data, default=0)
    return edits.node("function", name="grapheme_class", params=[cp], returns="i32",
                      body=edits.node("block", statements=[page]), result=result)


def encoded_actions(spec, table):
    return [2 * dest + int(spec.rules[rule][2]) for row in table for dest, rule in row]


def declarations(spec, table, layout):
    edits = GraphEdits()
    cp, = edits.parameters(["codepoint"])
    classify = (classifier(edits, cp, spec.classes) if layout == "tables" else
                lookup(edits, "grapheme_class", cp, list(runs(spec.classes))))
    slot, = edits.parameters(["transition"])
    entries = encoded_actions(spec, table)
    if layout == "tables":
        result = edits.node("i32_table", index=edits.read(slot), values=entries, default=0)
        action = edits.function("action", [slot], result)
    else:
        action = lookup(edits, "action", slot, list(runs(entries)))
    state, point = edits.parameters(["state", "codepoint"])
    cls = edits.node("call", function=classify, args=[edits.read(point)])
    base = edits.binary("multiply", edits.read(state), edits.integer(len(spec.alphabet)))
    encoded = edits.node("call", function=action, args=[edits.binary("add", base, cls)])
    step = edits.function("grapheme_step", [state, point], encoded)
    edits.node("module", name="unicode", functions=[classify, action, step], exports=[classify, step])
    for function, symbol, arity in [(classify, "grapheme_class", 1), (step, "grapheme_step", 2)]:
        edits.node("c_export", function=function, symbol=symbol, arity=arity)
    return edits


def build(binary, root, spec, table, layout="branches"):
    edits = declarations(spec, table, layout)
    graph = root / "machine.spg.json"
    edits.commit(binary, graph)
    out = root / f"grapheme-{spec.version}.dylib"
    submit(binary, graph, [{"op": "compile", "artifact": "dylib", "output": str(out)}])
    return out, edits.next_id - 1, graph.stat().st_size


def grade(binary, assets, root, version, digest, layout):
    spec = Specification(assets, version)
    table = compile_rules(spec)
    path, nodes, graph_bytes = build(binary, root, spec, table, layout)
    checks = check_machine(path, spec, table, assets, digest)
    return dict(**checks, spg_nodes=nodes, spg_bytes=graph_bytes, native_file_bytes=path.stat().st_size)


def check_machine(path, spec, table, assets, digest):
    native = ctypes.CDLL(str(path))
    classify = native.grapheme_class
    classify.argtypes, classify.restype = [ctypes.c_int32], ctypes.c_int32
    step = native.grapheme_step
    step.argtypes, step.restype = [ctypes.c_int32, ctypes.c_int32], ctypes.c_int32
    reps = {}
    for cp, group in enumerate(spec.classes):
        if 0xd800 <= cp <= 0xdfff:
            continue
        if classify(cp) != group:
            raise AssertionError(("classifier", cp))
        reps.setdefault(group, cp)
    # Test every reachable table entry against the independent expression
    # interpreter on an actual shortest prefix that reaches this state.
    prefixes = {0: ()}
    for state, row in enumerate(table):
        prefix = prefixes[state]
        for group, (dest, rule) in enumerate(row):
            cp = reps[group]
            sequence = (*prefix, cp)
            prefixes.setdefault(dest, sequence)
            cause, decision = spec.explain(sequence)[-1] if prefix else ("GB1", 1)
            if cause != spec.rules[rule][0] or step(state, cp) != 2 * dest + decision:
                raise AssertionError(("transition", state, sequence, cause))
    tests, freq = corpus(assets / f"GraphemeBreakTest-{spec.version}.txt", digest)
    for seq, expected in tests.items():
        state = 0
        answers = []
        for cp in seq:
            state, boundary = divmod(step(state, cp), 2)
            answers.append(str(boundary))
        if "".join(answers[1:]) != expected:
            raise AssertionError(("official", seq))
    return dict(states=len(table), classes=len(spec.alphabet), transitions=sum(map(len, table)),
                scalar_classifications=0x110000-0x800, conformance_lines=sum(freq.values()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("assets", type=Path)
    parser.add_argument("--layout", choices=("branches", "tables"), default="branches")
    args = parser.parse_args()
    for _, version, _, digest in RELEASES:
        with tempfile.TemporaryDirectory() as temp:
            print(json.dumps({"unicode": version, **grade(args.binary.resolve(), args.assets,
                                                         Path(temp), version, digest, args.layout)}), flush=True)


if __name__ == "__main__":
    main()
