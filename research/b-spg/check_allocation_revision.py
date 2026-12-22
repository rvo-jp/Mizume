"""Compare a reusable optimality certificate with exhaustive finite assignment."""

from itertools import combinations_with_replacement, permutations, product


def assignment_cost(costs, allocation):
    selected = tuple(row[slot] for row, slot in zip(costs, allocation))
    return None if None in selected else sum(selected)


def old_is_optimal(costs):
    slots = range(len(costs))
    old_cost = assignment_cost(costs, slots)
    assert old_cost is not None
    for allocation in permutations(slots):
        alternative = assignment_cost(costs, allocation)
        if alternative is not None and alternative < old_cost:
            return False
    return True


def common_potential(task_options):
    """Find prices for every combination of independently allowed task states."""
    if not task_options:
        return ()

    edges = []
    for task, options in enumerate(task_options):
        assert all(row[task] is not None for row in options)
        for slot in range(len(task_options)):
            differences = [
                row[slot] - row[task] for row in options if row[slot] is not None
            ]
            if differences:
                edges.append((task, slot, min(differences)))

    # All vertices are reachable at cost zero from the auxiliary source.
    potential = [0] * len(task_options)
    for _ in range(len(potential)):
        improved = False
        for task, slot, difference in edges:
            upper_bound = potential[task] + difference
            if potential[slot] > upper_bound:
                potential[slot] = upper_bound
                improved = True
        if not improved:
            return tuple(potential)
    return None


def verifies_local_states(task_options, potential):
    return all(
        potential[slot] - potential[task] <= cost - row[task]
        for task, options in enumerate(task_options)
        for row in options
        for slot, cost in enumerate(row)
        if cost is not None
    )


def check_regimes(regimes):
    for costs in regimes:
        assert old_is_optimal(costs)
        local_options = tuple((row,) for row in costs)
        certificate = common_potential(local_options)
        assert certificate is not None and verifies_local_states(local_options, certificate)

    projected = tuple(zip(*regimes))
    assert common_potential(projected) is None
    assert any(not old_is_optimal(costs) for costs in product(*projected))


def main():
    old = ((1, 6), (1, 3))
    first_edit = ((1, 4), old[1])
    second_edit = (old[0], (1, 5))
    merged = (first_edit[0], second_edit[1])
    assert all(old_is_optimal(costs) for costs in (old, first_edit, second_edit))
    assert assignment_cost(merged, (0, 1)) == 6
    assert assignment_cost(merged, (1, 0)) == 5
    assert not old_is_optimal(merged)

    low_demand = ((0, 2), (0, 1))
    high_demand = ((0, 4), (0, 3))
    check_regimes((low_demand, high_demand))
    assert old_is_optimal((high_demand[0], low_demand[1]))
    assert not old_is_optimal((low_demand[0], high_demand[1]))
    check_regimes((((1, 0), (None, 2)), ((1, None), (0, 2))))

    rows = ((0, 0, 0), (0, 1, 2), (2, 0, 1), (1, 2, 0))
    ranges = tuple(combinations_with_replacement(rows, 2))
    checked = 0
    for task_options in product(ranges, repeat=3):
        certificate = common_potential(task_options)
        assert (certificate is not None) == all(
            old_is_optimal(costs) for costs in product(*task_options)
        )
        if certificate is not None:
            assert verifies_local_states(task_options, certificate)
        checked += 1

    print("Verified independent-edit and correlated-revision counterexamples.")
    print(f"Exhaustive optimality and reusable certificates agree in {checked} cases.")


if __name__ == "__main__":
    main()
