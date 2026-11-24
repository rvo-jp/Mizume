"""Read archived UAX #29 rules and UCD properties; evaluate interior extended grapheme boundaries."""
import argparse
import hashlib
import html
import json
from pathlib import Path
import re

from releases import RELEASES, corpus


VERSIONS = {"14.0.0": 39, "15.0.0": 41, "15.1.0": 43, "16.0.0": 45}
HASHES = json.loads(Path(__file__).with_name("spec_inputs.json").read_text())


def source(root, name):
    data = (root / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != HASHES[name]:
        raise ValueError(f"unexpected specification asset: {name}")
    return data.decode("utf-8")


def rule_rows(document):
    rows = []
    for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", document, re.I | re.S):
        cells = [" ".join(html.unescape(re.sub("<[^>]+>", " ", c)).split())
                 for c in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.I | re.S)]
        if len(cells) == 4 and re.fullmatch(r"GB\d+[a-z]?", cells[0]):
            if cells[2] not in ("÷", "×"):
                raise ValueError(f"unknown rule action {cells}")
            rows.append(cells)
    if not rows or rows[0][0] != "GB1" or rows[-1][0] != "GB999":
        raise ValueError("incomplete boundary rule table")
    return rows


def property_ranges(data):
    for line in data.splitlines():
        line = line.partition("#")[0].strip()
        if line:
            interval, *keys = map(str.strip, line.split(";"))
            bounds = [int(x, 16) for x in interval.split("..")]
            yield bounds[0], bounds[-1], keys


def assignment_mask(assets, version):
    assigned = bytearray([1]) * 0x110000
    for lo, hi, keys in property_ranges(source(assets, f"DerivedGeneralCategory-{version}.txt")):
        if keys == ["Cn"]:
            assigned[lo:hi+1] = bytes(hi-lo+1)
    return assigned


class Specification:
    def __init__(self, assets, version, *, unassigned_other=False):
        self.version = version
        self.property_bits = {}
        masks = [0] * 0x110000

        def record(lo, hi, name):
            bit = self.property_bits.setdefault(name, 1 << len(self.property_bits))
            for cp in range(lo, hi + 1):
                masks[cp] |= bit

        for lo, hi, (name,) in property_ranges(source(assets, f"GraphemeBreakProperty-{version}.txt")):
            record(lo, hi, "RI" if name == "Regional_Indicator" else name)
        for lo, hi, (name,) in property_ranges(source(assets, f"emoji-data-{version}.txt")):
            if name == "Extended_Pictographic":
                record(lo, hi, name)
        if VERSIONS[version] >= 43:
            for lo, hi, keys in property_ranges(source(assets, f"DerivedCoreProperties-{version}.txt")):
                if keys[0] == "InCB":
                    record(lo, hi, "=".join(keys))

        if unassigned_other:
            for cp, assigned in enumerate(assignment_mask(assets, version)):
                if not assigned:
                    masks[cp] = 0
        self.masks = sorted(set(masks))
        self.alphabet = "".join(chr(ord("A") + i) for i in range(len(self.masks)))
        if len(self.alphabet) > 26:
            raise ValueError("extend the internal alphabet encoding")
        index = {m: i for i, m in enumerate(self.masks)}
        self.classes = bytes(index[m] for m in masks)
        rows = rule_rows(source(assets, f"tr29-{VERSIONS[version]}.html"))
        self.rules = [(name, self.translate(left), action == "÷", self.translate(right))
                      for name, left, action, right in rows]
        self.matchers = [(name, re.compile(f"(?:{left})\\Z"), boundary, re.compile(right))
                         for name, left, boundary, right in self.rules]

    def symbols(self, name):
        if name == "Any":
            return self.alphabet
        if name == "sot":
            return "!"
        if name == "eot":
            return "#"
        bit = self.property_bits[name]
        return "".join(s for s, m in zip(self.alphabet, self.masks) if m & bit)

    def translate(self, expr):
        expr = re.sub(r"\\p\{([\w=]+)\}", r"\1", expr)
        tokens = re.findall(r"[\w=]+|[^\s]", expr)
        out = []
        pos = 0
        while pos < len(tokens):
            token = tokens[pos]
            pos += 1
            if token == "[":
                negate = tokens[pos] == "^"
                pos += int(negate)
                options = set()
                while tokens[pos] != "]":
                    options.update(self.symbols(tokens[pos]))
                    pos += 1
                pos += 1
                selected = set(self.alphabet) - options if negate else options
                out.append("[" + "".join(sorted(selected)) + "]")
            elif token in ("(", ")", "|", "*"):
                out.append(token)
            else:
                out.append("[" + self.symbols(token) + "]")
        return "".join(out)

    def explain(self, sequence):
        prefix = "!"
        decisions = []
        for i, cp in enumerate(sequence):
            symbol = self.alphabet[self.classes[cp]]
            if i:
                for name, left, boundary, right in self.matchers:
                    if right.match(symbol) and left.search(prefix):
                        decisions.append((name, int(boundary)))
                        break
                else:
                    raise ValueError("no matching rule")
            prefix += symbol
        return decisions


def grade(assets):
    witnesses = json.loads((Path(__file__).resolve().parents[2] /
                            "docs/measurements/utf8proc-grapheme-states.json").read_text())
    probes = sorted({tuple(w["codepoints"]) for v in witnesses.values()
                     for w in v["shortest_witnesses"].values()})
    report = {}
    for _, version, _, digest in RELEASES:
        spec = Specification(assets, version)
        tests, freq = corpus(assets / f"GraphemeBreakTest-{version}.txt", digest)
        failures = []
        for sequence, expected in tests.items():
            actual = "".join(str(value) for _, value in spec.explain(sequence))
            if actual != expected:
                failures.append(dict(codepoints=sequence, expected=expected, actual=actual))
        report[version] = dict(rules=len(spec.rules), classes=len(spec.masks), lines=sum(freq.values()),
                               failures=failures, witnesses=[dict(codepoints=s, rules=spec.explain(s))
                                                            for s in probes])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    args = parser.parse_args()
    print(json.dumps(grade(args.assets), indent=2))
