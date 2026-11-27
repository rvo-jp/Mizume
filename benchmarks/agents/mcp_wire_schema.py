"""Check published Mizume input schemas with an independent Draft 2020-12 validator."""
from argparse import ArgumentParser
from collections import Counter
from importlib.metadata import version
import json
from pathlib import Path
import subprocess

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]


def catalog(path, *args):
    return json.loads(subprocess.check_output([path, "tools", *args]))


def batch(edit):
    return {"revision": 0, "edits": [edit]}


def insert(kind, **node):
    return {"op": "insert", "node": {"kind": kind, **node}}


def read_limit(**limit):
    return insert("requirement", statement="Read cap", targets=[1], file_read_limits=[limit])


def native_export(symbol):
    return insert("c_export", symbol=symbol, function=1)


def measure(baseline, binary):
    before = {item["name"]: item["inputSchema"] for item in catalog(baseline, "--full")}
    after = {item["name"]: item["inputSchema"] for item in catalog(binary, "--full")}
    assert set(before) == set(after)
    for profile in ((), ("--full",), ("--compact",)):
        for tool in catalog(binary, *profile):
            Draft202012Validator.check_schema(tool["inputSchema"])
    old = Draft202012Validator(before["apply"])
    new = Draft202012Validator(after["apply"])

    edits = after["apply"]["properties"]["edits"]["items"]["oneOf"]
    operations = {entry["properties"]["op"]["const"] for entry in edits}
    examples = Counter()
    for path in sorted((ROOT / "examples").glob("*.jsonl")):
        for line in path.read_text().splitlines():
            edit = json.loads(line)
            if edit["op"] in operations:
                new.validate(batch(edit))
                examples[path.name] += 1

    digest = "0" * 64
    arch = "aarch64-apple-darwin"
    max_read = 8 * 1024 * 1024

    cases = {
        "bool": (True, insert("bool", value=True)),
        "bool_with_integer": (False, insert("bool", value=1)),
        "i32_boundary": (True, insert("i32", value=2**31 - 1)),
        "i32_overflow": (False, insert("i32", value=2**31)),
        "size_full_unsigned": (True, insert("size", value=str(2**64 - 1))),
        "size_max_numeric": (True, insert("size", value=2**64 - 1)),
        "size_overflow_numeric": (False, insert("size", value=2**64)),
        "size_bad_text": (False, insert("size", value="+15")),
        "size_leading_zero": (False, insert("size", value="015")),
        "zero_id": (False, {"op": "remove", "id": 0}),
        "valid_symbol": (True, native_export("_validSym1")),
        "invalid_symbol": (False, native_export("not-a-symbol")),
        "valid_typed_scalar_c_import": (True, insert(
            "c_import", symbol="valid", signature={"params": ["const_u8_bytes"], "returns": "i32"}
        )),
        "invalid_c_pointer_return": (False, insert(
            "c_import", symbol="valid", signature={"params": [], "returns": "const_u8_bytes"}
        )),
        "archive_digest": (True, insert("native_archive", name="fixture", sha256=digest)),
        "archive_target": (True, insert("native_archive", name="fixture", targets={arch: digest})),
        "archive_conflicting": (False, insert("native_archive", name="fixture", sha256=digest, targets={arch: digest})),
        "archive_null_targets": (False, insert("native_archive", name="fixture", sha256=digest, targets=None)),
        "archive_unknown_target": (False, insert("native_archive", name="fixture", targets={"unknown": digest})),
        "archive_empty_targets": (False, insert("native_archive", name="fixture", targets={})),
        "archive_bad_digest": (False, insert("native_archive", name="fixture", sha256="x" * 64)),
        "default_read_limit": (True, read_limit(max_bytes=max_read)),
        "default_read_limit_overflow": (False, read_limit(max_bytes=max_read + 1)),
        "explicit_read_limit_overflow": (False, read_limit(scope="per_read", max_bytes=max_read + 1)),
        "invocation_limit": (True, read_limit(scope="per_invocation", max_bytes=2**32 - 1)),
        "invocation_limit_overflow": (False, read_limit(scope="per_invocation", max_bytes=2**32)),
        "full_reference_commit": (True, {
            "op": "restore_result_fields", "requirement": 1, "reference_commit": "f" * 40,
        }),
        "abbreviated_reference_commit": (False, {
            "op": "restore_result_fields", "requirement": 1, "reference_commit": "f" * 8,
        }),
    }
    record = {}
    for name, (expected, edit) in cases.items():
        instance = batch(edit)
        actual = new.is_valid(instance)
        if actual != expected:
            raise ValueError(f"{name}: expected validity {expected}, got {actual}")
        record[name] = {"before_valid": old.is_valid(instance), "after_valid": actual}
    print(json.dumps({
        "validator": f"jsonschema {version('jsonschema')} (Draft 2020-12)",
        "tools_per_profile": len(after),
        "profiles_checked": 3,
        "accepted_existing_example_edits": dict(examples),
        "accepted_existing_example_edits_total": sum(examples.values()),
        "boundary_cases": record,
    }, indent=2))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    measure(args.baseline.resolve(), args.binary.resolve())


if __name__ == "__main__":
    main()
