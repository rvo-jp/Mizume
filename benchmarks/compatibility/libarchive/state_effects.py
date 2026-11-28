"""Summarize field dependencies in the configured libarchive reader translation units."""
from collections import Counter, deque
import json
from pathlib import Path
import shlex
import subprocess

READER_UNITS = {
    "archive_read.c",
    "archive_virtual.c",
    "archive_read_data_into_fd.c",
    "archive_check_magic.c",
}


def walk(node):
    yield node
    for child in node.get('inner', ()):
        yield from walk(child)


def configured_reader_units(build):
    commands = json.loads((build / "compile_commands.json").read_bytes())
    seen = set()
    for spec in commands:
        source_name = Path(spec["file"]).name
        if source_name not in READER_UNITS or source_name in seen:
            continue
        seen.add(source_name)
        argv = shlex.split(spec["command"])
        outfile = argv.index("-o")
        del argv[outfile:outfile + 2]
        argv.remove("-c")
        argv.extend(["-Xclang", "-ast-dump=json", "-fsyntax-only"])
        yield json.loads(subprocess.check_output(argv, cwd=spec["directory"], timeout=30))
    if seen != READER_UNITS:
        raise ValueError(f"missing reader compile commands: {sorted(READER_UNITS - seen)}")


def type_name(node):
    spec = node.get('type', {})
    return spec.get('desugaredQualType', spec.get('qualType', '')).removeprefix('const ').removesuffix(' *')


def member(node):
    children = node.get('inner', ())
    if node.get('kind') == 'MemberExpr' and len(children) == 1:
        return f'{type_name(children[0])}.{node["name"]}'
    return None


def referenced_function(node):
    found = node.get('referencedDecl', {})
    return found.get('name') if found.get('kind') == 'FunctionDecl' else None


def callable_name(callee, dispatch):
    for node in walk(callee):
        direct = referenced_function(node)
        if direct:
            return direct
        indirect = dispatch.get(member(node))
        if indirect:
            return indirect
    return None


def functions(build, constructor):
    bodies = {}
    slots = []
    initializer = {}
    for ast in configured_reader_units(build):
        for node in walk(ast):
            kind, name = node.get('kind'), node.get('name')
            if kind == 'FunctionDecl':
                for body in node.get('inner', ()):
                    if name and body.get('kind') == 'CompoundStmt':
                        bodies[name] = body
            if kind == 'RecordDecl' and name == 'archive_vtable' and node.get('completeDefinition'):
                fields = [child['name'] for child in node['inner'] if child.get('kind') == 'FieldDecl']
                assert not slots or slots == fields
                slots = fields
            if kind == 'VarDecl' and type_name(node) == 'struct archive_vtable':
                initial = [x for x in node.get('inner', ()) if x.get('kind') == 'InitListExpr']
                if initial:
                    assert len(initial) == 1
                    initializer[name] = initial[0]['inner']
    table = set()
    for node in walk(bodies[constructor]):
        if node.get('opcode') == '=' and member(node['inner'][0]) == 'struct archive.vtable':
            table.update(ref['referencedDecl']['name'] for ref in walk(node['inner'][1])
                         if ref.get('referencedDecl', {}).get('name') in initializer)
    selected, = table
    dispatch = {}
    for slot, expr in zip(slots, initializer[selected], strict=True):
        name = callable_name(expr, {})
        if name:
            dispatch[f'struct archive_vtable.{slot}'] = name
    return bodies, dispatch


def shape(node):
    kind = node.get('kind')
    children = node.get('inner', ())
    if kind in ('ImplicitCastExpr', 'ParenExpr') and len(children) == 1:
        return shape(children[0])
    ref = node.get('referencedDecl', {}).get('name')
    return tuple(k for k in (kind, node.get('opcode'), member(node), ref, node.get('value'),
                             *map(shape, children)) if k is not None)


def local_writes(root, trace=()):
    children = root.get('inner', ())
    if root.get('kind') == 'IfStmt':
        cond, *branches = children
        for sense, child in zip((True, False), branches):
            yield from local_writes(child, (*trace, (sense, shape(cond))))
        return
    if root.get('opcode') == '=' and len(children) == 2:
        path = member(children[0])
        if path and path.startswith('struct archive.'):
            yield path, trace, shape(children[1])
    for child in children:
        yield from local_writes(child, trace)


def dependencies(bodies, dispatch):
    data = {}
    for name, body in bodies.items():
        fields, calls, direct = set(), set(), set()
        for node in walk(body):
            if node.get('castKind') == 'LValueToRValue':
                inner = node.get('inner', ())
                accessed = member(inner[0]) if len(inner) == 1 else None
                if accessed:
                    fields.add(accessed)
            if node.get('kind') == 'CallExpr':
                callee = node['inner'][0]
                if name_ := callable_name(callee, dispatch):
                    calls.add(name_)
                if direct_name := callable_name(callee, {}):
                    direct.add(direct_name)
        data[name] = (fields, calls, direct)
    return data


def reader_path(accesses, start, field, with_dispatch):
    queue = deque([(start,)])
    seen = {start}
    while queue:
        path = queue.popleft()
        data = accesses.get(path[-1])
        if not data:
            continue
        fields, calls, direct = data
        if field in fields:
            return path
        for step in sorted((calls if with_dispatch else direct) - seen):
            seen.add(step)
            queue.append((*path, step))
    return None



def inspect_probe(build, constructor, probe):
    bodies, dispatch = functions(build, constructor)
    writes = Counter(local_writes(bodies[probe]))
    return writes, dependencies(bodies, dispatch)


def change_in_writes(before, after):
    return dict(added=list((after - before).elements()), removed=list((before - after).elements()))
