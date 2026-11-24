"""Compare a saved parent-source prediction with a separately supplied upstream commit."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

from tree_sitter import Language, Parser
import tree_sitter_c

from scope import arguments, scan, source_paths, spelling


def parse_file(parser, source, path):
    functions, calls = {}, defaultdict(list)
    scan(parser.parse(source), path, functions, calls)
    return functions, calls


def indexed(path, functions, name):
    candidates = [k for k in functions if k[2] == name]
    local = [k for k in candidates if k[0] == path]
    key, = local or candidates
    return key


def explicit(fn):
    return {"min", "max"}.issubset(fn.parameters)


def delegation(key, functions, implementations):
    body = functions[key].body
    statements = [s for s in body.named_children if s.type != "comment"]
    if (len(statements) != 1 or statements[0].type != "return_statement"
            or statements[0].named_child_count != 1):
        return None
    result, = statements[0].named_children
    if result.type != "call_expression":
        return None
    target = spelling(result.child_by_field_name("function"))
    if target not in implementations:
        return None
    return target, arguments(result)


def grade(prediction, parent, corrected, commit):
    if (commit["sha"] != "b79028039f440e7d2c4df6ab243060c4e3803e84"
            or [p["sha"] for p in commit["parents"]] != ["3d59224947b024c9b2aa6e149a1537d449adb828"]):
        raise ValueError("unexpected revisions")
    files = {f["filename"]: f["sha"] for f in commit["files"]}
    parser = Parser(Language(tree_sitter_c.language()))
    old, before_calls, new, calls = {}, {}, {}, {}
    digest = hashlib.sha256()
    paths = source_paths(parent)
    missing = set(files) - {p.relative_to(parent).as_posix() for p in paths}
    if missing:
        raise ValueError(f"changed files outside the analyzed sources: {missing}")
    for file in paths:
        path = file.relative_to(parent).as_posix()
        parent_bytes = file.read_bytes()
        digest.update(path.encode() + b"\0" + hashlib.sha256(parent_bytes).digest())
        functions, sites = parse_file(parser, parent_bytes, path)
        old.update(functions)
        before_calls.update(sites)
        if path in files:
            after = (corrected / path).read_bytes()
            header = f"blob {len(after)}\0".encode()
            if hashlib.sha1(header + after).hexdigest() != files[path]:
                raise ValueError(f"upstream blob mismatch: {path}")
            functions, sites = parse_file(parser, after, path)
        new.update(functions)
        calls.update(sites)

    if digest.hexdigest() != "e737b39ab8b48eebedfd9b9c6c9b80ca86cffcdfcaabc99b12843679e990bd74":
        raise ValueError("parent source set differs from the pinned archive")
    old_names = {(k[0], k[2]) for k in old}
    already_explicit = {(k[0], k[2]) for k, f in old.items() if explicit(f)}
    implementations = {k[2] for k, f in new.items() if explicit(f) and (k[0], k[2]) not in already_explicit}
    preserved = {}
    actual_scope = set()
    for k in new:
        if (k[0], k[2]) not in old_names:
            continue
        if k[2] in implementations:
            actual_scope.add(k[2])
        wrapper = delegation(k, new, implementations) if k[0] in files else None
        if wrapper:
            actual_scope.add(k[2])
            preserved[k[2]] = wrapper
    represented = (actual_scope & implementations) | {v[0] for v in preserved.values()}
    if represented != implementations:
        raise ValueError(f"unmapped new implementations: {implementations - represented}")

    observed = Counter((k[0], k[2], line, name) for k, sites in before_calls.items() if k[2] not in actual_scope
                       for name, line, _ in sites if name in actual_scope)
    predicted = Counter((s["file"], s["caller"], s["line"], s["callee"]) for s in prediction["boundary"])
    if observed != predicted:
        raise ValueError(f"boundary disagreement: missing={observed - predicted}, extra={predicted - observed}")

    rows = []
    occurrences = Counter()
    for site in prediction["boundary"]:
        path, caller, callee = site["file"], site["caller"], site["callee"]
        key = indexed(path, new, caller)
        matches = [args for name, _, args in calls[key] if name == callee]
        position = occurrences[key, callee]
        occurrences[key, callee] += 1
        actuals = arguments(matches[position])
        lookup = indexed(path, new, callee)
        if callee in preserved:
            target, forwarded = preserved[callee]
            substitutions = dict(zip(new[lookup].parameters, actuals, strict=True))
            obj = new[lookup].parameters[0]
            actuals = [substitutions[obj] + a[len(obj):] if a.startswith(obj + "->")
                       else substitutions.get(a, a) for a in forwarded]
            lookup = indexed(path, new, target)
        bindings = dict(zip(new[lookup].parameters, actuals, strict=True))
        actual = [bindings["min"], bindings["max"]]
        rows.append(dict(caller=caller, line=site["line"], callee=callee, upstream=actual,
                         via_wrapper=callee in preserved, matches=site["bounds"] == actual))
    for (key, name), count in occurrences.items():
        if count != sum(callee == name for callee, _, _ in calls[key]):
            raise ValueError(f"boundary call count changed in {key}")
    return dict(missed=sorted(actual_scope - set(prediction["scope"])),
                extra=sorted(set(prediction["scope"]) - actual_scope), wrappers=sorted(preserved),
                comparisons=rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("prediction", "parent", "corrected", "commit"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    print(json.dumps(grade(json.loads(args.prediction.read_text()), args.parent, args.corrected,
                           json.loads(args.commit.read_text())), indent=2))
