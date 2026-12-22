"""Finite checks for exact sums observed through rounding and range errors."""

from fractions import Fraction
from itertools import accumulate, product


def round_half_even(ticks, ticks_per_unit):
    units, remainder = divmod(ticks, ticks_per_unit)
    twice_remainder = 2 * remainder
    if twice_remainder > ticks_per_unit:
        return units + 1
    if twice_remainder == ticks_per_unit and units % 2:
        return units + 1
    return units


def minimal_period(ticks_per_unit, value_count):
    # This upper bound shifts the rounded result by the even integer 2 * value_count.
    bound = 2 * ticks_per_unit * value_count
    observed = [
        round_half_even(ticks, ticks_per_unit) % value_count
        for ticks in range(-bound, bound)
    ]
    window = observed[:bound]
    return next(
        shift for shift in range(1, bound + 1)
        if observed[shift:shift + bound] == window
    )


def separates_observations(ticks, ticks_per_unit, modulus):
    value_for_residue = {}
    for tick in ticks:
        residue = tick % modulus
        value = round_half_even(tick, ticks_per_unit)
        if residue in value_for_residue and value_for_residue[residue] != value:
            return False
        value_for_residue[residue] = value
    return True


def checked_value(ticks, ticks_per_unit, first, last):
    value = round_half_even(ticks, ticks_per_unit)
    return value if first <= value <= last else None


def recover_value(ticks, ticks_per_unit, first, value_count, modulus):
    residue_value = round_half_even(ticks % modulus, ticks_per_unit)
    return first + (residue_value - first) % value_count


def main():
    for ticks_per_unit, value_count in product(range(1, 13), range(2, 12)):
        period = ticks_per_unit * value_count
        if ticks_per_unit % 2 == 0 and value_count % 2:
            period *= 2
        assert minimal_period(ticks_per_unit, value_count) == period
        for ticks in range(-2 * period, 2 * period):
            value = round_half_even(ticks, ticks_per_unit)
            assert value == round(Fraction(ticks, ticks_per_unit))
            for first in (-value_count, 0, 1):
                if first <= value < first + value_count:
                    assert recover_value(
                        ticks, ticks_per_unit, first, value_count, period
                    ) == value

        for first in (-value_count, 0, 1):
            lower = (first - 1) * ticks_per_unit
            upper = (first + value_count) * ticks_per_unit
            allowed = [
                tick for tick in range(lower, upper + 1)
                if first <= round_half_even(tick, ticks_per_unit) < first + value_count
            ]
            expected = ticks_per_unit * value_count
            if ticks_per_unit % 2 == 0 and value_count % 2:
                expected += 1 if first % 2 == 0 else -1
            smallest = next(
                modulus for modulus in range(1, len(allowed) + 1)
                if separates_observations(allowed, ticks_per_unit, modulus)
            )
            assert smallest == expected == len(allowed)

    assert -5 % 70 == 65 % 70
    assert checked_value(-5, 10, 0, 6) == 0
    assert checked_value(65, 10, 0, 6) == 6
    assert 0 % 140 == 140 % 140
    assert checked_value(0, 10, 0, 6) == 0
    assert checked_value(140, 10, 0, 6) is None
    residue = 0
    for term in (1000, -1005):
        residue = (residue + term) % 71
    certified_total = -5 + (residue + 5) % 71
    assert certified_total == -5
    assert checked_value(certified_total, 10, 0, 6) == 0

    def checked_subtotals(postings):
        return [checked_value(total, 10, 0, 6) for total in accumulate(postings)]

    assert checked_subtotals((60, 60, -60)) == [6, None, 6]
    assert checked_subtotals((60, -60, 60)) == [6, 0, 6]
    assert sum((60, 60, -60)) == sum((60, -60, 60))

    print("Verified minimum periods and range-certified recovery in 120 configurations.")
    print("Verified midpoint, overflow, and subtotal counterexamples.")


if __name__ == "__main__":
    main()
