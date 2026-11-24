"""Compile the left contexts of ordered boundary rules to reachable native step tables."""
from collections import deque
import itertools
import re

from interegular import parse_pattern


def compile_rules(spec):
    # One automaton recognizes each left context as a suffix of the input seen.
    automata = [parse_pattern(".*(" + left + ")").to_fsm() for _, left, _, _ in spec.rules]
    right_masks = [[bool(re.match(right, symbol)) for symbol in spec.alphabet]
                   for _, _, _, right in spec.rules]

    def advance(states, char):
        return tuple(dfa.map.get(state, {}).get(dfa.alphabet[char], -1)
                     for dfa, state in zip(automata, states))

    start = advance([dfa.initial for dfa in automata], "!")
    ids = {start: 0}
    queue = deque([start])
    transitions = []
    while queue:
        states = queue.popleft()
        row = []
        for j, symbol in enumerate(spec.alphabet):
            rule = next(i for i, (dfa, state) in enumerate(zip(automata, states))
                        if state in dfa.finals and right_masks[i][j])
            dest = advance(states, symbol)
            if dest not in ids:
                ids[dest] = len(ids)
                queue.append(dest)
            row.append((ids[dest], rule))
        transitions.append(row)
    return transitions


def runs(values):
    start = 0
    for value, group in itertools.groupby(values):
        yield start, value
        start += sum(1 for _ in group)
