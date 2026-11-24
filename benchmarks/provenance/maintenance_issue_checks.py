"""Calibrate working examples from two public reports against their original test fixtures."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from bat_paging import build
from native_source import extract, patch


def task(root, project, number):
    rows = json.loads((root / f"{project}-tasks.json").read_text())["rows"]
    row, = [r["row"] for r in rows if r["row"]["instance_id"].endswith(f"-{number}")]
    return row


def pager_fixtures(project, flags):
    tests = (project / "tests/integration_tests.rs").read_text()
    fixtures = {}
    # Admit only straight chains of literal argv, optional echo pager, and a
    # successful exact stdout assertion. Never execute a command from the issue.
    expression = r'fn (\w+)\(\) \{\s*bat\(\)((?:\s*\.(?:arg|env)\([^()\n]*\))*)\s*\.assert\(\)\s*\.success\(\)\s*\.stdout\((?:predicate::eq\()?"[^"\n]*"(?:\)\.normalize\(\))?\);\s*\}'
    for name, chain in re.findall(expression, tests):
        args = re.findall(r'\.arg\("([^"]+)"\)', chain)
        if not flags.intersection(args) or len(args) != chain.count(".arg("):
            continue
        env = dict(re.findall(r'\.env\("(PAGER|BAT_PAGER)", "(echo [a-z-]+|)"\)', chain))
        if len(env) != chain.count(".env("):
            continue
        keep = [s for s in args if s not in flags]
        if not keep or not re.fullmatch(r'[\w.-]+\.txt', keep[-1]):
            continue
        if not (project / "tests/examples" / keep[-1]).is_file():
            raise ValueError("fixture input missing")
        fixtures[name] = (keep, env)
    return fixtures


def bat_stage(project, work, fixtures, setting, working, requested):
    binary = build(project)
    cfg = work / "bat_config"
    cfg.write_text(setting + "\n")
    result = {}
    for name, (args, env) in fixtures.items():
        # An echo pager named in this very fixture can observe a process launch.
        # When there is no marker the pair is unclassified, even if stdout differs.
        marks = {v.removeprefix("echo ") + "\n" for v in env.values() if v}
        for use_config in (False, True):
            rows = {}
            for flag in ["", working, *requested]:
                cmd = [binary, *([] if use_config else ["--no-config"]), *([flag] if flag else []), *args]
                call = subprocess.run(cmd, cwd=project / "tests/examples", capture_output=True,
                                      env=dict(HOME=str(work), PATH=os.defpath, LC_ALL="C", TERM="dumb",
                                               BAT_CONFIG_PATH=str(cfg), **env), stdin=subprocess.DEVNULL, timeout=10)
                rows[flag] = dict(exit=call.returncode, stdout=call.stdout.decode())
            body = (project / "tests/examples" / args[-1]).read_text()
            useful = (bool(marks) and body not in marks
                      and all(r["stdout"] in marks | {body} for r in rows.values())
                      and all(r["exit"] == 0 for r in rows.values())
                      and rows[""]["stdout"] in marks and rows[working]["stdout"] not in marks)
            hits = [f for f in requested if rows[f]["stdout"] in marks] if useful else None
            result.setdefault(name, {})["config" if use_config else "no_config"] = dict(
                calibrated=useful, still_pages=hits, observations=rows)
    return result


def paging(root, work):
    row = task(root, "bat", 2201)
    issue = row["problem_statement"].split("**How did you install")[0]
    setting, = re.findall(r'I set `(--[\w-]+=[\w-]+)` in my', issue)
    working, = re.findall(r'long option `bat (--[\w-]+=[\w-]+)`', issue)
    requested = re.findall(r'`bat (-[A-Za-z]+)`', issue.split("**What did you expect")[1])
    if len(set(requested)) != 2:
        raise ValueError("expected two short invocations")
    project = work / "bat"
    extract(root, row["base_commit"], project, "bat")
    fixtures = pager_fixtures(project, {setting, working, *requested})
    if not fixtures:
        raise ValueError("no simple historical fixtures")
    def observe():
        return bat_stage(project, work, fixtures, setting, working, requested)
    base = observe()
    patch(project, row["patch"])
    return dict(base_commit=row["base_commit"], working=working, requested=requested,
                fixtures=fixtures, base=base, upstream=observe())


def locale_driver(project, issue):
    # Emit only validated literals from the report and locale facets declared by
    # the pinned test suite. Keep the public API, labels and widths independent of the fix.
    pattern = r'fmt::print\("\s*(\w+) = \{:(\d+)\.(\d+)Lf\}\\n", (-?[0-9\x27]+\.[0-9]+)\);'
    calls = re.findall(pattern, issue)
    alternative, = re.findall(r'change the last number to `(\d+\.\d+)`', issue)
    if len(calls) != 6 or len({c[1:3] for c in calls}) != 1:
        raise ValueError("inconsistent reported field widths")
    loc, = re.findall(r'std::locale::global\(std::locale\("([A-Za-z_.0-9-]+)"\)\);', issue)
    tests = (project / "test/xchar-test.cc").read_text()
    facet_pattern = r'(template <typename Char> struct (\w+) : std::numpunct<Char> \{.*?^\};)'
    facets = {name: definition for definition, name in re.findall(facet_pattern, tests, re.S | re.M)}
    locales = [("reported", f'std::locale("{loc}")'), ("classic", "std::locale::classic()")]
    locales += [(name, f"std::locale(std::locale::classic(), new {name}<char>())") for name in facets]
    code = ['#include <fmt/format.h>', '#include <locale>', '#include <iostream>', *facets.values(),
            'int main() {']
    width = int(calls[0][1])
    for name, expr in locales:
        code.append(f'std::locale::global({expr});')
        for label, w, precision, value in [*calls, ("alternate", *calls[0][1:3], alternative)]:
            for variant, spec in [('localized', f'{w}.{precision}Lf'), ('unlocalized', f'{w}.{precision}f'),
                                  ('unpadded', f'.{precision}Lf')]:
                code.append(f'fmt::print("{name}\\t{label}\\t{variant}\\t{{:{spec}}}\\n", {value});')
    return "\n".join([*code, "}"]), width


def localization(root, work):
    row = task(root, "fmt", 3272)
    project = work / "fmt"
    extract(root, row["base_commit"], project, "fmt")
    source, width = locale_driver(project, row["problem_statement"])
    driver = work / "fields.cc"
    driver.write_text(source)
    def observe():
        exe = work / "fields"
        subprocess.run(["clang++", "-std=c++17", "-DFMT_HEADER_ONLY", "-I", project / "include", driver,
                        "-o", exe], check=True)
        result = {}
        for line in subprocess.check_output([exe], text=True).splitlines():
            locale, case, form, output = line.split("\t")
            result.setdefault(locale, {}).setdefault(case, {})[form] = output
        for samples in result.values():
            for fields in samples.values():
                # All tested digits, punctuation and spaces are single-column ASCII.
                bare = fields["unpadded"]
                if not bare.isascii() or bare.startswith(" "):
                    raise ValueError("cannot infer the field's display width")
                fields["matches_width"] = fields["localized"] == bare.rjust(width)
        return result
    base = observe()
    patch(project, row["patch"])
    # Preserve whitespace following the literal "= " prefix used by fmt::print.
    fields = dict(re.findall(r"^ *([A-Z]+) = ([^\r\n]+)\r?$", row["problem_statement"], re.M))
    reported = {k: v["localized"] for k, v in base["reported"].items() if k != "alternate"}
    if fields != reported:
        raise ValueError("native bytes differ from the archived issue transcript")
    return dict(base_commit=row["base_commit"], width=width, report_field_widths={k: len(v) for k,v in fields.items()},
                base=base, upstream=observe())


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    root = cli.parse_args().root.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        print(json.dumps(dict(fmt=localization(root, work), bat=paging(root, work)), indent=2, sort_keys=True))
