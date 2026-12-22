"""Show the effect of missing links between outcomes on the same instance."""

from collections import Counter, defaultdict
from itertools import product


OUTCOME_PAIRS = tuple(product((0, 1), repeat=2))


def observe(policy, states, opposed):
    """Policy indexes successive choices by earlier observed replies."""
    branch = 0
    transcript = []
    for state in states:
        route = policy[branch]
        reply = 1 - state if route == 1 and opposed else state
        transcript.append((route, reply))
        branch = branch * 2 + 1 + reply
    return tuple(transcript)


def check_policy_observations():
    cases = tuple(product((0, 1), repeat=3))
    for policy in product((0, 1), repeat=7):
        matching = Counter(observe(policy, states, False) for states in cases)
        opposed = Counter(observe(policy, states, True) for states in cases)
        assert matching == opposed

    # Compare both routes on the same instance with state 1.
    assert observe((0,), (1,), False) == observe((0,), (1,), True) == ((0, 1),)
    assert observe((1,), (1,), False) == ((1, 1),)
    assert observe((1,), (1,), True) == ((1, 0),)


def check_joint_bounds():
    checked = 0
    for size in range(1, 6):
        by_marginals = defaultdict(set)
        for population in product(OUTCOME_PAIRS, repeat=size):
            a_count = sum(result[0] for result in population)
            b_count = sum(result[1] for result in population)
            both_count = population.count((1, 1))
            by_marginals[a_count, b_count].add(both_count)

        for a_count, b_count in product(range(size + 1), repeat=2):
            lower = max(0, a_count + b_count - size)
            upper = min(a_count, b_count)
            assert by_marginals[a_count, b_count] == set(range(lower, upper + 1))
            checked += 1
    return checked


def main():
    check_policy_observations()
    checked_bounds = check_joint_bounds()
    print("The same log frequencies and different same-instance outcomes verified for 128 policies.")
    print(f"Exact joint outcome bounds verified for {checked_bounds} finite marginals.")


if __name__ == "__main__":
    main()
