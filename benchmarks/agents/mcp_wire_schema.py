"""Check published Mizume input schemas with an independent Draft 2020-12 validator."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from jsonschema import Draft202012Validator

from benchmarks.native.native_format import library_name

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
    release_request = dict(revision=0, edits=[], output="published")
    candidates = [dict(name=name, edits=[]) for name in ("a", "b")]
    schema_cases = {
        "apply": [
            (True, batch({"op": "set_entry", "entry": None})),
            (True, dict(revision=0, draft="discard", edits=[])),
            (False, dict(revision=0, edits=[])),
            (False, {**batch({"op": "set_entry", "entry": None}), "draft": "atomic"}),
            (False, dict(revision=0, draft="discard", edits=[], retargeted={})),
        ],
        "deliver": [
            (True, release_request),
            (False, dict(release_request, export_library_evidence=True)),
            (False, dict(release_request, artifact="executable", export_library_evidence=True)),
            (True, dict(release_request, output=library_name("published"),
                        artifact="dylib", export_library_evidence=True)),
            (True, dict(release_request, output="published.a", artifact="static_archive",
                        export_library_evidence=True)),
            (True, dict(release_request, selection=dict(candidates=candidates))),
            (True, dict(release_request, selection=dict(candidates=candidates, metric="cost", direction="min"))),
            (False, dict(release_request, selection=dict(candidates=candidates, direction="min"))),
            (False, dict(release_request, selection=dict(candidates=candidates, metric=None, direction="min"))),
            (False, dict(release_request, selection=dict(candidates=candidates, metric="cost\n"))),
            (True, dict(publish_preflight_sha256="0" * 64)),
            (False, dict(publish_preflight_sha256="0" * 64, output="published")),
            (False, dict(revision=0, edits=[])),
        ],
    }
    for profile in ((), ("--full",), ("--compact",)):
        for tool in catalog(binary, *profile):
            schema = tool["inputSchema"]
            Draft202012Validator.check_schema(schema)
            validator = Draft202012Validator(schema)
            for expected, instance in schema_cases.get(tool["name"], ()):
                if validator.is_valid(instance) != expected:
                    raise ValueError(f"{profile} {tool['name']}: expected validity {expected}: {instance}")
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
    max_read = 2**32 - 1

    cases = {
        "bool": (True, insert("bool", value=True)),
        "bool_with_integer": (False, insert("bool", value=1)),
        "i32_boundary": (True, insert("i32", value=2**31 - 1)),
        "i32_overflow": (False, insert("i32", value=2**31)),
        "size_full_unsigned": (True, insert("size", value=str(2**64 - 1))),
        "size_max_exact_json_integer": (True, insert("size", value=2**53 - 1)),
        "size_unsafe_json_integer": (False, insert("size", value=2**53)),
        "size_full_unsigned_as_number": (False, insert("size", value=2**64 - 1)),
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
        "archive_resource_effect_confirmation": (True, {
            "op": "update_native_archive", "id": 1, "header": "provider.h", "sha256": digest,
            "import_invalidations": [{"import": 2, "invalidates": [3]}],
        }),
        "archive_duplicate_resources": (False, {
            "op": "update_native_archive", "id": 1, "header": "provider.h", "sha256": digest,
            "import_invalidations": [{"import": 2, "invalidates": [3, 3]}],
        }),
        "archive_digest_with_newline": (False, insert("native_archive", name="fixture", sha256=digest + "\n")),
        "archive_target_digest_with_newline": (False, insert(
            "native_archive", name="fixture", targets={arch: digest + "\n"}
        )),
        "archive_reference": (True, insert(
            "c_import", symbol="entry", signature={"params": [], "returns": "i32"}, archive=digest
        )),
        "archive_reference_with_newline": (False, insert(
            "c_import", symbol="entry", signature={"params": [], "returns": "i32"}, archive=digest + "\n"
        )),
        "eight_mib_read_limit": (True, read_limit(max_bytes=8 * 1024 * 1024)),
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
    release = Draft202012Validator(after["deliver"])
    for value, valid in ((digest, True), (digest + "\n", False), ("A" * 64, False),
                         ("a" * 63, False), ("a" * 65, False)):
        submitted = {
            "apply_base": (new, {**batch({"op": "set_entry", "entry": None}),
                                 "snapshot_sha256": value}),
            "deliver_approval": (release, dict(publish_preflight_sha256=value)),
            "deliver_replay": (release, dict(revision=0, edits=[], output="published",
                                             expected_preflight_sha256=value)),
        }
        for name, (validator, instance) in submitted.items():
            if validator.is_valid(instance) != valid:
                raise ValueError(f"{name}: unexpected SHA-256 validity {value!r}")
    return {
        "validator": f"jsonschema {version('jsonschema')} (Draft 2020-12)",
        "tools_per_profile": len(after),
        "profiles_checked": 3,
        "request_envelope_cases": sum(map(len, schema_cases.values())) * 3,
        "accepted_existing_example_edits": dict(examples),
        "accepted_existing_example_edits_total": sum(examples.values()),
        "boundary_cases": record,
        "fingerprint_cases": 5 * 3,
    }


def seed_flag(binary, project):
    from benchmarks.support import GraphEdits

    edit = GraphEdits()
    zero = edit.integer(0)
    flag = edit.node("bool", value=False)
    binding = edit.node("let", name="exit_code", ty="i32", value=zero)
    assign = edit.node("set", binding=binding, value=edit.integer(1))
    passed = edit.node("block", statements=[assign])
    skipped = edit.node("block", statements=[])
    branch = edit.node("if", condition=flag, then_block=passed, else_block=skipped)
    block = edit.node("block", statements=[binding, branch])
    entry = edit.node("function", name="report", params=[], body=block, returns="i32",
                      result=edit.read(binding))
    edit.requests.append(dict(op="set_entry", entry=entry))
    edit.commit(binary, project)
    return flag


def agent_smoke(args):
    from benchmarks.agents.compare import agent_run, codex_metrics
    from benchmarks.migration.api_migration import COMPARISON_MODEL
    from benchmarks.support import call

    args.model = COMPARISON_MODEL
    args.seconds, args.token_budget = 75, 100_000
    binaries = [args.baseline, args.binary]
    conditions = []
    with TemporaryDirectory() as temporary:
        for profile, binary in zip(("before", "after"), binaries, strict=True):
            args.binary = binary
            folder = Path(temporary) / profile
            folder.mkdir()
            project = folder / "solution.spg.json"
            flag = seed_flag(binary, project)
            expected = json.loads(project.read_bytes())
            expected["revision"] = 2
            expected["nodes"][str(flag)] = {"kind": "bool", "value": True}
            prompt = f"""Use only the connected Mizume apply tool. In a single batch at revision 1,
replace Boolean node {flag} with the Boolean value true. Send no other edits.
After success, reply with exactly REVISION=2."""
            trial = agent_run(args, "mizume", folder, prompt)
            metrics = codex_metrics(trial, args.token_budget)
            changed = json.loads(project.read_bytes()) == expected
            native_match = False
            if changed:
                response, _ = call(binary, project, "build", {"output": "published"})
                if not response["isError"]:
                    program = subprocess.run([folder / "published"], capture_output=True, timeout=5)
                    native_match = program.returncode == 1
            keys = ("failure", "tool_calls", "mizume_calls", "input_tokens", "cached_input_tokens",
                    "output_tokens", "mizume_trace")
            conditions.append(dict(profile=profile, exit_status=trial[0], changed=changed,
                                   native_match=native_match, seconds=trial[3],
                                   **{key: metrics[key] for key in keys}))
    return dict(codex=subprocess.check_output([args.codex, "--version"], text=True).strip(),
                model=args.model, binaries_sha256=[sha256(binary.read_bytes()).hexdigest() for binary in binaries],
                conditions=conditions)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--codex", help="Also replay a one-edit smoke test through this Codex CLI executable.")
    args = parser.parse_args()
    args.baseline, args.binary = args.baseline.resolve(), args.binary.resolve()
    result = measure(args.baseline, args.binary)
    if args.codex:
        result["agent_smoke"] = agent_smoke(args)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
