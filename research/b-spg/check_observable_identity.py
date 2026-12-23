"""Finite checks for scope projection and branch-dependent address placement."""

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


def check_pinned_placement():
    pinned = (0, 1)
    need_two_addresses = [(0, 1, False)]
    need_new_storage = [(0, 2, False), (1, 2, False)]
    for slots in range(1, 5):
        installed = tuple(product(range(slots), repeat=len(pinned)))
        distinct = projected_assignments(installed, pinned, need_two_addresses)
        room_for_new = projected_assignments(
            product(range(slots), repeat=3), pinned, need_new_storage
        )
        assert room_for_new == {
            assignment for assignment in installed if len(set(assignment)) < slots
        }
        assert bool(distinct) == bool(room_for_new) == (slots >= 2)
        assert bool(distinct & room_for_new) == (slots >= 3)

    vertices = tuple(range(4))
    pairs = tuple(combinations(vertices, 2))
    checked = 0
    for selected in product((False, True), repeat=len(pairs)):
        possible_comparisons = [
            (left, right, False)
            for (left, right), observed in zip(pairs, selected)
            if observed
        ]
        for slots in range(1, len(vertices) + 1):
            installed = tuple(product(range(slots), repeat=len(vertices)))
            common = set(installed)
            for comparison in possible_comparisons:
                common.intersection_update(projected_assignments(installed, vertices, (comparison,)))
            assert common == {
                assignment for assignment in installed
                if all(assignment[left] != assignment[right] for left, right, _ in possible_comparisons)
            }
            if all(selected):
                assert bool(common) == (slots == len(vertices))
            checked += 1
    print(f"Common pinned placements agree with graph coloring in {checked} cases.")
    print("Two slots suffice in each branch separately, but no common pinned placement exists before the branch.")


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
    check_pinned_placement()


if __name__ == "__main__":
    main()
