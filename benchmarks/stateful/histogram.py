"""Compare retained-state certificates with a shipped native histogram backend."""
from fractions import Fraction
from itertools import combinations, product
import json

import boost_histogram as bh

from retention import decide, dot, valid


def histogram(edges, samples):
    h = bh.Histogram(bh.axis.Variable(edges), storage=bh.storage.Int64())
    h.fill(samples)
    return h


def counts(h):
    return list(map(int, h.values(flow=True)))


def contributions(edges, samples):
    # Rows are defined by public axis metadata, including both flow counters.
    boundaries = [float("-inf"), *edges, float("inf")]
    return [[int(lo <= x < hi) for x in samples]
            for lo, hi in zip(boundaries, boundaries[1:])]


def expand(samples, multiplicities):
    return [x for x, n in zip(samples, multiplicities) for _ in range(n)]


def audit(old, new):
    # One exactly representable point in every joint half-open interval.
    samples = [old[0] - 1, *sorted(set(old) | set(new))]
    a = contributions(old, samples)
    b = contributions(new, samples)
    certs = [decide(a, row) for row in b]
    for row, cert in zip(b, certs):
        if not valid(a, row, cert):
            raise AssertionError((old, new, row, cert))
    witness = next((c for c in certs if "left" in c), None)
    # The conventional exact-edges guard uses just the two public axes.
    exact_rebin = set(new).issubset(old)
    if exact_rebin != (witness is None):
        raise AssertionError("edge guard disagrees with migration certificate")

    if witness:
        left, right = (expand(samples, witness[k]) for k in ("left", "right"))
        if counts(histogram(old, left)) != counts(histogram(old, right)):
            raise AssertionError("witness differs before migration")
        if counts(histogram(new, left)) == counts(histogram(new, right)):
            raise AssertionError("witness indistinguishable after migration")

    histories = [[], samples * 2, *([x] for x in samples)]
    accuracy = set()
    for history in histories:
        retained = histogram(old, history)
        expected = counts(histogram(new, history))
        if exact_rebin:
            actual = [dot([Fraction(x) for x in c["coefficients"]], counts(retained))
                      for c in certs]
            if actual != expected:
                raise AssertionError("migration failed independent native refill")
        try:
            target = bh.axis.Variable(new)
            rebinned = retained[::bh.rebin(axis=target)]
        except ValueError:
            accuracy.add("rejected")
        else:
            ok = list(rebinned.axes[0].edges) == new and counts(rebinned) == expected
            accuracy.add("matched" if ok else "different")
    return exact_rebin, sorted(accuracy)


def main():
    axes = [[0, *cuts, 4] for n in range(4) for cuts in combinations([1, 2, 3], n)]
    totals = {"derived": 0, "witnessed": 0}
    for old, new in product(axes, repeat=2):
        possible, observed = audit(old, new)
        if observed != (["matched"] if possible else ["rejected"]):
            raise AssertionError((old, new, observed))
        totals["derived" if possible else "witnessed"] += 1
    # Probe exact business boundaries close enough for approximate matching.
    close = audit([0, 100000, 200000], [0, 100000.5, 200000])
    if close != (False, ["different", "matched"]):
        raise AssertionError(close)
    print(json.dumps(dict(version=bh.__version__, axes=totals,
                          nearby_boundary=dict(possible=close[0], native=close[1])),
                     sort_keys=True))


if __name__ == "__main__":
    main()
