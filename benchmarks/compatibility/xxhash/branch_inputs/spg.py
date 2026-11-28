"""Calibrate graph-derived inputs against the compiled XXH32 reference and candidates."""
import ctypes
import json
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from benchmarks.compatibility.xxhash.xxhash_migration import UPSTREAM, direct_hash, mixing
from benchmarks.migration.public_migration import wrap
from benchmarks.support import GraphEdits, call
from .model import witnesses

LIMIT = 1048576
CASES = (
    ('new_small_length', 2, 0, False, False, False),
    ('new_rare_length', 65537, 11, False, False, False),
    ('length_and_seed', 1000003, 29, True, False, False),
    ('nested_live_bound', 253, 0, False, True, False),
    ('nested_dead_bound', 2, 0, False, True, False),
    ('bounded_length_exclusion', 2000001, 0, False, False, False),
    ('input_byte_dependency', 2, 0, False, False, True),
    ('existing_condition_shift', 16, 0, False, False, False),
    ('equivalent_new_boundary', 65537, 11, False, False, False),
)
SEED = 0x80000000
SHARED_END = '.dylib' if sys.platform == 'darwin' else '.so'
DATA = (ctypes.c_ubyte * LIMIT).from_buffer_copy(bytes((131*i + i//251) % 256 for i in range(LIMIT)))


def library(binary, graph, name):
    response, result = call(binary, graph, 'build', {'artifact': 'dylib', 'output': name})
    assert not response['isError'], result
    entry = ctypes.CDLL(str(graph.parent / name)).XXH32
    entry.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint32)
    entry.restype = ctypes.c_uint32
    return entry


def edit(graph, name, bound, offset, fixed_seed, nested, data_dependent):
    state = json.loads(graph.read_bytes())
    nodes = state['nodes']
    export, = [node for node in nodes.values() if node.get('kind') == 'c_export' and node['symbol'] == 'XXH32']
    ident = export['function']
    fn = nodes[str(ident)]
    body = nodes[str(fn['body'])]
    before, = [key for key in body['statements'] if nodes[str(key)]['kind'] == 'if']
    if name == 'existing_condition_shift':
        guard = nodes[str(nodes[str(before)]['condition'])]
        literal = guard['left']
        assert nodes[str(literal)] == {'kind': 'size', 'value': 15}
        return [{'op': 'replace', 'id': literal, 'node': {'kind': 'size', 'value': 16}}]

    e = GraphEdits(state['revision'], state['next_id'])
    length, = [key for key in body['statements'] if nodes[str(key)].get('name') == 'length']
    result = e.node('let', name='released_hash', ty='i32', value=fn['result'])
    adjusted = e.node('let', name='length_adjusted', ty='size', value=e.binary(
        'size_add', e.read(length), e.node('size', value=offset)))
    lo = e.binary('size_less_than', e.node('size', value=bound + offset - 1), e.read(adjusted))
    hi = e.binary('size_less_than', e.read(adjusted), e.node('size', value=bound + offset + 1))
    guard = e.binary('and', lo, hi)
    if fixed_seed:
        seed = e.binary('equal', e.read(fn['params'][1]), e.integer(wrap(SEED)))
        guard = e.binary('and', guard, seed)
    if data_dependent:
        first = e.node('view_byte', view=e.read(fn['params'][0]), index=e.node('size', value=0))
        guard = e.binary('and', guard, e.binary('equal', first, e.integer(0)))
    xor = e.binary('bit_xor', e.read(result), e.integer(0 if name == 'equivalent_new_boundary' else 1))
    action = e.node('set', binding=result, value=xor)
    empty = lambda: e.node('block', statements=[])
    branch = e.node('if', condition=guard, then_block=e.node('block', statements=[action]), else_block=empty())
    if nested:
        parent = e.binary('size_less_than', e.node('size', value=15), e.read(length))
        branch = e.node('if', condition=parent, then_block=e.node('block', statements=[branch]), else_block=empty())
    output = e.read(result)
    return [*e.requests[1:],
            {'op': 'replace', 'id': fn['body'], 'node': {**body, 'statements': [*body['statements'], result, adjusted, branch]}},
            {'op': 'replace', 'id': ident, 'node': {**fn, 'result': output}}]


def require_upstream(checkout):
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=checkout, text=True).strip()
    changes = subprocess.check_output(['git', 'status', '--porcelain'], cwd=checkout)
    if head != UPSTREAM or changes:
        raise ValueError('expected the pinned clean xxHash checkout')


if __name__ == '__main__':
    binary, z3, upstream = [Path(value).resolve() for value in sys.argv[1:]]
    require_upstream(upstream)
    with TemporaryDirectory(prefix='mizume-branch-evidence-') as temp:
        root = Path(temp).resolve()
        original = root / 'base.spg.json'
        e = GraphEdits(); round_fn, finish = mixing(e, 'migrated'); direct_hash(e, round_fn, finish, True)
        e.commit(binary, original)
        before = json.loads(original.read_bytes())
        base = library(binary, original, 'base' + SHARED_END)
        oracle = root / ('upstream' + SHARED_END)
        shared = '-dynamiclib' if sys.platform == 'darwin' else '-shared'
        subprocess.run(['clang', '-std=c17', '-O2', shared, '-fPIC', upstream/'xxhash.c', '-o', oracle], check=True, timeout=30)
        expected = ctypes.CDLL(str(oracle)).XXH32
        expected.argtypes, expected.restype = base.argtypes, base.restype
        rows = []
        for scenario in CASES:
            name, length, offset, fixed_seed, nested, dependency = scenario
            directory = root / name; directory.mkdir(); graph = directory / 'candidate.spg.json'
            shutil.copy2(original, graph)
            reply, body = call(binary, graph, 'apply', {'revision': 1, 'edits': edit(graph, *scenario)})
            assert not reply['isError'], body
            new = library(binary, graph, 'candidate' + SHARED_END)
            started = perf_counter_ns()
            derived = witnesses(z3, before, json.loads(graph.read_bytes()), 'XXH32', LIMIT)
            analysis_ns = perf_counter_ns() - started
            for sample in derived:
                if sample['status'] == 'candidate':
                    n, seed = sample['length'], sample['seed']
                    sample['expected'] = expected(DATA, n, seed)
                    sample['prior'] = base(DATA, n, seed)
                    sample['observed'] = new(DATA, n, seed)
                    assert sample['expected'] == sample['prior']
                    sample['regression'] = sample['observed'] != sample['expected']
            designated_seed = SEED if fixed_seed else 0
            labelled = {'length': min(length, LIMIT), 'seed': designated_seed,
                        'expected': expected(DATA, min(length, LIMIT), designated_seed),
                        'observed': new(DATA, min(length, LIMIT), designated_seed)}
            labelled['regression'] = labelled['expected'] != labelled['observed']
            rows.append(dict(name=name, known_length=length, known_sample=labelled, witnesses=derived, analysis_ns=analysis_ns))
        print(json.dumps(rows, indent=2))
