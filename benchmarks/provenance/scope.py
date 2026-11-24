"""Find direct propagation paths in an unpreprocessed Linux cpufreq source tree."""
import argparse
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from tree_sitter import Language, Node, Parser
import tree_sitter_c


@dataclass
class Function:
    slots: dict
    fields: dict
    stores: dict
    parameters: list
    body: Node


def walk(node):
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending.extend(reversed(current.named_children))


def spelling(node):
    return node.text.decode() if node else ""


def declarator_name(node):
    while node and node.type != "identifier":
        node = node.child_by_field_name("declarator")
    return spelling(node)


def argument_nodes(call):
    return [arg for arg in call.child_by_field_name("arguments").named_children if arg.type != "comment"]


def arguments(call):
    return tuple(map(spelling, argument_nodes(call)))


def bounds_candidate(call):
    """Heuristic for a frequency target (argument 1), never evidence to publish an edit."""
    args = arguments(call)
    if len(args) < 2:
        return "unknown", None
    obj, target = args[:2]
    field = re.fullmatch(r"(\w+)(\.|->)(min|max)", target)
    if field:
        return "target-member", [field[1] + field[2] + f for f in ("min", "max")]

    # Prefer bounds already applied to the exact target, inline or one statement earlier.
    expr = argument_nodes(call)[1]
    statement = call
    while statement.parent and statement.parent.type != "compound_statement":
        statement = statement.parent
    prev = statement.prev_named_sibling
    if prev and prev.type == "expression_statement" and prev.named_child_count == 1:
        assignment = prev.named_children[0]
        if (assignment.type == "assignment_expression"
                and spelling(assignment.child_by_field_name("operator")) == "="
                and spelling(assignment.child_by_field_name("left")) == target):
            expr = assignment.child_by_field_name("right")
    if expr.type == "call_expression" and spelling(expr.child_by_field_name("function")) == "clamp_val":
        clamp = arguments(expr)
        if len(clamp) == 3:
            return "existing-clamp", list(clamp[1:])
    if re.fullmatch(r"\w+", obj):
        return "retain-current", [obj + "->min", obj + "->max"]
    return "unknown", None


def scan(tree, path, functions, calls):
    for node in walk(tree.root_node):
        if node.type != "function_definition":
            continue
        decl = node.child_by_field_name("declarator")
        while decl and decl.type != "function_declarator":
            decl = decl.child_by_field_name("declarator")
        if not decl:
            continue
        name = declarator_name(decl)
        key = (path, node.start_point.row + 1, name)
        parameters = [p for p in decl.child_by_field_name("parameters").named_children
                      if p.type == "parameter_declaration"]
        slots = {}
        for i, p in enumerate(parameters):
            if spelling(p.child_by_field_name("type")) == "struct cpufreq_policy":
                slots[i] = declarator_name(p.child_by_field_name("declarator"))
        fields = defaultdict(list)
        stores = defaultdict(list)
        for expr in walk(node.child_by_field_name("body")):
            if expr.type == "field_expression":
                obj = spelling(expr.child_by_field_name("argument"))
                field = spelling(expr.child_by_field_name("field"))
                assignment = expr.parent
                if (obj in slots.values() and assignment.type == "assignment_expression"
                        and assignment.child_by_field_name("left") == expr):
                    stores[obj].append((expr.start_point.row + 1, field))
                if obj in slots.values() and field in {"min", "max"}:
                    fields[obj].append((expr.start_point.row + 1, field))
            if expr.type == "call_expression":
                target = expr.child_by_field_name("function")
                calls[key].append((spelling(target), expr.start_point.row + 1, expr))
        names = [declarator_name(p.child_by_field_name("declarator")) for p in parameters]
        functions[key] = Function(slots, fields, stores, names, node.child_by_field_name("body"))


def source_paths(root):
    paths = sorted(p for p in (root / "drivers/cpufreq").rglob("*") if p.suffix in {".c", ".h"})
    paths.append(root / "include/linux/cpufreq.h")
    return paths


def analyze(root):
    parser = Parser(Language(tree_sitter_c.language()))
    paths = source_paths(root)
    functions, calls = {}, defaultdict(list)
    for file in paths:
        scan(parser.parse(file.read_bytes()), file.relative_to(root).as_posix(), functions, calls)
    by_name = defaultdict(list)
    for key in functions:
        by_name[key[2]].append(key)

    # The earlier patch moved the limits out of this function's clamp.
    (entry,) = by_name["__resolve_freq"]
    start = (entry, 0)
    pending = [start]
    parents = defaultdict(set)
    reached, sinks, unknown = set(), {}, []
    while pending:
        state = pending.pop()
        if state in reached:
            continue
        reached.add(state)
        key, slot = state
        function = functions[key]
        obj = function.slots[slot]
        if function.fields[obj]:
            sinks[state] = function.fields[obj]
        for name, line, call in calls[key]:
            for i, arg in enumerate(arguments(call)):
                if arg != obj:
                    continue
                targets = [k for k in by_name[name] if i in functions[k].slots]
                if len(targets) != 1:
                    unknown.append([key[2], line, name, i, len(targets)])
                    continue
                child = targets[0], i
                parents[child].add(state)
                pending.append(child)

    relevant = set()
    pending = list(sinks)
    while pending:
        state = pending.pop()
        if state not in relevant:
            relevant.add(state)
            pending.extend(parents[state])
    names = {key[2] for key, _ in relevant}
    stores = {key[2]: functions[key].stores[functions[key].slots[i]] for key, i in sorted(reached)
              if functions[key].stores[functions[key].slots[i]]}
    if any(len(by_name[name]) != 1 for name in names):
        raise ValueError("ambiguous definition at signature boundary")
    # All parsed direct callers, including ones with a different expression or no policy parameter.
    boundary = []
    for caller, sites in sorted(calls.items()):
        for callee, line, call in sites:
            if callee in names and caller[2] not in names:
                reason, bounds = bounds_candidate(call)
                boundary.append(dict(file=caller[0], caller=caller[2], line=line, callee=callee,
                                     args=arguments(call), reason=reason, bounds=bounds))
    return dict(files=len(paths), functions=len(functions), reachable=sorted(k[2] for k, _ in reached),
                scope=sorted(names), field_accesses={k[2]: v for (k, _), v in sorted(sinks.items())},
                direct_stores=stores, boundary=boundary, unresolved=sorted(unknown))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    print(json.dumps(analyze(cli.parse_args().source), indent=2))
