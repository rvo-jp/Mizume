"""Compose finite summaries of a scoped snapshot across calls and failures."""

from dataclasses import dataclass
from functools import cache
from itertools import permutations, product


State = tuple[int, int, int]
Relation = frozenset[tuple[State, State]]
STATES = tuple(product((0, 1), repeat=3))  # buffer x, buffer y, snapshot of x
ATOMS = ("skip", "write-x", "write-y", "read-view", "read-y", "fail")
OPERATORS = ("sequence", "recover", "choice")


@dataclass(frozen=True)
class Summary:
    normal: Relation
    failed: Relation
    bad: frozenset[State]


def simulate(code, state):
    """Enumerate outcomes and whether any observation broke the snapshot."""
    if code == "write-x":
        yield (state[0] ^ 1, state[1], state[2]), True, False
    elif code == "write-y":
        yield (state[0], state[1] ^ 1, state[2]), True, False
    elif code == "read-view":
        yield state, True, state[0] != state[2]
    elif code in ("skip", "read-y"):
        yield state, True, False
    elif code == "fail":
        yield state, False, False
    else:
        node, first, second = code
        if node == "choice":
            yield from simulate(first, state)
            yield from simulate(second, state)
            return
        for after, normal, bad in simulate(first, state):
            if normal == (node == "sequence"):
                for final, returns, bad_later in simulate(second, after):
                    yield final, returns, bad or bad_later
            else:
                yield after, normal, bad


def from_traces(code):
    normal, failed, bad = set(), set(), set()
    for before in STATES:
        for after, returns, violated in simulate(code, before):
            (normal if returns else failed).add((before, after))
            if violated:
                bad.add(before)
    return Summary(frozenset(normal), frozenset(failed), frozenset(bad))


def compose(left, right):
    return frozenset(
        (before, after)
        for before, between in left
        for entry, after in right
        if between == entry
    )


def preimage(relation, states):
    return frozenset(before for before, after in relation if after in states)


@cache
def describe(code):
    if isinstance(code, str):
        return from_traces(code)

    node, left, right = code
    a, b = describe(left), describe(right)
    if node == "choice":
        return Summary(a.normal | b.normal, a.failed | b.failed, a.bad | b.bad)
    if node == "recover":
        return Summary(
            a.normal | compose(a.failed, b.normal),
            compose(a.failed, b.failed),
            a.bad | preimage(a.failed, b.bad),
        )
    assert node == "sequence"
    return Summary(
        compose(a.normal, b.normal),
        a.failed | compose(a.normal, b.failed),
        a.bad | preimage(a.normal, b.bad),
    )


def sequence(*steps):
    result = steps[0]
    for next_step in steps[1:]:
        result = "sequence", result, next_step
    return result


def main():
    blocks = [(op, a, b) for op, a, b in product(OPERATORS, ATOMS, ATOMS)]
    programs = ATOMS + tuple(blocks) + tuple(
        code
        for op, block, atom in product(OPERATORS, blocks, ATOMS)
        for code in ((op, atom, block), (op, block, atom))
    )
    assert all(describe(code) == from_traces(code) for code in programs)

    well_formed_entry = frozenset(state for state in STATES if state[0] == state[2])
    read_after_restore = describe(sequence("write-x", "write-x", "read-view"))
    read_during_change = describe(sequence("write-x", "read-view", "write-x"))
    assert read_after_restore.normal == read_during_change.normal
    assert read_after_restore.failed == read_during_change.failed
    assert not read_after_restore.bad & well_formed_entry
    assert read_during_change.bad & well_formed_entry == well_formed_entry

    steps = ("write-x", "restore-x", "callback")
    for callback, expected_safe_orders in (("read-view", 2), ("read-y", 3)):
        safe = 0
        for order in permutations(steps):
            if order.index("write-x") > order.index("restore-x"):
                continue
            code = sequence(*(callback if step == "callback" else "write-x" for step in order))
            safe += not (describe(code).bad & well_formed_entry)
        assert safe == expected_safe_orders

    body = sequence("write-x", ("choice", "skip", "fail"), "write-x")
    assert not (describe(body).bad & well_formed_entry)
    skipped_restore = ("recover", body, "read-view")
    assert describe(skipped_restore).bad & well_formed_entry == well_formed_entry

    returns_changed = describe(sequence("write-x", "skip"))
    fails_changed = describe(sequence("write-x", "fail"))
    assert (returns_changed.normal | returns_changed.failed) == (fails_changed.normal | fails_changed.failed)
    assert returns_changed.bad == fails_changed.bad
    assert not describe(("recover", sequence("write-x", "skip"), "read-view")).bad & well_formed_entry
    assert describe(("recover", sequence("write-x", "fail"), "read-view")).bad & well_formed_entry

    restored = sequence(
        "write-x", ("recover", ("choice", "skip", "fail"), sequence("write-x", "fail")), "write-x"
    )
    assert not describe(("recover", restored, "read-view")).bad & well_formed_entry

    print(f"Composed summaries agree with direct execution for {len(programs):,} finite programs.")
    print("A re-entrant observation can distinguish identical entry/exit transfers and footprints.")
    print("The exception path needs restoration before its observer, even with no observation in the main body.")


if __name__ == "__main__":
    main()
