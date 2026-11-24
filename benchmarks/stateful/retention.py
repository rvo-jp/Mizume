"""Can retained additive counters determine one requested counter exactly?"""
from fractions import Fraction
from itertools import product
import json
from math import lcm
import sys

from sympy import Matrix, zeros


def dot(row, counts):
    return sum(a * b for a, b in zip(row, counts))


def decide(saved, requested):
    """Columns represent mutually exclusive event kinds of unrestricted multiplicity."""
    width = len(requested)
    if not width or any(len(row) != width for row in saved):
        raise ValueError("the event alphabet must be nonempty and common to every counter")
    if any(type(x) is not int for row in [*saved, requested] for x in row):
        raise ValueError("expected integer contributions")
    a = Matrix(saved) if saved else zeros(0, width)
    b = Matrix(requested)
    for vector in a.nullspace():
        if b.dot(vector):
            multiple = lcm(*(int(x.q) for x in vector))
            diff = [int(multiple * x) for x in vector]
            return {"left": [max(x, 0) for x in diff],
                    "right": [max(-x, 0) for x in diff]}
    coeffs, params = a.T.gauss_jordan_solve(b)
    coeffs = coeffs.subs(dict.fromkeys(params, 0))
    return {"coefficients": [str(x) for x in coeffs]}


def valid(saved, requested, cert):
    """Independent checker using Python integer and rational arithmetic."""
    if "coefficients" in cert:
        coeffs = [Fraction(x) for x in cert["coefficients"]]
        return (len(coeffs) == len(saved)
                and all(sum(c * row[j] for c, row in zip(coeffs, saved)) == value
                        for j, value in enumerate(requested)))
    left, right = cert["left"], cert["right"]
    return (len(left) == len(right) == len(requested)
            and all(type(x) is int and x >= 0 for x in left + right)
            and all(dot(row, left) == dot(row, right) for row in saved)
            and dot(requested, left) != dot(requested, right))


def check():
    scenarios = {
        "regional_total": ([[1, 1, 0, 0], [0, 0, 1, 1]], [1, 1, 1, 1], True),
        "region_and_channel_margins": (
            [[1, 1, 0, 0], [0, 0, 1, 1], [1, 0, 1, 0], [0, 1, 0, 1]],
            [1, 0, 0, 0], False),
        "redundant_and_scaled": ([[2, 0], [4, 0], [0, 3]], [1, -1], True),
        "different_event_multiplicities": ([[2, 3]], [1, 0], False),
        "empty_retention_zero": ([], [0, 0], True),
        "empty_retention_nonzero": ([], [0, 1], False),
    }
    examples = {}
    for name, (a, b, possible) in scenarios.items():
        cert = decide(a, b)
        if ("coefficients" in cert) != possible or not valid(a, b, cert):
            raise AssertionError((name, cert))
        examples[name] = cert

    # A second oracle enumerates source histories, without invoking the solver.
    rows = list(product(range(2), repeat=3))
    histories = list(product(range(3), repeat=3))
    counts = {"derivable": 0, "ambiguous": 0}
    for first, second in product(rows, repeat=2):
        a = [first, second]
        projections = [(dot(first, h), dot(second, h)) for h in histories]
        for b in rows:
            images = set(zip(projections, (dot(b, h) for h in histories)))
            ambiguous = len(images) > len(set(projections))
            cert = decide(a, b)
            if not valid(a, b, cert) or ambiguous != ("left" in cert):
                raise AssertionError((a, b, cert))
            counts["ambiguous" if ambiguous else "derivable"] += 1
    if valid([[1, 1]], [1, 0], {"coefficients": ["1"]}):
        raise AssertionError("invalid migration accepted")
    if valid([[2, 3]], [1, 0], {"left": [1, 0], "right": [0, 1]}):
        raise AssertionError("invalid witness accepted")
    return {"examples": examples, "enumeration": counts}


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        answer = check()
    elif not sys.argv[1:]:
        request = json.load(sys.stdin)
        a, b = request["saved"], request["requested"]
        answer = decide(a, b)
        if not valid(a, b, answer):
            raise RuntimeError("certificate failed independent check")
    else:
        sys.exit("use --check or pass a JSON request on stdin")
    print(json.dumps(answer, sort_keys=True))
