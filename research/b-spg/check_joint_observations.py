"""Check whether one observer can distinguish protected inputs in a finite model."""

from itertools import combinations, product


def projection(traces, events):
    return {tuple(trace[event] for event in events) for trace in traces}


def distinguishes(program, events, released):
    """Compare possible observations wherever the approved release is the same."""
    for left, right in combinations(program, 2):
        if released(left) != released(right):
            continue
        if projection(program[left], events) != projection(program[right], events):
            return True
    return False


def main():
    markers = ("A", "B")
    states = tuple(product(markers, (False, True)))
    pairs = tuple(product(markers, repeat=2))
    independent = {state: {(*pair, state[0]) for pair in pairs} for state in states}

    # Both interfaces can emit either marker. Their combination reveals the flag.
    coupled = {
        state: {trace for trace in traces if (trace[0] == trace[1]) == state[1]}
        for state, traces in independent.items()
    }
    # The first status reveals the area before the third event releases it.
    early = {
        state: {trace for trace in traces if trace[0] == state[0]}
        for state, traces in independent.items()
    }
    fixed = {state: {("A", "B", state[0])} for state in states}

    def before_release(_):
        return ()

    def after_release(state):
        return state[0]

    assert all(candidate[state] and candidate[state] <= independent[state]
               for candidate in (coupled, early, fixed) for state in states)
    assert not distinguishes(independent, (0, 1), before_release)
    assert not distinguishes(fixed, (0, 1), before_release)
    assert not distinguishes(coupled, (0,), before_release)
    assert not distinguishes(coupled, (1,), before_release)
    assert distinguishes(coupled, (0, 1), before_release)
    assert distinguishes(coupled, (0, 1, 2), after_release)
    assert distinguishes(early, (0,), before_release)
    assert not distinguishes(early, (0, 1, 2), after_release)
    assert not distinguishes(independent, (0, 1, 2), after_release)

    counts = {(left, right): {(left + right, left)} for left, right in product(range(2), repeat=2)}
    assert not distinguishes(counts, (0,), sum)
    assert distinguishes(counts, (0, 1), sum)

    print("Checked jointly visible notices, their release phase, and retained earlier results.")


if __name__ == "__main__":
    main()
