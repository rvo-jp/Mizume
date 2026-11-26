"""Replay three real UCD upgrades on existing Mizume, Rust and C++ projects."""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import tempfile

from mizume_machine import GraphEdits, check_machine, class_pages, declarations, encoded_actions, submit
from machine import compile_rules
from releases import RELEASES
from specification import Specification


class LocalChange(Exception):
    """A generated definition diverged from its last accepted edition."""


def node_map(edits):
    return {str(i): op["node"] for i, op in enumerate(edits.requests[1:], 1)}


def update_graph(binary, graph, expected, desired):
    current, = submit(binary, graph, [{"op": "inspect"}])
    if expected.keys() != desired.keys():
        raise ValueError("generator topology changed")
    altered = [i for i in expected if current["nodes"].get(i) != expected[i]]
    if altered:
        raise LocalChange(altered)
    edits = [{"op": "replace", "id": int(i), "node": new}
             for i, new in desired.items() if expected[i] != new]
    submit(binary, graph, [{"op": "begin", "revision": current["revision"]}, *edits, {"op": "commit"}])
    after, = submit(binary, graph, [{"op": "inspect"}])
    if after["nodes"] != {**current["nodes"], **desired} or after["next_id"] != current["next_id"]:
        raise AssertionError("lost an independent edit or changed node identity")
    return [op["id"] for op in edits]


def generated_data(arm, pages, classes, entries, width):
    rows = []
    for name, data in (("PAGES", pages), ("CLASSES", classes), ("ACTIONS", entries)):
        body = ",".join(map(str, data))
        if arm == "rust":
            rows.append(f"static {name}: [i32; {len(data)}] = [{body}];")
        else:
            rows.append(f"static constexpr int32_t {name}[] = {{{body}}};")
    rows.append(f"const WIDTH: i32 = {width};" if arm == "rust" else f"static constexpr int32_t WIDTH = {width};")
    return "\n".join(rows).encode()


DRIVERS = {
    "rust": '''include!("edition.inc");
#[no_mangle] pub extern "C" fn grapheme_class(cp: i32) -> i32 {
    let value = cp as u32;
    let page = PAGES.get((value >> 8) as usize).copied().unwrap_or(0);
    CLASSES[(page * 256 + (cp & 255)) as usize]
}
#[no_mangle] pub extern "C" fn grapheme_step(state: i32, cp: i32) -> i32 {
    let slot = state.wrapping_mul(WIDTH).wrapping_add(grapheme_class(cp));
    ACTIONS.get(slot as usize).copied().unwrap_or(0)
}
''',
    "cpp": '''#include <cstdint>
#include <iterator>
#include "edition.inc"
extern "C" int32_t grapheme_class(int32_t cp) {
    auto value = static_cast<uint32_t>(cp);
    auto i = value >> 8;
    return CLASSES[(i < std::size(PAGES) ? PAGES[i] : 0) * 256 + (value & 255)];
}
extern "C" int32_t grapheme_step(int32_t state, int32_t cp) {
    auto slot = static_cast<uint32_t>(state) * WIDTH + grapheme_class(cp);
    return slot < std::size(ACTIONS) ? ACTIONS[slot] : 0;
}
''',
}


def update_file(path, expected, new):
    if path.read_bytes() != expected:
        raise LocalChange(path.name)
    stage = path.with_suffix(".next")
    stage.write_bytes(new)
    stage.replace(path)


def require_conflict(action, path):
    before = path.read_bytes()
    try:
        action()
    except LocalChange:
        if path.read_bytes() == before:
            return
    raise AssertionError("failed to preserve a conflicting change")


def run(binary, assets, root):
    graph = root / "machine.spg.json"
    previous = {}
    for _, ver, _, digest in RELEASES:
        spec = Specification(assets, ver, unassigned_other=True)
        table = compile_rules(spec)
        seed = declarations(spec, table, "tables")
        nodes = node_map(seed)
        result = {}
        for arm in ("coctra", "rust", "cpp"):
            folder = root / arm
            folder.mkdir(exist_ok=True)
            lib = folder / f"edition-{ver}.dylib"
            conflict_checked = arm in previous
            if arm == "coctra":
                if not conflict_checked:
                    seed.commit(binary, graph)
                    local = GraphEdits(revision=1, next_id=seed.next_id)
                    constant = local.integer(71)
                    marker = local.function("client_policy", [], constant)
                    local.node("module", name="client", functions=[marker], exports=[marker])
                    local.node("c_export", function=marker, symbol="client_policy", arity=0)
                    local.commit(binary, graph)
                    ids = []
                else:
                    old = previous[arm]
                    conflict = folder / "conflict.spg.json"
                    conflict.write_bytes(graph.read_bytes())
                    state, = submit(binary, conflict, [{"op": "inspect"}])
                    fn = next(n for n in old.values() if n.get("name") == "grapheme_class")
                    i = str(fn["result"])
                    values = old[i]["values"].copy()
                    values[0] ^= 1
                    changed = {**old[i], "values": values}
                    submit(binary, conflict, [{"op": "begin", "revision": state["revision"]},
                                              {"op": "replace", "id": int(i), "node": changed}, {"op": "commit"}])
                    require_conflict(lambda: update_graph(binary, conflict, old, nodes), conflict)
                    ids = update_graph(binary, graph, old, nodes)
                submit(binary, graph, [{"op": "compile", "artifact": "dylib", "output": str(lib)}])
                result[arm] = {"replaced_ids": ids}
                current = nodes
            else:
                data = folder / "edition.inc"
                pages, classes = class_pages(spec.classes)
                arrays = (pages, classes, encoded_actions(spec, table), len(spec.alphabet))
                current = generated_data(arm, *arrays)
                source = folder / ("client.rs" if arm == "rust" else "client.cpp")
                if arm not in previous:
                    data.write_bytes(current)
                    source.write_text(DRIVERS[arm])
                    with source.open("a") as out:
                        out.write('#[no_mangle] pub extern "C" fn client_policy() -> i32 { 71 }\n'
                                  if arm == "rust" else 'extern "C" int32_t client_policy() { return 71; }\n')
                else:
                    conflict = folder / "conflict.inc"
                    old_pages, old_classes, old_actions, old_width = previous[arm]
                    modified = old_classes.copy()
                    modified[0] ^= 1
                    conflict.write_bytes(generated_data(arm, old_pages, modified, old_actions, old_width))
                    old = generated_data(arm, *previous[arm])
                    require_conflict(lambda: update_file(conflict, old, current), conflict)
                    update_file(data, old, current)
                command = (["rustc", "--edition=2021", "-O", "--crate-type=cdylib"] if arm == "rust"
                           else ["clang++", "-std=c++17", "-O2", "-dynamiclib"])
                subprocess.run([*command, source, "-o", lib], check=True)
                result[arm] = {"generated_bytes": len(current)}
                current = arrays
            previous[arm] = current
            result[arm]["conflict_checked"] = conflict_checked
            if ctypes.CDLL(str(lib)).client_policy() != 71:
                raise AssertionError("client edit missing")
            result[arm]["checks"] = check_machine(lib, spec, table, assets, digest)
        yield {"unicode": ver, "arms": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("ucd", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for row in run(args.binary.resolve(), args.ucd, Path(tmp)):
            print(json.dumps(row), flush=True)
