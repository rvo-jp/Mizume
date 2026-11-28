"""Check a bounded set of branch witnesses derived from two versions of an SPG."""
from dataclasses import dataclass
import re
import subprocess


@dataclass(frozen=True)
class Term:
    sort: str
    smt: str


BYTE_INPUT = Term('byte_view', 'fixture')
LENGTH = Term('size', 'length')
SEED = Term('i32', 'seed')


def constant(sort, value):
    if sort == 'bool':
        return Term(sort, 'true' if value else 'false')
    bits = 64 if sort == 'size' else 32
    return Term(sort, f'(_ bv{value % (1 << bits)} {bits})')


def logical(op, *terms):
    return Term('bool', f'({op} ' + ' '.join(term.smt for term in terms) + ')')


OPERATIONS = {
    'size_add': ('bvadd', 'size'), 'size_subtract': ('bvsub', 'size'), 'size_less_than': ('bvult', 'bool'),
    'add': ('bvadd', 'i32'), 'subtract': ('bvsub', 'i32'), 'multiply': ('bvmul', 'i32'),
    'bit_xor': ('bvxor', 'i32'), 'equal': ('=', 'bool'), 'less_than': ('bvslt', 'bool'),
    'and': ('and', 'bool'), 'or': ('or', 'bool'),
}


def expression(nodes, ident, bindings):
    node = nodes[str(ident)]
    kind = node['kind']
    if kind in ('size', 'i32', 'bool'):
        return constant(kind, node['value'])
    if kind == 'read':
        return bindings.get(node['binding'])
    if kind == 'view_len':
        return LENGTH if expression(nodes, node['view'], bindings) == BYTE_INPUT else None
    if kind == 'size_low_i32':
        term = expression(nodes, node['value'], bindings)
        return Term('i32', f'((_ extract 31 0) {term.smt})') if term else None
    if kind == 'binary' and node['op'] in OPERATIONS:
        op, result = OPERATIONS[node['op']]
        left = expression(nodes, node['left'], bindings)
        right = expression(nodes, node['right'], bindings)
        if left and right:
            return Term(result, f'({op} {left.smt} {right.smt})')
    return None


@dataclass(frozen=True)
class Guard:
    path: tuple
    condition: Term | None


def guards(graph, name):
    nodes = graph['nodes']
    export, = [node for node in nodes.values() if node.get('kind') == 'c_export' and node['symbol'] == name]
    assert export['signature']['params'] == ['const_bytes', 'u32']
    function = nodes[str(export['function'])]
    result = {}

    def assigned(block):
        for ident in nodes[str(block)]['statements']:
            node = nodes[str(ident)]
            kind = node['kind']
            if kind == 'set':
                yield node['binding']
            elif kind == 'if':
                yield from assigned(node['then_block'])
                yield from assigned(node['else_block'])
            elif kind == 'while':
                yield from assigned(node['body'])

    def walk(block, initial, path):
        env = initial.copy()
        for ident in nodes[str(block)]['statements']:
            node = nodes[str(ident)]
            kind = node['kind']
            if kind == 'let':
                env[ident] = expression(nodes, node['value'], env)
            elif kind == 'set':
                env[node['binding']] = expression(nodes, node['value'], env)
            elif kind == 'if':
                cond = expression(nodes, node['condition'], env)
                result[ident] = Guard(path, cond)
                when_true = walk(node['then_block'], env, (*path, cond))
                when_false = walk(node['else_block'], env, (*path, logical('not', cond) if cond else None))
                env = {key: when_true[key] if when_true[key] == when_false[key] else None for key in env}
            elif kind == 'while':
                # Iteration-dependent state cannot be inferred from a single entry witness.
                for assigned_id in assigned(node['body']):
                    env[assigned_id] = None
        return env

    walk(function['body'], dict(zip(function['params'], (BYTE_INPUT, SEED), strict=True)), ())
    return result


def solving(z3, predicates, max_len):
    if any(term is None for term in predicates):
        return {'status': 'unsupported'}
    forms = ''.join(f'(assert {term.smt})\n' for term in predicates)
    query = f'''(set-logic QF_BV)
(set-option :pp.bv-literals false)
(declare-fun length () (_ BitVec 64))
(declare-fun seed () (_ BitVec 32))
(assert (bvule length (_ bv{max_len} 64)))
{forms}(check-sat)
(get-value (length seed))
'''
    result = subprocess.run([z3, '-in', '-smt2', '-t:1000'], input=query, text=True,
                            capture_output=True, timeout=4)
    lines = result.stdout.splitlines()
    if not lines or lines[0] not in ('sat', 'unsat'):
        raise ValueError((result.returncode, result.stdout, result.stderr))
    if lines[0] == 'unsat':
        return {'status': 'unreachable_in_scope'}
    asked = {key: int(value) for key, value in re.findall(r'\((length|seed) \(_ bv(\d+) (?:64|32)\)\)', result.stdout)}
    if asked.keys() != {'length', 'seed'}:
        raise ValueError(result.stdout)
    return {'status': 'candidate', **asked}


def query_change(z3, previous, candidate, limit):
    if previous == candidate:
        return None
    if previous is None or previous.path != candidate.path:
        predicates = (*candidate.path, candidate.condition)
    elif previous.condition and candidate.condition:
        predicates = (*candidate.path, logical('xor', previous.condition, candidate.condition))
    else:
        predicates = (*candidate.path, None)
    return solving(z3, predicates, limit)


def witnesses(z3, before, after, name, max_len):
    original = guards(before, name)
    derived = []
    for ident, candidate in guards(after, name).items():
        result = query_change(z3, original.get(ident), candidate, max_len)
        if result is not None:
            derived.append({'guard': ident, **result})
    return derived
