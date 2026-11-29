"""Compare accepted streams and exact additive observations of byte machines."""

from collections import deque
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Machine:
    # Each transition gives the next mode and an event bitset.
    transitions: tuple[tuple[tuple[int, int], ...], ...]
    final: tuple[int | None, ...]
    initial: int = 0


@dataclass(frozen=True)
class Edge:
    byte: int
    target: tuple[int, int]
    left_event: int
    right_event: int


def product(left, right, alphabet):
    start = (left.initial, right.initial)
    prefixes = {start: b""}
    edges = {}
    predecessors = {}
    queue = deque([start])
    while queue:
        pair = queue.popleft()
        a, b = pair
        row = []
        for byte in alphabet:
            next_a, event_a = left.transitions[a][byte]
            next_b, event_b = right.transitions[b][byte]
            target = (next_a, next_b)
            row.append(Edge(byte, target, event_a, event_b))
            predecessors.setdefault(target, []).append((pair, byte))
            if target not in prefixes:
                prefixes[target] = prefixes[pair] + bytes([byte])
                queue.append(target)
        edges[pair] = row
    return start, prefixes, edges, predecessors


def accepting_suffixes(predecessors, accepting):
    queue = deque(accepting)
    suffixes = dict.fromkeys(accepting, b"")
    while queue:
        pair = queue.popleft()
        for predecessor, byte in predecessors.get(pair, ()):
            if predecessor not in suffixes:
                suffixes[predecessor] = bytes([byte]) + suffixes[pair]
                queue.append(predecessor)
    return suffixes


def difference(left: Machine, right: Machine, observe: Callable[[int], int], alphabet=range(256)):
    """Return acceptance and weight witnesses. None means equal on every stream."""
    start, prefixes, edges, predecessors = product(left, right, alphabet)
    acceptance = None
    accepted_pairs = {}
    for pair, prefix in prefixes.items():
        a, b = pair
        end_a, end_b = left.final[a], right.final[b]
        if end_a is None or end_b is None:
            if acceptance is None and ((end_a is None) != (end_b is None)):
                acceptance = prefix
        else:
            accepted_pairs[pair] = observe(end_a) - observe(end_b)
    suffixes = accepting_suffixes(predecessors, accepted_pairs)
    if start not in suffixes:
        return acceptance, None

    # Each potential is the observed difference along one path from start.
    # A conflicting path followed by an accepting suffix gives two accepted
    # streams with differing residuals. At least one distinguishes the modes.
    paths = {start: (0, b"")}
    queue = deque([start])
    while queue:
        pair = queue.popleft()
        offset, prefix = paths[pair]
        if pair in accepted_pairs and offset + accepted_pairs[pair] != 0:
            return acceptance, prefix
        for edge in edges[pair]:
            if edge.target not in suffixes:
                continue
            next_offset = offset + observe(edge.left_event) - observe(edge.right_event)
            next_prefix = prefix + bytes([edge.byte])
            if edge.target in paths:
                prior_offset, prior_prefix = paths[edge.target]
                if next_offset != prior_offset:
                    suffix = suffixes[edge.target]
                    proposed = [prior_prefix + suffix, next_prefix + suffix]
                    return acceptance, next(data for data in proposed if
                                            run(left, data, observe) != run(right, data, observe))
            else:
                paths[edge.target] = next_offset, next_prefix
                queue.append(edge.target)
    return acceptance, None


def run(machine, data, observe):
    mode = machine.initial
    total = 0
    for byte in data:
        mode, event = machine.transitions[mode][byte]
        total += observe(event)
    end = machine.final[mode]
    return None if end is None else total + observe(end)


def alphabet_for(left, right):
    """Prefer a readable byte from each distinct pair of transition columns."""
    representatives = {}
    for i in (*b"abcdef", *range(256)):
        shape = tuple(row[i] for machine in (left, right) for row in machine.transitions)
        representatives.setdefault(shape, i)
    return representatives.values()


def last_span_difference(left, right, begin, end, *, unreported=1):
    # Positions are represented by equality classes. Input never revisits a
    # position. Keep the cursor in class 0; each consumed byte gives a fresh
    # class 7 distinct from the cursor and all six stored coordinates.
    absent = -1
    cap = unreported + 1
    initial = (left.initial, right.initial, 0, 0, (absent,) * 6)
    queue = deque([(initial, b"")])
    seen = {initial}
    alphabet = alphabet_for(left, right)

    def advance(positions, count, events, next_coordinate):
        opened, record_start, record_end = positions
        if events & begin:
            opened = 0
        if events & end:
            record_start, record_end = opened, next_coordinate
            count = min(count + 1, cap)
        return (opened, record_start, record_end), count

    def normalize(positions, cursor):
        labels = {absent: absent, cursor: 0}
        return tuple(labels.setdefault(value, len(labels) - 1) for value in positions)

    while queue:
        state, prefix = queue.popleft()
        a, b, count_a, count_b, positions = state
        last = left.final[a], right.final[b]
        if last[0] is not None and last[1] is not None:
            left_end, total_a = advance(positions[:3], count_a, last[0], 0)
            right_end, total_b = advance(positions[3:], count_b, last[1], 0)
            if (left_end[1:] if total_a > unreported else None) != (
                right_end[1:] if total_b > unreported else None
            ):
                return prefix, len(seen)
        for byte in alphabet:
            next_a, event_a = left.transitions[a][byte]
            next_b, event_b = right.transitions[b][byte]
            pos_a, count_after_a = advance(positions[:3], count_a, event_a, 7)
            pos_b, count_after_b = advance(positions[3:], count_b, event_b, 7)
            target = (next_a, next_b, count_after_a, count_after_b, normalize(pos_a + pos_b, 7))
            if target not in seen:
                seen.add(target)
                queue.append((target, prefix + bytes([byte])))
    return None, len(seen)
