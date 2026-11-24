"""Find numeric observers, a repair site and alternative actions from two actual bat releases."""
import argparse
from itertools import combinations
import json
from pathlib import Path
import tempfile

from bat_observer_search import grade, search, witnesses
from bat_observer_source import argument_ids, locate, methods, numeric_fields, relations
from bat_paging import KEYS, build, observe, official_tests, probe_environment, scenarios
from bat_paging_history import GOOD, additional_cases, historical_tests, output_record
from maintenance_ci import MEASUREMENTS
from native_source import extract, patch


def insert(source, offset, indent, snippet):
    return source[:offset] + "\n" + indent + snippet + source[offset:]


def observer(local, fields, actions):
    arms = " ".join(f'Some("{a}") => {a},' for a in actions)
    return '''
        if let Some(path) = std::env::var_os("COCTRA_FIELDS") {
            let observations: &[Option<u64>] = &[__OBSERVATIONS__];
            let values = observations.iter().map(|v| v.map_or_else(|| "-".to_owned(), |x| x.to_string())).collect::<Vec<_>>();
            std::fs::write(path, values.join(" ")).unwrap();
        }
        let LOCAL = match std::env::var("COCTRA_ACTION").ok().as_deref() {
            ARMS None => LOCAL, Some(_) => unreachable!(),
        };'''.replace("__OBSERVATIONS__", ", ".join(fields.values())).replace("LOCAL", local).replace("ARMS", arms)


def collect(binary, env, work, cases, actions, fields):
    result = {}
    record = work / "fields"
    for case in cases:
        record.unlink(missing_ok=True)
        outputs = {}
        for name in ("original", *actions):
            settings = dict(env, COCTRA_FIELDS=str(record)) if name == "original" else dict(env, COCTRA_ACTION=name)
            pager, plain = observe(binary, settings, work, case)
            outputs[name] = 2*pager + plain
        values = [None if v == "-" else int(v) for v in record.read_text().split()]
        if len(values) != len(fields):
            raise ValueError("incomplete receiver observation")
        result[case] = dict(values=values, out=outputs)
    return result


def requirements(project, stage, cases):
    # Human-level reproductions taken from the original issues. Current public
    # tests contribute only their already specified paging result.
    old = [(cases[i], 2, 2*v) for i, v in historical_tests(project, cases).values()]
    if stage == "first":
        examples = [((("--paging=always", short), 1, False), 2, 0) for short in ("-P", "-pp")]
        return dict(issue=old + examples)
    issue = ((("--paging=never", "--plain"), 0, True), 2, 0)
    history = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())
    queries = sorted(i for g in history["repetition_and_mode"]["groups"].values() for i in g["questions"])
    priors = json.loads((MEASUREMENTS / "bat-paging-controls.json").read_text())["states"][KEYS[0]]
    upstream = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][KEYS[0]]["states"]["upstream"]
    sources = {"earlier_upstream": upstream["observations"], **{n:v["native"]["observations"] for n,v in priors.items()}}
    return {n: old + [issue] + [(cases[i], 3, int(word[i])) for i in queries] for n, word in sources.items()}


def padded(case, n):
    word, split, tty = case
    # Duplicate the existing fixture's color setting before its arguments.
    return (("--color=never",)*n + word, split+n, tty)


def study(project, work, task, stage, keys):
    cases = scenarios()
    extra = additional_cases()
    contracts = requirements(project, stage, cases)
    # The old public tests and the issue define the lookup keys. Do not use
    # the previous repair or the historical answers to pick methods or a site.
    path, offset, indent, receiver, local, actions, module, struct, calls = locate(project, keys)
    crate, api = methods(project, module, struct)
    fields = numeric_fields(keys, receiver, calls, api)
    source = path.read_text()
    path.write_text(insert(source, offset, indent, observer(local, fields, actions)))
    env = probe_environment(work)
    training = {case for group in contracts.values() for case, _, _ in group}
    expanded = sorted({padded(case, n) for case in training for n in (0, 1, 4)})
    native_grades = {}
    try:
        binary = build(project)
        rows = collect(binary, env, work, expanded, actions, fields)
        results, rules = {}, {}
        for name, obligations in contracts.items():
            results[name] = {}
            for label, pads in (("unchanged", (0,)), ("shifted", (0, 1, 4))):
                wanted = [(padded(case,n), mask, v) for case, mask, v in obligations for n in pads]
                preds, fits = search(fields, rows, wanted, actions)
                rules[name, label] = (preds, fits)
                results[name][label] = dict(count=len(fits), example=fits[0] if fits else None)
            results[name]["witnesses"] = witnesses(rows, obligations, fields, calls)
        # Compile a shortest shifted repair chosen by stable expression length
        # then lexical order, independently of all grading scores.
        chosen = {}
        for (name, label), (preds, fits) in rules.items():
            if label != "shifted" or not fits:
                continue
            def render(fit):
                action, op, names = fit
                if not names:
                    return ""
                guard = (" && " if op == "all" else " || ").join(preds[n][0] for n in names)
                return f"let {local} = if {guard} {{ {action} }} else {{ {local} }};"
            code = min(map(render, fits), key=lambda s: (len(s), s))
            chosen.setdefault(code, []).append(name)
        # Read the independent grading data only after choosing the code.
        reference = json.loads((MEASUREMENTS / "bat-paging.json").read_text())["records"][task["instance_id"]]["states"]["upstream"]["observations"]
        extension = json.loads((MEASUREMENTS / "bat-paging-history.json").read_text())["additional_observations"]["graded"]
        validation = cases + (extra if stage != "first" else [])
        if any(fits for _, fits in rules.values()):
            missing = [c for c in validation if c not in rows]
            rows.update(collect(binary, env, work, missing, actions, fields))
            samples = [rows[c] for c in validation]
            for (name, label), (preds, fits) in rules.items():
                results[name][label]["validation"] = grade(fits, preds, samples, reference + (extension if stage != "first" else ""))
        if chosen:
            patch(project, task["test_patch"])
        for code, names in chosen.items():
            path.write_text(insert(source, offset, indent, code) if code else source)
            native = build(project)
            outputs = output_record(native, env, work, validation)
            target = reference + (extension if stage != "first" else "")
            native_grades[code] = dict(sources=sorted(names), official=official_tests(project, task),
                                       correct=sum(a==b for a,b in zip(outputs,target,strict=True)), total=len(target))
        if chosen:
            patch(project, task["test_patch"], reverse=True)
    finally:
        path.write_text(source)
    return dict(keys=keys, site=[path.relative_to(project).as_posix(),local], receiver=struct, crate=crate,
                api=api, fields=[list(f) for f in fields], actions=actions, training=len(training),
                shifted=len(expanded), results=results, native=native_grades)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    args = cli.parse_args()
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((args.root / "bat-tasks.json").read_text())["rows"]}
    report = {}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        first = work / "initial"
        extract(args.root, tasks[KEYS[0]]["base_commit"], first, "bat")
        first_keys = argument_ids(first, ["--paging=always", "-pp", "-P"])
        report["first"] = study(first, work, tasks[KEYS[0]], "first", first_keys)

        good, follow = work / "good", work / "follow"
        extract(args.root, GOOD, good, "bat")
        extract(args.root, tasks[KEYS[1]]["base_commit"], follow, "bat")
        spellings = ["--paging=never", "--plain"]
        keys = argument_ids(follow, spellings)
        known = relations(good, argument_ids(good, spellings))
        current = relations(follow, keys)
        added = sorted(current.keys() - known.keys())
        originals = {file: file.read_text() for file, _, _ in current.values()}
        report["follow"] = []
        for size in range(len(added)+1):
            for to_remove in combinations(added, size):
                for file, original in originals.items():
                    modified = original
                    spans = sorted((current[k][1:] for k in to_remove if current[k][0] == file), reverse=True)
                    for start, end in spans:
                        modified = modified[:start] + modified[end:]
                    file.write_text(modified)
                result = study(follow, work, tasks[KEYS[1]], "follow", keys)
                report["follow"].append(dict(removed=to_remove, result=result))
    print(json.dumps(report, indent=2, sort_keys=True))
