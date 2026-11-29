"""Compare byte-exact projections with an independent JSON decoder."""
import json
from pathlib import Path
from random import Random
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory
import unittest

from benchmarks.support import ROOT, call, regression_binary

COMPONENT = ROOT / "apps/jsonl-get/get.component.json"
LIBRARIES = (ROOT / "stdlib/text.spg.json", ROOT / "stdlib/io.spg.json")


def reject_constant(value):
    raise ValueError(value)


DECODER = json.JSONDecoder(parse_constant=reject_constant)


def whitespace(text, offset):
    while offset < len(text) and text[offset] in " \t\r\n":
        offset += 1
    return offset


def selected_value(record, key):
    try:
        text = record.decode()
        value = DECODER.decode(text)
    except ValueError:
        return None
    if not isinstance(value, dict):
        return None
    index = whitespace(text, whitespace(text, 0) + 1)
    selected = None
    while text[index] != "}":
        name, end = DECODER.raw_decode(text, index)
        start = whitespace(text, whitespace(text, end) + 1)
        _, end = DECODER.raw_decode(text, start)
        if name == key:
            if selected is not None:
                return None
            selected = text[start:end].encode()
        index = whitespace(text, end)
        if text[index] == ",":
            index = whitespace(text, index + 1)
    return selected


def reference(data, key):
    rows = data.split(b"\n")
    parts = []
    matched = 0
    total = len(rows) - (rows[-1] == b"")
    for index, row in enumerate(rows[:total]):
        value = selected_value(row, key)
        if value is not None:
            parts.extend((value, b"\n" if index + 1 < len(rows) else b""))
            matched += 1
    return b"".join(parts), dict(extracted=matched, skipped=total-matched, error=None)


class JsonlGetTests(unittest.TestCase):
    def test_extracts_raw_values_for_decoded_keys_and_preserves_the_source(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            for path in [COMPONENT, *LIBRARIES]:
                copyfile(path, root / path.name)
            request = dict(revision=0, output="jsonl-get",
                           edits=[dict(op="assemble_component", component=COMPONENT.name)])
            response, checked = call(regression_binary(), root / "get.spg.json", "deliver", request)
            self.assertFalse(response["isError"], checked)
            self.assertEqual(len(checked["verified_requirements"]), 15)

            random = Random(614)
            mixed = ["a", "東京", "🌍", 'x"y', "\\", "/", "\n", "", "é", "e\u0301", "🚀/α"]
            samples = [b"\xff", b" ", b'{"a":1,"\\u0061":2}', b"[1,2]", b"1e390",
                       b'{"\\ud800":7}', b'{"\\udc00":8}', b'{"\\ud800\\u0020":9}',
                       b'{"a":true \t , "ignored":1}',
                       b'{"a":9.120E-2\r\t}',
                       b'{"a":[ {"other":"parens ]} ,"}, 0 ]\t}',
                       b'{"a":"comma, quote \\" and space "  }',
                       b'{"ignored":[{"a":1}],"other":{"a":2}}',
                       b'{"a":1,"would_be_invalid":[0,]}',
                       b'{"a":9} trailing',
                       b'{"a":null' + b' ' * 132_000 + b'}']
            representation = lambda text: json.dumps(text, ensure_ascii=random.choice((True, False))).encode()
            for _ in range(150):
                fragments = []
                for _ in range(random.randint(1, 7)):
                    name = representation(random.choice(mixed))
                    val = representation(["brace }", -0.25e20, {random.choice(mixed): None}, "🗻"])
                    fragments.append(name + b" : " + val)
                samples.append(b" { " + b" , ".join(fragments) + b" } ")
            payload = json.dumps("r" * 160_000 + '{}"\\', ensure_ascii=False).encode()
            samples.append(b'{"unknown":["closing brackets ]}", {"inside":9}], "a":' + payload + b"}")
            samples.append(b'{"a":[null, {"x": "nested"}], "other":"short"}')
            data = b"\r\n".join(samples)
            source, destination = root / "input", root / "output"
            source.write_bytes(data)
            for key in mixed:
                expected, report = reference(data, key)
                result = run([root / "jsonl-get", source, destination, key], capture_output=True, timeout=10)
                self.assertEqual((result.returncode, result.stderr), (0, b""))
                self.assertEqual(json.loads(result.stdout), report, key)
                self.assertEqual(destination.read_bytes(), expected, key)
                self.assertEqual(source.read_bytes(), data)
