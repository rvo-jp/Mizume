"""Compare retained states with exact observations across revisions."""

from functools import cache
from itertools import combinations, product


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


if __name__ == "__main__":
    check_retention_across_revisions()
