"""Finite counterexamples for interpreting messages across a live revision."""

from collections import deque
from dataclasses import dataclass, replace
from functools import cache
from itertools import combinations, product


def derive_decoder(deliveries):
    """Build a decoder for finite (observation, required meaning) pairs."""
    decoder = {}
    for observation, meaning in deliveries:
        if observation in decoder and decoder[observation] != meaning:
            return None
        decoder[observation] = meaning
    return decoder


@dataclass(frozen=True)
class DeliveryState:
    old_sender: bool
    old_pending: bool
    old_replay: bool


def old_delivery_path(initial):
    """Search the ordinary delivery steps for a future old-format delivery."""
    pending = deque([(initial, ())])
    visited = {initial}
    while pending:
        state, path = pending.popleft()
        if state.old_pending:
            return (*path, "deliver old message")
        sources = (
            (state.old_sender, "send old message"),
            (state.old_replay, "replay old message"),
        )
        for enabled, operation in sources:
            if enabled:
                queued = replace(state, old_pending=True)
                if queued not in visited:
                    pending.append((queued, (*path, operation)))
                    visited.add(queued)
    return None


def compare_retention(grants, successors, histories, stocks):
    @cache
    def boundaries(version, spent):
        retained = {0}
        for next_version in successors[version]:
            retained.update(boundaries(next_version, spent))
        role, amount = grants[version]
        if role not in spent:
            after = boundaries(version, spent | {role})
            retained.update(amount + point for point in after)
            retained.update(point for point in after if point < amount)
        return frozenset(retained)

    @cache
    def observations(version, spent, stock):
        later = tuple(
            observations(next_version, spent, stock) for next_version in successors[version]
        )
        role, amount = grants[version]
        withdrawal = None
        if role not in spent:
            accepted = stock >= amount
            remaining = stock - amount if accepted else stock
            withdrawal = accepted, observations(version, spent | {role}, remaining)
        return stock == 0, withdrawal, later

    comparisons = 0
    for version, spent in product(range(len(grants)), histories):
        retained = boundaries(version, spent)
        for first, second in combinations(stocks, 2):
            distinguished = any(first <= point <= second for point in retained)
            assert distinguished == (
                observations(version, spent, first) != observations(version, spent, second)
            )
            comparisons += 1
    return comparisons


def check_retention_across_revisions():
    versions = range(3)
    roles = range(2)
    stocks = range(10)
    histories = tuple(
        frozenset(spent)
        for count in range(len(roles) + 1)
        for spent in combinations(roles, count)
    )
    optional_edges = tuple(combinations(versions, 2))
    grant_cases = tuple(product(roles, (1, 2)))
    comparisons = 0
    edge_cases = product((False, True), repeat=len(optional_edges))
    for included, grants in product(edge_cases, product(grant_cases, repeat=len(versions))):
        successors = tuple(
            tuple(
                target for (source, target), kept in zip(optional_edges, included, strict=True)
                if source == version and kept
            )
            for version in versions
        )
        comparisons += compare_retention(grants, successors, histories, stocks)
    print(f"Compared retention with exact observations in {comparisons:,} pairs across revisions.")


def main():
    old = (("1", None), 1)
    new_untagged = (("1", None), 1000)
    new_tagged = (("1", "seconds"), 1000)
    assert derive_decoder([old]) == {old[0]: old[1]}
    assert derive_decoder([new_untagged]) == {new_untagged[0]: new_untagged[1]}
    assert derive_decoder([old, new_untagged]) is None

    bridge = derive_decoder([old, new_tagged])
    assert bridge == {old[0]: old[1], new_tagged[0]: new_tagged[1]}

    without_replay = DeliveryState(False, False, False)
    with_replay = DeliveryState(False, False, True)
    assert old_delivery_path(without_replay) is None
    assert old_delivery_path(with_replay) == (
        "replay old message",
        "deliver old message",
    )

    new_decoder = derive_decoder([new_tagged])
    old_delivery_states = 0
    for sender, queued, replay in product((False, True), repeat=3):
        has_old_delivery = old_delivery_path(DeliveryState(sender, queued, replay)) is not None
        assert has_old_delivery == (sender or queued or replay)

        required = [new_tagged, old] if has_old_delivery else [new_tagged]
        assert all(bridge.get(observation) == value for observation, value in required)
        accepts_every_delivery = all(
            new_decoder.get(observation) == value for observation, value in required
        )
        assert accepts_every_delivery == (not has_old_delivery)
        old_delivery_states += has_old_delivery

    print("Verified two decoder observations and all 8 delivery states.")
    print(f"Retiring the old decoder would break {old_delivery_states} states.")
    check_retention_across_revisions()


if __name__ == "__main__":
    main()
