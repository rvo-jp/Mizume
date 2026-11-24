"""Find integer accumulations consistent with a padded field's inferred internal size."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile

from maintenance_issue_checks import locale_driver, task
from fmt_suite_replay import evaluate
from native_source import extract, patch

# Whole, named accumulation statements only. Exclude preprocessor continuations.
ACCUMULATION = re.compile(r'^( *)([A-Za-z_]\w*) \+= (.+);$')
RECORDER = r'''
#include <cstdio>
#include <type_traits>
template <class T> inline void record_width_candidate(unsigned site, const T& value) {
  if constexpr (std::is_integral_v<T> && sizeof(T) <= sizeof(long long))
    std::fprintf(stderr, "value %u %lld\n", site, static_cast<long long>(value));
}
'''


def sites(project):
    locations = []
    for path in sorted((project / 'include/fmt').glob('*.h')):
        original = path.read_text().splitlines(keepends=True)
        lines = original.copy()
        for i, line in enumerate(original):
            match = ACCUMULATION.fullmatch(line.rstrip('\n'))
            if not match or (i and original[i-1].rstrip().endswith('\\')):
                continue
            pad, variable, _ = match.groups()
            site = len(locations)
            lines[i] = (pad + '{ ' + line.strip() + ' if (!__builtin_is_constant_evaluated()) '
                        + f'record_width_candidate({site}, {variable}); }}\n')
            locations.append(dict(path=str(path.relative_to(project)), line=i+1, statement=line.strip()))
        if lines != original:
            path.write_text(''.join(lines))
    return locations


def observe(work, project, code):
    source = work/'localized.cc'
    # Delimit each native format invocation. Tracing the separate bare render
    # in the same call would mix evidence from two different executions.
    lines = code.splitlines()
    for i, line in enumerate(lines):
        match = re.match(r'fmt::print\("(\w+)\\t(\w+)\\t(\w+)\\t', line)
        if match:
            label = '/'.join(match.groups())
            lines[i] = f'std::fprintf(stderr, "case {label}\\n");\n' + line
    source.write_text('\n'.join(lines))
    recorder = work/'recorder.h'
    recorder.write_text(RECORDER)
    exe = work/'trace'
    subprocess.run(['clang++', '-std=c++17', '-DFMT_HEADER_ONLY', '-include', recorder,
                    '-I', project/'include', source, '-o', exe], check=True)
    run = subprocess.run([exe], capture_output=True, text=True, check=True)
    logs = {}
    for line in run.stderr.splitlines():
        if line.startswith('case '):
            _, label = line.split()
            if label in logs:
                raise ValueError('duplicate execution')
            current = logs[label] = {}
        elif line.startswith('value '):
            _, site, value = line.split()
            current.setdefault(int(site), set()).add(int(value))
        else:
            raise ValueError(line)
    return logs, run.stdout


def repair(root, work, row, selected, reference, code, width):
    # Start from pristine, uninstrumented headers and use only argument names
    # already passed to the same receiver/method in the same product file.
    project = work / "ordinary"
    extract(root, row["base_commit"], project, "fmt")
    driver = work / "repair.cc"
    driver.write_text(code)
    base = reference["base"]
    outcomes = []
    passing = []
    for item in selected:
        path = project / item["path"]
        original = path.read_text()
        lines = original.splitlines(keepends=True)
        index = item["line"] - 1
        if lines[index].strip() != item["statement"]:
            raise ValueError("trace line differs from the uninstrumented source")
        for call in re.finditer(r"\b(\w+\.\w+)\((\w+)\)", lines[index]):
            args = set(re.findall(r"\b"+re.escape(call[1])+r"\((\w+)\)", original)) - {call[2]}
            for name in sorted(args):
                modified = lines.copy()
                modified[index] = lines[index][:call.start(2)] + name + lines[index][call.end(2):]
                path.write_text("".join(modified))
                result = dict(path=item["path"], line=item["line"], replacement=modified[index].strip())
                exe = work / "ordinary-driver"
                build = subprocess.run(["clang++", "-std=c++17", "-DFMT_HEADER_ONLY", "-I", project / "include",
                                        driver, "-o", exe], capture_output=True, text=True)
                if build.returncode:
                    diagnostic = re.search(r"error: ([^\n]+)", build.stderr)
                    if not diagnostic:
                        raise RuntimeError(build.stderr)
                    result["diagnostic"] = diagnostic[1]
                else:
                    judged = {}
                    for line in subprocess.check_output([exe], text=True).splitlines():
                        loc, label, form, value = line.split("\t")
                        fields = base[loc][label]
                        expected = fields["unpadded"].rjust(width) if form == "localized" else fields[form]
                        key = loc, label, form
                        if key in judged:
                            raise ValueError("duplicate native observation")
                        judged[key] = value == expected
                    keys = {(loc,label,form) for loc, cases in base.items() for label, fields in cases.items()
                            for form, v in fields.items() if isinstance(v, str)}
                    if judged.keys() != keys:
                        raise ValueError("incomplete candidate output")
                    first = [ok for (loc,label,form), ok in judged.items()
                             if loc == "reported" and label != "alternate" and form == "localized"]
                    result.update(requested_passed=sum(first), requested=len(first),
                                  all_passed=sum(judged.values()), total=len(judged))
                    if all(first):
                        passing.append((result, path, path.read_bytes()))
                outcomes.append(result)
                path.write_text(original)
    # Only now use the upstream edit and the later test changes for grading.
    def optimized_code():
        cmd = ["clang++", "-std=c++17", "-O2", "-S", "-DFMT_HEADER_ONLY", "-I", (project / "include").relative_to(work),
               driver.name, "-o", "-"]
        return subprocess.run(cmd, cwd=work, check=True, capture_output=True).stdout

    patch(project, row["patch"])
    upstream_assembly = optimized_code()
    for result, path, candidate in passing:
        result["matches_upstream_header"] = path.read_bytes() == candidate
    patch(project, row["patch"], reverse=True)
    patch(project, row["test_patch"])
    target, = re.findall(r"^diff --git a/test/([\w-]+)\.cc b/test/\1\.cc$", row["test_patch"], re.M)
    for index, (result, path, candidate) in enumerate(passing):
        original = path.read_bytes()
        path.write_bytes(candidate)
        assembly = optimized_code()
        result["matches_upstream_optimized_assembly"] = assembly == upstream_assembly
        result["assembly_sha256"] = sha256(assembly).hexdigest()
        result["official"] = evaluate(project, work / f"suite-{index}", target, row["FAIL_TO_PASS"], 17)
        path.write_bytes(original)
    return outcomes


def localize(root, work, reference):
    row = task(root, 'fmt', 3272)
    project = work/'fmt'
    extract(root, row['base_commit'], project, 'fmt')
    code, width = locale_driver(project, row['problem_statement'])
    locations = sites(project)
    logs, stdout = observe(work, project, code)
    if reference['base_commit'] != row['base_commit'] or reference['width'] != width:
        raise ValueError('mismatched native reference')
    flat = {f'{loc}/{label}/{form}': value for loc, cases in reference['base'].items()
            for label, fields in cases.items() for form, value in fields.items() if isinstance(value, str)}
    outputs = {f'{loc}/{label}/{form}': value for loc,label,form,value in
               (line.split('\t') for line in stdout.splitlines())}
    if outputs != flat or logs.keys() != flat.keys():
        raise ValueError('instrumented output differs from original')
    candidates = set(range(len(locations)))
    coverage_only = candidates.copy()
    counts = {}
    for label, field in reference['base']['reported'].items():
        if label == 'alternate' or field['matches_width']:
            continue
        actual = field['localized']
        bare = field['unpadded']
        if actual.lstrip(' ') != bare or len(actual) == len(bare):
            raise ValueError('field is not right-aligned with visible leading padding')
        implied = width - (len(actual)-len(bare))
        read = logs[f'reported/{label}/localized']
        found = {site for site, values in read.items() if implied in values}
        coverage_only.intersection_update(read)
        candidates &= found
        counts[label] = dict(implied=implied, actual_body=len(bare), executed_integer_sites=len(read),
                             matching_sites=len(found))
    if not counts:
        raise ValueError("no failing visible field on which to localize a computation")
    selected = [locations[i] for i in sorted(candidates)]
    return dict(base_commit=row['base_commit'], instrumented=len(locations),
                observations_checked=len(flat), cases=counts, executed_on_all_failures=len(coverage_only),
                candidates=selected, repairs=repair(root, work, row, selected, reference, code, width))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('root', type=Path)
    cli.add_argument('observations', type=Path)
    args = cli.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(localize(args.root, Path(tmp), json.loads(args.observations.read_text())['fmt']),
                         indent=2, sort_keys=True))
