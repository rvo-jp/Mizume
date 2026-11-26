"""Calibrate two branches and both orders of revision-bound, verified edits."""
import argparse
import ctypes
import json
from pathlib import Path
import shutil
import tempfile

from benchmarks.migration.api_migration import GraphEdits, ROOT, submit
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.xxhash.xxhash_migration import sha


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
    return read_exports(library)


def read_exports(library):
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


def merge_branches(binary, base, joined, incoming, revision, requirement, case, intents, first, literals):
    before = joined.read_bytes()
    references = [sha(path) for path in (base, incoming)]
    result, reply = call(binary, joined, "apply", {
        "revision": revision + 1,
        "edits": [{"op": "merge_literals", "base": base.name, "incoming": incoming.name}],
    })
    if references != [sha(path) for path in (base, incoming)]:
        raise ValueError("merge changed a supplied snapshot")
    if case in ("same_location", "shared_contract"):
        if not result["isError"] or joined.read_bytes() != before:
            raise ValueError("a conflicting merge changed the committed project")
        diagnostic, = reply["diagnostics"]
        if case == "same_location":
            if (diagnostic["code"] != "literal_merge_conflict" or diagnostic["node"] != literals["x"]
                    or diagnostic["literal_conflict"] != {"base":0, "current":intents[first][1], "incoming":intents[1-first][1]}):
                raise ValueError("wrong conflict location or values")
        elif (diagnostic["code"] != "function_example_failed" or diagnostic["node"] != requirement
              or diagnostic["function_result"]["actual"] != 6 or diagnostic["function_result"]["expected"] != 0):
            raise ValueError("wrong cross-branch counterexample")
        return {"merge_diagnostic": diagnostic}, True
    if (result["isError"] or reply["verified_requirements"] != [requirement] or reply["revision"] != revision + 2
            or reply["merged_literals"] != {"base_revision":revision, "incoming_revision":revision+1,
                                            "applied":int(case=="independent"), "already_applied":int(case=="identical")}):
        raise ValueError("incorrect verified merge receipt")
    return {"merge_receipt": reply}, False


def run(binary, root, merge):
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
            if merge:
                evidence, refused = merge_branches(binary, base, joined, branches[second][0], revision,
                                                  requirement, case, intents, first, literals)
            else:
                stale = apply(binary, joined, revision, literals[name], value, requirement, "stale_revision")
                expected = "function_example_failed" if case == "shared_contract" else None
                refusal = apply(binary, joined, revision + 1, literals[name], value, requirement, expected)
                evidence, refused = {"stale_diagnostic": stale, "retry_diagnostic": refusal}, bool(refusal)
            final = native_values(binary, joined, joined.stem)
            preserved = [final[k] == v for k, v in intents]
            if (final != (first_values if refused else {**first_values, name: value})
                    or all(preserved) != (case in ("independent", "identical"))):
                raise ValueError("native observations disagree with both registered intents")
            yield {"case": case, "first_branch": first, "intents": intents, "branches": [v for _, v in branches],
                   **evidence, "final": final,
                   "retained_intents": preserved, "result_sha256": sha(joined)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--merge", action="store_true", help="use one verified three-way merge per pair")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        for record in run(args.binary.resolve(), Path(tmp).resolve(), args.merge):
            print(json.dumps(record), flush=True)
