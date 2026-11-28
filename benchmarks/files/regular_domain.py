"""Compare deterministic stream transformations on a regular input language."""

from collections import deque
from dataclasses import dataclass

from benchmarks.files.stream_transducer import Transducer, Transition, remove_prefix


@dataclass(frozen=True)
class Domain:
    """Start at state zero, use -1 to reject a prefix, accept EOF in final states."""

    steps: tuple[tuple[int, ...], ...]
    final: tuple[bool, ...]
    alphabet: tuple[int, ...] = tuple(range(256))

    def completions(self):
        """Get the shortest accepted continuation from every coaccessible state."""
        reverse = [[] for _ in self.steps]
        for state, row in enumerate(self.steps):
            for byte in self.alphabet:
                target = row[byte]
                if target >= 0:
                    reverse[target].append(state)
        distance = {state: 0 for state, final in enumerate(self.final) if final}
        queue = deque(distance)
        while queue:
            target = queue.popleft()
            for source in reverse[target]:
                if source not in distance:
                    distance[source] = distance[target] + 1
                    queue.append(source)

        choices = {state: b"" for state, steps in distance.items() if not steps}
        for state in sorted(distance, key=distance.get):
            if distance[state]:
                row = self.steps[state]
                byte = next(byte for byte in self.alphabet
                            if distance.get(row[byte]) == distance[state] - 1)
                choices[state] = bytes([byte]) + choices[row[byte]]
        return choices

    def accepts(self, data):
        state = 0
        for byte in data:
            state = self.steps[state][byte]
            if state < 0:
                return False
        return self.final[state]


def equivalent_on(before, after, scope):
    completions = scope.completions()
    queue = deque([(0, 0, 0, b"", b"", b"")])
    visited = {}
    witness = None
    compared = 0
    while queue:
        left, right, scope_state, early, late, prefix = queue.popleft()
        suffix = completions.get(scope_state)
        if suffix is None or (witness is not None and len(prefix) + len(suffix) > len(witness)):
            continue
        key = (left, right, scope_state)
        if key in visited and visited[key] == (early, late):
            continue
        # A shared completion determines the only residual which can cancel.
        # An alternate prefix with that residual behaves the same for every suffix.
        a, b = before.advance(left, suffix), after.advance(right, suffix)
        if early + a.output + before.finish[a.state] != late + b.output + after.finish[b.state]:
            candidate = prefix + suffix
            if witness is None or (len(candidate), candidate) < (len(witness), witness):
                witness = candidate
            continue
        assert key not in visited
        visited[key] = (early, late)
        for byte in scope.alphabet:
            target = scope.steps[scope_state][byte]
            if target not in completions:
                continue
            if witness is not None and len(prefix) + 1 + len(completions[target]) > len(witness):
                continue
            x, y = before.rows[left][byte], after.rows[right][byte]
            first, second = remove_prefix(early + x.output, late + y.output)
            compared += 1
            queue.append((x.state, y.state, target, first, second, prefix + bytes([byte])))
    if witness is not None:
        assert scope.accepts(witness) and before.observe(witness) != after.observe(witness)
        return {"status": "different", "input": list(witness)}
    return {"status": "equivalent", "reachable_pairs": len(visited), "checked_steps": compared}


def language_marker(scope):
    """Emit one acceptance byte at EOF and no bytes during the walk."""
    bad = len(scope.steps)
    rows = tuple(tuple(Transition(step if step >= 0 else bad, b"") for step in row)
                 for row in scope.steps)
    return Transducer((*rows, (Transition(bad, b""),) * 256),
                      tuple(bytes([int(accepted)]) for accepted in (*scope.final, False)))


def guarded(transform, scope):
    """Fuse input acceptance into a generated transform and describe accepted EOF."""
    states = [(0, 0)]
    identifier = {states[0]: 0}
    rows, finals, accepted = [], [], []
    sink = (0, -1)

    def entry(key, output):
        if key not in identifier:
            identifier[key] = len(states)
            states.append(key)
        return Transition(identifier[key], output)

    for transform_state, scope_state in states:
        if scope_state < 0:
            rows.append((entry(sink, b""),) * 256)
            finals.append(b"")
            accepted.append(False)
            continue
        can_finish = scope.final[scope_state]
        rows.append(tuple(entry((item.state, aimed), item.output) if aimed >= 0 else entry(sink, b"")
                          for item, aimed in zip(transform.rows[transform_state],
                                                scope.steps[scope_state], strict=True)))
        finals.append(transform.finish[transform_state] if can_finish else b"")
        accepted.append(can_finish)
    return Transducer(tuple(rows), tuple(finals)), tuple(accepted)
