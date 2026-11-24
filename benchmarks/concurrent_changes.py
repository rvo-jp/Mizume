"""Calibrate two branches and both orders of revision-bound, verified edits."""
import argparse
import ctypes
import json
from pathlib import Path
import shutil
import tempfile

from api_migration import GraphEdits, ROOT, submit
from literal_repair_replay import call
from xxhash_migration import sha


CASES = {
    "independent": (("x", 2), ("z", 3)),
    "identical": (("x", 2), ("x", 2)),
    "same_location": (("x", 2), ("x", 3)),
    "shared_contract": (("x", 2), ("y", 3)),
}


def seed(binary, source):
    edits = GraphEdits()
    literals, functions = {}, {}
    for name in ("x", "y", "z"):
        literals[name] = edits.integer(0)
        functions[name] = edits.function(name, [], literals[name])
    x, y = (edits.node("call", function=functions[k], args=[]) for k in ("x", "y"))
    functions["product"] = edits.function("product", [], edits.binary("multiply", x, y))
    exported = list(functions.values())
    edits.node("module", name="values", functions=exported, exports=exported)
    for name, func in functions.items():
        edits.node("c_export", function=func, symbol=name, arity=0)
    requirement = edits.node("requirement", statement="x times y must stay zero",
                             targets=[functions["product"]], inputs=[], expected_result=0)
    edits.commit(binary, source)
    return literals, requirement


def native_values(binary, source, label):
    # Each distinct path loads the output of exactly one committed revision.
    library = source.parent / (label + ".dylib")
    submit(binary, source, [{"op": "compile", "artifact": "dylib", "output": str(library)}])
    image = ctypes.CDLL(str(library))
    values = {}
    for name in ("x", "y", "z", "product"):
        function = getattr(image, name)
        function.argtypes = ()
        function.restype = ctypes.c_int32
        values[name] = function()
    return values


def apply(binary, source, revision, literal, value, requirement, expected_error=None):
    saved = source.read_bytes()
    result, reply = call(binary, source, "apply", {
        "revision": revision, "verify": True,
        "edits": [{"op": "replace", "id": literal, "node": {"kind": "i32", "value": value}}],
    })
    if expected_error:
        diagnostics = reply.get("diagnostics", [])
        if (not result["isError"] or [d["code"] for d in diagnostics] != [expected_error]
                or source.read_bytes() != saved):
            raise ValueError(f"expected atomic rejection: {reply}")
        diagnostic = diagnostics[0]
        if expected_error == "function_example_failed":
            evidence = diagnostic.get("function_result", {})
            if (diagnostic.get("node") != requirement or evidence.get("actual") != 6
                    or evidence.get("expected") != 0 or evidence.get("execution") != {"status":"exited","code":0}):
                raise ValueError("the rejected contract differs from the registered invariant")
        if expected_error == "stale_revision" and diagnostic.get("revision") != {"current":revision + 1,"requested":revision}:
            raise ValueError("revision mismatch lacks the original and current revisions")
        return diagnostics[0]
    if result["isError"] or reply.get("verified_requirements") != [requirement] or reply["revision"] != revision + 1:
        raise ValueError(f"incomplete verified edit: {reply}")


def run(binary, root):
    base = root / "base.spg.json"
    literals, requirement = seed(binary, base)
    original = native_values(binary, base, "base")
    if original != dict(x=0, y=0, z=0, product=0):
        raise ValueError("incorrect native base")
    revision = json.loads(base.read_bytes())["revision"]
    yield {"base_sha256": sha(base), "binary_sha256": sha(binary), "base": original,
           "literal_ids": literals, "requirement": requirement, "revision": revision}
    for case, intents in CASES.items():
        branches = []
        for side, (name, value) in enumerate(intents):
            branch = root / f"{case}-{side}.spg.json"
            shutil.copyfile(base, branch)
            apply(binary, branch, revision, literals[name], value, requirement)
            values = native_values(binary, branch, branch.stem)
            if values != {**original, name: value}:
                raise ValueError("an isolated branch changed another public value")
            branches.append((branch, values))
        for first, second in ((0, 1), (1, 0)):
            branch, first_values = branches[first]
            joined = root / f"{case}-retry-{first}.spg.json"
            shutil.copyfile(branch, joined)
            name, value = intents[second]
            stale = apply(binary, joined, revision, literals[name], value, requirement, "stale_revision")
            expected = "function_example_failed" if case == "shared_contract" else None
            refusal = apply(binary, joined, revision + 1, literals[name], value, requirement, expected)
            final = native_values(binary, joined, joined.stem)
            preserved = [final[k] == v for k, v in intents]
            if (final != (first_values if refusal else {**first_values, name: value})
                    or all(preserved) != (case in ("independent", "identical"))):
                raise ValueError("native observations disagree with both registered intents")
            yield {"case": case, "first_branch": first, "intents": intents, "branches": [v for _, v in branches],
                   "stale_diagnostic": stale, "retry_diagnostic": refusal, "final": final,
                   "retained_intents": preserved, "result_sha256": sha(joined)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/coctra")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for record in run(args.binary.resolve(), Path(tmp).resolve()):
            print(json.dumps(record), flush=True)
