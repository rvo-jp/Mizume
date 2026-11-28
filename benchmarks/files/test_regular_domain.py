from itertools import product
from random import Random
from unittest import TestCase

from benchmarks.files.regular_domain import Domain, equivalent_on
from benchmarks.files.stream_transducer import Transducer, Transition


class RegularDomainTests(TestCase):
    def test_matches_brute_force_shortest_witness_on_small_machines(self):
        random = Random(20261128)
        alphabet = (0, 1)
        words = [bytes(word) for length in range(9) for word in product(alphabet, repeat=length)]
        results = set()

        def scope():
            rows = tuple(tuple(random.randrange(-1, 3) for _ in alphabet) + (-1,) * 254
                         for _ in range(3))
            return Domain(rows, tuple(bool(random.randrange(2)) for _ in rows), alphabet)

        def machine():
            output = (b"", b"A", b"B")
            rows = tuple(tuple(Transition(random.randrange(3), random.choice(output)) for _ in alphabet)
                         + (Transition(0, b""),) * 254 for _ in range(3))
            return Transducer(rows, tuple(random.choice(output) for _ in rows))

        for index in range(512):
            domain = scope()
            before = machine()
            after = machine() if index % 5 else before
            proof = equivalent_on(before, after, domain)
            first = next((word for word in words if domain.accepts(word)
                          and before.observe(word) != after.observe(word)), None)
            if first is None:
                self.assertEqual(proof["status"], "equivalent")
            else:
                self.assertEqual(proof, {"status": "different", "input": list(first)})
            results.add(proof["status"])
        self.assertEqual(results, {"equivalent", "different"})
