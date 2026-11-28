"""Give Clang's typed AST the same public boundary and branch changes."""
import ctypes
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from .model import BYTE_INPUT, LENGTH, SEED as SEED_TERM, Guard, Term, constant, logical, query_change
from .spg import CASES, DATA, LIMIT, SEED, SHARED_END, require_upstream

HEADER = '#include <span>\n#include <cstddef>\n#include <cstdint>\n'
PREFIX = '''extern "C" uint32_t approved_XXH32(const void*, size_t, uint32_t);
uint32_t examine_candidate(std::span<const uint8_t> bytes, uint32_t seed) {
    uint32_t result = approved_XXH32(bytes.data(), bytes.size(), seed);
    const size_t length = bytes.size();
'''
WRAPPER = '''    return result;
}
extern "C" uint32_t candidate(const void *input, size_t length, uint32_t seed) {
    return examine_candidate(std::span(static_cast<const uint8_t*>(input), length), seed);
}
'''


def source(case, previous):
    name, bound, offset, fixed_seed, nested, data_dependent = case
    if name == 'existing_condition_shift':
        ceiling = 15 if previous else 16
        return PREFIX + f'''    if (size_t{{{ceiling}}} < length) {{ return result; }}
    if (length == size_t{{16}}) {{ result ^= uint32_t{{1}}; }}
''' + WRAPPER
    if previous:
        return PREFIX + WRAPPER
    expression = f'size_t{{{bound+offset-1}}} < adjusted && adjusted < size_t{{{bound+offset+1}}}'
    if fixed_seed:
        expression += f' && seed == uint32_t{{{SEED}u}}'
    if data_dependent:
        expression += ' && bytes[0] == 0'
    branch = f'if ({expression}) {{ result ^= uint32_t{{{0 if name == "equivalent_new_boundary" else 1}}}; }}'
    if nested:
        branch = f'if (size_t{{15}} < length) {{ {branch} }}'
    return PREFIX + f'    const size_t adjusted = length + size_t{{{offset}}};\n    {branch}\n' + WRAPPER


def known_type(node):
    ty = node.get('type', {})
    name = ty.get('desugaredQualType', ty.get('qualType', '')).removeprefix('const ')
    if name == 'unsigned long':
        return 'size'
    if name in ('unsigned int', 'int'):
        return 'i32'
    if name == 'bool':
        return 'bool'
    if name == 'std::span<const unsigned char>':
        return 'byte_view'
    return None


def interpret(node, bindings):
    kind = node['kind']
    children = node.get('inner', [])
    sort = known_type(node)
    if kind == 'IntegerLiteral' and sort:
        return constant(sort, int(node['value']))
    if kind == 'CXXBoolLiteralExpr':
        return constant('bool', node['value'])
    if kind == 'DeclRefExpr':
        return bindings.get(node['referencedDecl']['id'])
    if kind in ('CXXFunctionalCastExpr', 'InitListExpr', 'ParenExpr', 'ImplicitCastExpr') and len(children) == 1:
        item = interpret(children[0], bindings)
        if item and item.sort != sort and node.get('castKind') == 'IntegralCast':
            if item.sort == 'i32' and sort == 'size':
                extender = 'sign_extend' if children[0]['type']['qualType'] == 'int' else 'zero_extend'
                return Term('size', f'((_ {extender} 32) {item.smt})')
            return None
        return item
    if kind == 'CXXMemberCallExpr' and len(children) == 1:
        member = children[0]
        operands = member.get('inner', [])
        if member.get('name') == 'size' and len(operands) == 1 and interpret(operands[0], bindings) == BYTE_INPUT:
            return LENGTH
    if kind == 'BinaryOperator' and len(children) == 2:
        left, right = (interpret(child, bindings) for child in children)
        if left and right and left.sort == right.sort:
            operator = node['opcode']
            if operator == '<':
                op = 'bvslt' if left.sort == 'i32' and children[0]['type']['qualType'] == 'int' else 'bvult'
            else:
                op = {'+':'bvadd', '-':'bvsub', '==':'=', '&&':'and', '||':'or'}.get(operator)
            if op:
                return Term(sort, f'({op} {left.smt} {right.smt})')
    return None


def parse_guards(clang, source, pch=None):
    options = [] if pch is None else ['-include-pch', pch]
    doc = subprocess.check_output([clang, '-std=c++20', *options,
        '-Xclang', '-ast-dump=json', '-Xclang', '-ast-dump-filter=examine_candidate',
        '-fsyntax-only', source], timeout=12)
    function = json.loads(doc)
    view, seed, body = function['inner']
    assert [known_type(view), known_type(seed), body['kind']] == ['byte_view', 'i32', 'CompoundStmt']
    result = []

    def walk(block, initial, path):
        env = initial.copy()
        for statement in block.get('inner', []):
            kind = statement['kind']
            children = statement.get('inner', [])
            if kind == 'DeclStmt':
                for declared in children:
                    value = declared.get('inner', [])
                    env[declared['id']] = interpret(value[0], env) if len(value) == 1 else None
            elif kind == 'IfStmt':
                cond = interpret(children[0], env)
                result.append(Guard(path, cond))
                when_true = walk(children[1], env, (*path, cond))
                when_false = walk(children[2], env, (*path, logical('not', cond) if cond else None)) if len(children) > 2 else env
                env = {key: when_true[key] if when_true[key] == when_false[key] else None for key in env}
            elif kind == 'CompoundAssignOperator':
                left = children[0]
                env[left['referencedDecl']['id']] = None
        return env

    walk(body, {view['id']: BYTE_INPUT, seed['id']: SEED_TERM}, ())
    return result



def witnesses(z3, before, after):
    results = []
    for index, candidate in enumerate(after):
        previous = before[index] if index < len(before) else None
        result = query_change(z3, previous, candidate, LIMIT)
        if result is not None:
            results.append({'guard_index': index, **result})
    return results


def check(observe, reference, row):
    for item in row:
        if item['status'] == 'candidate':
            n, seed = item['length'], item['seed']
            item['expected'] = reference(DATA, n, seed)
            item['observed'] = observe(DATA, n, seed)
            item['regression'] = item['observed'] != item['expected']


if __name__ == '__main__':
    clang = 'clang++'
    z3, upstream = [Path(arg).resolve() for arg in sys.argv[1:]]
    require_upstream(upstream)
    with TemporaryDirectory(prefix='mizume-typed-cpp-control-') as temp:
        root = Path(temp).resolve()
        header = root/'prefix.h'
        header.write_text(HEADER)
        pch = root/'prefix.pch'
        started = perf_counter_ns()
        subprocess.run([clang, '-std=c++20', '-x', 'c++-header', header, '-o', pch], check=True, timeout=30)
        header_ns = perf_counter_ns()-started
        reference_obj = root/'upstream.o'
        subprocess.run(['clang', '-O2', '-fPIC', '-DXXH_NAMESPACE=approved_', '-c', upstream/'xxhash.c', '-o', reference_obj],
                       check=True, timeout=30)
        results = []
        for case in CASES:
            name = case[0]
            old, new = root/f'{name}-before.cpp', root/f'{name}-after.cpp'
            old.write_text(source(case, True))
            new.write_text(source(case, False))
            image = root/(name + SHARED_END)
            shared = '-dynamiclib' if sys.platform == 'darwin' else '-shared'
            subprocess.run([clang, '-std=c++20', '-include', header, '-O2', shared, '-fPIC',
                            new, reference_obj, '-o', image], check=True, timeout=30)
            module = ctypes.CDLL(str(image))
            reference, observe = module.approved_XXH32, module.candidate
            for fn in (reference, observe):
                fn.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32)
                fn.restype = ctypes.c_uint32
            before = parse_guards(clang, old, pch)
            started = perf_counter_ns()
            after = parse_guards(clang, new, pch)
            projection_ns = perf_counter_ns()-started
            started = perf_counter_ns()
            projected = witnesses(z3, before, after)
            solver_ns = perf_counter_ns()-started
            check(observe, reference, projected)
            results.append(dict(name=name, ast_ns=projection_ns, solver_ns=solver_ns, witnesses=projected))
        print(json.dumps({'precompiled_header_ns':header_ns, 'results':results}, indent=2))
