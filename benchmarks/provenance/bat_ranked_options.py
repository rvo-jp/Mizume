"""Compile a single option-priority decision into two unmodified historical bat releases."""
import argparse
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
import re
import tempfile

from bat_observer_source import argument_ids, relations
from bat_paging import KEYS, build, official_tests, observe, probe_environment, scenarios
from bat_paging_history import additional_cases, historical_tests, output_record
from bat_position_contract import APP, FLAGS, learn_explicit
from native_source import extract, patch


def count_presence(project, source, keys, env):
    # This is the older count getter already used for the repeated option.
    method, = set(re.findall(r'self\.matches\.(occurrences_of)\("plain"\)', source))
    exprs = {k: f'self.matches.{method}("{k}") > 0' for k in keys}
    anchor = "        let style_components = self.style_components()?;"
    if source.count(anchor) != 1:
        raise ValueError("ambiguous probe location")
    probe = ('        std::fs::write(std::env::var_os("MIZUME_COUNTS").unwrap(), format!("'
             + ",".join(["{}"]*len(keys)) + '", ' + ", ".join(exprs.values()) + ')).unwrap();\n')
    path = project / APP
    path.write_text(source.replace(anchor, probe + anchor))
    side = project / "counts"
    samples = []
    try:
        binary = build(project)
        for word in [(), *((flag,) for flag in FLAGS)]:
            side.unlink(missing_ok=True)
            observe(binary, dict(env, MIZUME_COUNTS=str(side)), project, (word, 0, False))
            expected = argument_ids(project, word) if word else []
            observed = side.read_text().split(",")
            if observed != [str(k in expected).lower() for k in keys]:
                raise ValueError(("count is not evidence of explicit input", word, observed))
            samples.append(dict(word=word, explicit=expected))
    finally:
        path.write_text(source)
    return dict(method=method, calibration=samples), exprs


def generate(base, readers, keep_auto):
    # The request plus the selected priority policy supply the three event roles.
    # Reuse the consumer's count threshold, disable action and normal stdin/tty behavior.
    old, = re.finditer(r'(?m)^        let paging_mode = match (self\.matches\..*?) \{\n.*?^        \};', base, re.S)
    pattern = (r'(?m)^                let extra_plain = ([^;\n]+);\n'
               r'                if extra_plain \|\| self\.matches\.\w+\("no-paging"\) \{\n'
               r'                    (\w+::\w+)\n                \} else if ')
    branch, = re.finditer(pattern, old[0])
    threshold, disable = branch.groups()
    def lookup(key):
        return (f'if {readers[key]} {{ self.matches.indices_of("{key}").and_then(|it| it.max()) }}'
                ' else { None }')

    # The count threshold itself proves an explicit plain occurrence in these releases.
    lines = [f'        let repeated = {threshold};',
             '        let last_plain = if repeated { self.matches.indices_of("plain").and_then(|it| it.max()) } else { None };',
             f'        let last_disable = std::cmp::max(last_plain, {lookup("no-paging")});',
             f'        let last_mode = {lookup("paging")};']
    normal = ('                if repeated {\n                    ' + disable + '\n                } else if '
              if keep_auto else '                if ')
    body = old[0][:branch.start()] + normal + old[0][branch.end():]
    lines += [body, f'        let paging_mode = if last_disable > last_mode {{ {disable} }} else {{ paging_mode }};']
    return base[:old.start()] + "\n".join(lines) + base[old.end():]


def declaration_candidates(project):
    # plain controls an independent display effect. Search the literal overrides
    # linking that option to paging; deleting an edge is a candidate, not a fact.
    ids = argument_ids(project, ["-p", "--paging=always"])
    edges = {k: v for k, v in relations(project, ids).items() if k[1] == "overrides_with"}
    if any(v[0] != project/"src/bin/bat/clap_app.rs" for v in edges.values()):
        raise ValueError("unsupported declaration site")
    return edges


def obligations(project, key, env):
    cases = scenarios()
    # The old source supplies its own tests and expected pager decisions.
    # The later benchmark's choice of PASS_TO_PASS names is reserved for grading.
    old = {name: (cases[i], 0, bool(want)) for name, (i, want) in historical_tests(project, cases).items()}
    if key == KEYS[0]:
        issue = [((("--paging=always", arg), 1, False), 0, False) for arg in ("-P", "-pp")]
    else:
        single = (("--plain",), 0, True)
        plain_style = observe(build(project), env, project, single)[1]
        # Keeping plain's separately observable display effect in both orders is
        # an explicit compatibility assumption in addition to the reported pager bug.
        issue = [((("--paging=never","--plain"), 0, True), 0, False),
                 ((("--paging=never","--plain"), 0, True), 1, plain_style),
                 ((("--plain","--paging=never"), 0, True), 1, plain_style)]
    return old, issue


def score(project, env, source, old, issue):
    (project/APP).write_text(source)
    binary = build(project)
    def passes(check):
        case, bit, expected = check
        return observe(binary, env, project, case)[bit] == expected
    return dict(issue_examples=[passes(c) for c in issue],
                old={name: passes(check) for name, check in old.items()})


def stage(root, task, project):
    extract(root, task["base_commit"], project, "bat")
    base = (project/APP).read_text()
    env = probe_environment(project)
    keys = argument_ids(project, ["-p","-P","--paging=always"])
    if 'occurrences_of("plain")' in base:
        learned, readers = count_presence(project, base, keys, env)
    else:
        learned, readers = learn_explicit(project, base, keys, env)
    path = project/"src/bin/bat/clap_app.rs"
    original = path.read_text()
    edges = declaration_candidates(project)
    old, issue = obligations(project, task["instance_id"], env)
    results = {}
    cases = scenarios() + additional_cases()
    for label, keep in (("last_explicit", False), ("keep_double_plain_in_auto", True)):
        source = generate(base, readers, keep)
        options = []
        valid = []
        for size in range(len(edges)+1):
            for subset in combinations(sorted(edges), size):
                text = original
                for _, a, b in sorted((edges[k] for k in subset), key=lambda x: -x[1]):
                    text = text[:a]+text[b:]
                path.write_text(text)
                row = score(project, env, source, old, issue)
                options.append(dict(removed=subset, **row))
                if all(row["issue_examples"]) and all(row["old"].values()):
                    valid.append((subset, text))
            if valid:
                break
        if len(valid) != 1:
            raise ValueError(("no unique minimum declaration edit", label, len(valid)))
        chosen, text = valid[0]
        path.write_text(text)
        binary = build(project)
        outcomes = output_record(binary, env, project, cases)
        patch(project, task["test_patch"])
        official = official_tests(project, task)
        patch(project, task["test_patch"], reverse=True)
        results[label] = dict(candidates=options, selected=chosen, official=official,
                              consumer_sha256=sha256(source.encode()).hexdigest(), observations=outcomes)
        path.write_text(original)
    return dict(base=task["base_commit"], learned=learned, issue_conditions=issue, results=results)


def run(root, work):
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root/"bat-tasks.json").read_text())["rows"]}
    return {key: stage(root, tasks[key], work/key) for key in KEYS}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    root = cli.parse_args().root.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(root, Path(tmp)), indent=2, sort_keys=True))
