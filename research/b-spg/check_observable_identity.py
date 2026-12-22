"""Finite projection checks for equality and inequality of names."""

from itertools import combinations, product


def project(handle_count, visible, conditions):
    """Project a conjunction of equalities and inequalities."""
    classes = list(range(handle_count))
    for left, right, same in conditions:
        if same:
            retained, joined = classes[left], classes[right]
            classes = [retained if related == joined else related for related in classes]

    different = {
        frozenset((classes[left], classes[right]))
        for left, right, same in conditions if not same
    }
    if any(len(pair) == 1 for pair in different):
        return None

    projected = []
    for i, j in combinations(range(len(visible)), 2):
        left, right = classes[visible[i]], classes[visible[j]]
        if left == right:
            projected.append((i, j, True))
        elif frozenset((left, right)) in different:
            projected.append((i, j, False))
    return projected


def satisfies(assignment, conditions):
    return all(
        (assignment[left] == assignment[right]) == same
        for left, right, same in conditions
    )


def projected_assignments(assignments, visible, conditions):
    return {
        tuple(assignment[index] for index in visible)
        for assignment in assignments
        if satisfies(assignment, conditions)
    }


def main():
    visible = (0, 1, 2)
    pairs = tuple(combinations(range(4), 2))
    assignments = tuple(product(range(4), repeat=4))
    visible_assignments = tuple(product(range(4), repeat=3))
    checked = 0
    for modes in product((None, True, False), repeat=len(pairs)):
        conditions = [
            (left, right, same)
            for (left, right), same in zip(pairs, modes) if same is not None
        ]
        summary = project(4, visible, conditions)
        actual = projected_assignments(assignments, visible, conditions)
        predicted = set() if summary is None else {
            assignment for assignment in visible_assignments if satisfies(assignment, summary)
        }
        assert actual == predicted
        checked += 1

    assert project(3, (0, 2), [(0, 1, True), (1, 2, False)]) == [(0, 1, False)]
    assert project(3, (0, 2), [(0, 1, True), (1, 2, False), (0, 2, True)]) is None

    needs_distinct_hidden = [(index, 3, False) for index in visible]
    actual = projected_assignments(product(range(3), repeat=4), visible, needs_distinct_hidden)
    assert actual == {values for values in product(range(3), repeat=3) if len(set(values)) <= 2}
    assert project(4, visible, needs_distinct_hidden) == []
    for left, right in combinations(visible, 2):
        assert {values[left] == values[right] for values in actual} == {False, True}

    print(f"Closed projection and assignment enumeration agree in {checked} cases.")
    print("With only three names, projection requires more than pairwise conditions.")


if __name__ == "__main__":
    main()
