"""Compare ownership-derived candidates with SQLite's historical prepare migration."""

from argparse import ArgumentParser
from collections import Counter, defaultdict
from dataclasses import dataclass
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import NamedTuple

from benchmarks.compatibility.sqlite.sqlite_prepare_scope import NEW, OLD, build, checkout, compiler_args, observe
from benchmarks.compatibility.zlib.zlib_count_contract import command


FUNCTION = re.compile(r"^define ([^@\n]*)@([\w.$]+)\(([^\n]*)\) [^\n]*\{\n(.*?)^}", re.MULTILINE | re.DOTALL)
CALL = re.compile(r"\bcall [^@\n]*@([\w.$]+)\((.*)\)(?: #\d+)?$")
LOCAL_VALUE = re.compile(r"%[\w.$]+$")
ASSIGNMENT = re.compile(r"\s*(%[\w.$]+) = (.*)")
LOAD = re.compile(r"load ptr, ptr (%[\w.$]+)(?:,|$)")
STORE = re.compile(r"\s*store ptr (%[\w.$]+), ptr (%[\w.$]+)(?:,|$)")
RECORD = re.compile(r"(%struct\.[\w.$]+), ptr (%[\w.$]+)(?:,|$)")
GEP_BASE = re.compile(r", ptr (%[\w.$]+)(?:,|$)")
SYMBOL = re.compile(r"@([\w.$]+)")
LOCATION = re.compile(r"^!(\d+) = !DILocation\(line: (\d+),", re.MULTILINE)
SOURCE_CALL = re.compile(r"sqlite3_prepare_v2\(([^,]+,[^,]+,\s*-1,\s*)")
NATIVE_MODES = ("pragma_cursor", "vocab_cursor")
OLD_PREPARE = "sqlite3_prepare_v2"
NEW_PREPARE = "sqlite3_prepare_v3"


class Slot(NamedTuple):
    kind: str
    name: str | int = ""


UNKNOWN = Slot("unknown")
OUTSIDE = Slot("outside")


def arguments(text):
    fields = []
    start = depth = 0
    for index, character in enumerate(text):
        if character in "([<{":
            depth += 1
        elif character in ")]>}":
            depth -= 1
        elif character == "," and depth == 0:
            fields.append(text[start:index].strip())
            start = index + 1
    if text:
        fields.append(text[start:].strip())
    return fields


def reference(argument):
    value = LOCAL_VALUE.search(argument)
    return value[0] if value else ""


@dataclass(frozen=True)
class Call:
    function: str
    arguments: list[str]
    line: int | None


class Function:
    def __init__(self, linkage, params, body, lines):
        self.internal = "internal" in linkage.split()
        self.parameters = {reference(arg): index for index, arg in enumerate(arguments(params)) if reference(arg)}
        self.values = {}
        self.stores = []
        self.calls = []
        for line in body.splitlines():
            if assignment := ASSIGNMENT.match(line):
                variable, instruction = assignment.groups()
                self.values[variable] = instruction
            if store := STORE.match(line):
                self.stores.append(store.groups())
            instruction, _, location = line.partition(", !dbg !")
            if call := CALL.search(instruction):
                name, args = call.groups()
                self.calls.append(Call(name, arguments(args), lines.get(location)))
        self.saved = defaultdict(list)
        for source, target in self.stores:
            local = self.local_base(target)
            if local:
                self.saved[local].append(source)

    def local_base(self, value):
        instruction = self.values.get(value, "")
        if instruction.startswith("alloca "):
            return value
        if instruction.startswith("getelementptr "):
            match = GEP_BASE.search(instruction)
            if match:
                return self.local_base(match[1])
        return None

    def address(self, value, seen=frozenset()):
        if value in seen:
            return {UNKNOWN}
        seen = seen | {value}
        if value in self.parameters:
            return {Slot("parameter", self.parameters[value])}
        instruction = self.values.get(value, "")
        if instruction.startswith("alloca "):
            return {Slot("local", value)}
        if load := LOAD.match(instruction):
            local = self.local_base(load[1])
            return {slot for saved in self.saved.get(local, ()) for slot in self.address(saved, seen)} or {UNKNOWN}
        if instruction.startswith("getelementptr "):
            if record := RECORD.search(instruction):
                name, base = record.groups()
                enclosing = self.address(base, seen)
                return {slot if slot.kind == "local" else Slot("field", name) for slot in enclosing}
            if base := GEP_BASE.search(instruction):
                return self.address(base[1], seen)
        return {UNKNOWN}

    def tracked_statement(self, destinations):
        locals_with_statement = {slot.name for slot in destinations if slot.kind == "local"}
        while locals_with_statement:
            before = len(locals_with_statement)
            for source, target in self.stores:
                if self.loads_statement(source, locals_with_statement):
                    target_slots = self.address(target)
                    destinations.update(target_slots)
                    locals_with_statement.update(slot.name for slot in target_slots if slot.kind == "local")
            if before == len(locals_with_statement):
                break
        finalized = any(call.function == "sqlite3_finalize" and
                        self.loads_statement(reference(call.arguments[0]), locals_with_statement)
                        for call in self.calls)
        return destinations, finalized

    def loads_statement(self, value, locals_with_statement):
        load = LOAD.match(self.values.get(value, ""))
        return bool(load and self.local_base(load[1]) in locals_with_statement)


class Program:
    def __init__(self, source):
        ir = command([*compiler_args(), "-S", "-emit-llvm", "-gline-tables-only",
                      source, "-o", "-"], source.parent).decode()
        lines = {index: int(line) for index, line in LOCATION.findall(ir)}
        self.references = Counter(SYMBOL.findall(ir))
        self.functions = {name: Function(linkage, params, body, lines)
                          for linkage, name, params, body in FUNCTION.findall(ir)}
        self.callers = defaultdict(list)
        for name, function in self.functions.items():
            for call in function.calls:
                self.callers[call.function].append((name, call.arguments))

    def resolve_parameter(self, name, slot, seen=frozenset()):
        if slot.kind != "parameter":
            return {slot}
        if (name, slot) in seen or not self.functions[name].internal:
            return {OUTSIDE}
        # References besides the definition and visible calls can invoke a
        # helper through a function pointer with an unobserved destination.
        if self.references[name] != 1 + len(self.callers[name]):
            return {OUTSIDE}
        seen = seen | {(name, slot)}
        index = slot.name
        return {origin
                for caller, args in self.callers[name] if index < len(args)
                for location in self.functions[caller].address(reference(args[index]))
                for origin in self.resolve_parameter(caller, location, seen)} or {UNKNOWN}

    def candidates(self):
        result = {}
        for name, args in self.callers[OLD_PREPARE]:
            function = self.functions[name]
            direct = function.address(reference(args[3]))
            destinations, finalized = function.tracked_statement(set(direct))
            resolved = self.resolve_all(name, destinations)
            fields = sorted({str(location.name) for location in resolved if location.kind == "field"})
            kinds = sorted({location.kind for location in resolved})
            direct_kinds = sorted({location.kind for location in self.resolve_all(name, direct)})
            if name in result:
                raise ValueError(f"{name} needs individual call-site identities")
            result[name] = dict(owner_fields=fields, destinations=kinds, output_destinations=direct_kinds,
                                local_finalize=finalized)
        return result

    def resolve_all(self, name, locations):
        return {destination for location in locations for destination in self.resolve_parameter(name, location)}


def proposes_persistent(candidate):
    if not candidate["owner_fields"]:
        return False
    direct = candidate["output_destinations"]
    return direct == ["field"] or direct == ["local"]


def calibrate(source):
    fixture = source.with_name("statement_roles.c")
    fixture.write_text(r"""
#include "sqlite3.h"

struct Owner { sqlite3_stmt *statement; };

int keep(sqlite3 *db, struct Owner *owner) {
    return sqlite3_prepare_v2(db, "SELECT 1", -1, &owner->statement, 0);
}

int temporary(sqlite3 *db) {
    struct Owner local = {0};
    int result = sqlite3_prepare_v2(db, "SELECT 1", -1, &local.statement, 0);
    sqlite3_finalize(local.statement);
    return result;
}

int public_output(sqlite3 *db, sqlite3_stmt **output) {
    return sqlite3_prepare_v2(db, "SELECT 1", -1, output, 0);
}

static int shared(sqlite3 *db, sqlite3_stmt **output) {
    return sqlite3_prepare_v2(db, "SELECT 1", -1, output, 0);
}

int keep_through_shared(sqlite3 *db, struct Owner *owner) {
    return shared(db, &owner->statement);
}

int temporary_through_shared(sqlite3 *db) {
    sqlite3_stmt *statement = 0;
    int result = shared(db, &statement);
    sqlite3_finalize(statement);
    return result;
}
""")
    roles = Program(fixture).candidates()
    assert proposes_persistent(roles["keep"])
    assert roles["temporary"]["local_finalize"] and not proposes_persistent(roles["temporary"])
    assert roles["public_output"]["destinations"] == ["outside"]
    assert roles["shared"]["output_destinations"] == ["field", "local"]
    assert not proposes_persistent(roles["shared"])
    return roles


def apply_extra_suggestions(source, program, extras):
    lines = source.read_text().splitlines(keepends=True)
    for name in extras:
        call, = [call for call in program.functions[name].calls if call.function == OLD_PREPARE]
        if call.line is None:
            raise ValueError(f"no source location for the preparation in {name}")
        index = call.line - 1
        lines[index], count = SOURCE_CALL.subn(r"sqlite3_prepare_v3(\g<1>SQLITE_PREPARE_PERSISTENT, ", lines[index])
        if count != 1:
            raise ValueError(f"expected one preparation call in {name} at line {call.line}")
    changed = source.with_name("sqlite3-extra-lifetime-suggestions.c")
    changed.write_text("".join(lines))
    return changed


def compare(root, archives):
    old = checkout(archives, root / OLD, OLD)
    candidates = Program(old).candidates()
    new = checkout(archives, root / NEW, NEW)
    newer = Program(new)
    adopted = {name for name, args in newer.callers[NEW_PREPARE] if args[3].split()[-1] == "1"}
    if not adopted or not adopted <= candidates.keys():
        raise ValueError("the upstream revision did not align to matching older preparation sites")
    selected = {name for name, candidate in candidates.items() if proposes_persistent(candidate)}
    extras = sorted(selected - adopted)
    control = observe(build(new, "upstream"), NATIVE_MODES)
    widened = apply_extra_suggestions(new, newer, extras)
    counterfactual = observe(build(widened, "extra-lifetime-suggestions"), NATIVE_MODES)
    assert all(row["value"] == 42 for runs in (control, counterfactual) for row in runs.values())
    assert all(control[mode]["lookaside_slots_added_at_row"] >
               counterfactual[mode]["lookaside_slots_added_at_row"] for mode in NATIVE_MODES)
    for name, candidate in candidates.items():
        candidate["upstream_persistent"] = name in adopted
    return dict(
        sites=candidates,
        controls=calibrate(old),
        native=dict(upstream=control, extra_suggestions=counterfactual),
        score=dict(
            matched=sorted(selected & adopted), extra=extras,
            missed=sorted(adopted - selected),
            unchanged=sorted(candidates.keys() - (selected | adopted)),
        ),
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-prepare-lifetime-") as directory:
        report = compare(Path(directory).resolve(), args.archives.resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
