"""Audit test evidence and the cost left before editing in two frozen public cohorts."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from statistics import median
import subprocess
import tarfile
import tempfile

from maintenance_traces import missing_tool_calls, projected_cost

MEASUREMENTS = Path(__file__).resolve().parents[2] / "docs/measurements"


def digest(blob):
    return hashlib.sha256(blob).hexdigest()


def test_body(name, text, rust):
    if rust:
        pattern = r"^fn " + re.escape(name) + r"\(\)"
    else:
        suite, test = name.split(".")
        pattern = r"^TEST(?:_F)?\(" + re.escape(suite) + r",\s*" + re.escape(test) + r"\)"
    blocks = re.findall(pattern + r"[^\n]*\n[\s\S]*?^\}", text, re.M)
    if len(blocks) > 1:
        raise ValueError("ambiguous test body: " + name)
    return blocks[0] if blocks else None


def failure_origins(root, task, names):
    rust = task["repo"] == "sharkdp/bat"
    path, = re.findall(r"^diff --git a/((?:test|tests)/[\w-]+\.(?:rs|cc)) b/\1$", task["test_patch"], re.M)
    rev = task["base_commit"]
    with tarfile.open(root / (rev + ".tar.gz")) as archive:
        old = archive.extractfile(task["repo"].split("/")[-1] + "-" + rev + "/" + path).read()
    with tempfile.TemporaryDirectory() as tmp:
        file = Path(tmp) / path
        file.parent.mkdir()
        file.write_bytes(old)
        subprocess.run(["git", "apply", "--whitespace=nowarn", "--include=" + path, "-"],
                       cwd=tmp, input=task["test_patch"], text=True, check=True)
        after = file.read_text()
    result = {}
    for name in names:
        before = test_body(name, old.decode(), rust)
        current = test_body(name, after, rust)
        if current is None:
            raise ValueError("unrecognized failed test: " + name)
        result[name] = "added" if before is None else ("unchanged" if current == before else "modified")
    return result


def fmt_test_build(log):
    # These public logs run one CMake target followed by one matching CTest.
    match, = re.finditer(r"^\+ cmake --build .* --target ([\w-]+)$", log, re.M)
    target = match[1]
    test, = re.finditer(r"^\+ ctest .* -R "+re.escape(target)+r"$", log, re.M)
    build = log[match.end():test.start()]
    ran = re.search(r"^\d+: Test command: /testbed/build/bin/"+re.escape(target)+r"$", log[test.end():], re.M)
    linked = re.search(r"Linking CXX executable (?:\S*/)?"+re.escape(target)+r"$", build, re.M)
    done = re.search(r"Built target "+re.escape(target)+r"$", build, re.M)
    failed = re.search(r"^gmake: \*\*\* .* Error \d+$", build, re.M)
    if not ran or not (bool(failed) ^ bool(done)):
        raise ValueError("inconclusive public build/execution record: "+target)
    return dict(target=target, build_failed=bool(failed), linked=bool(linked), test_executed=True)


def audit(root, task, public):
    key = task["instance_id"]
    raw = (root / (key + ".traj.json")).read_bytes()
    if digest(raw) != public["sha256"]:
        raise ValueError("unexpected agent trace")
    trace = json.loads(raw)
    turns = [m for m in trace["messages"] if m.get("usage")]
    boundary = public["inspection_calls"]
    # Stop just before the first patch attempt or driver creation. Grant the
    # entire rest of the solution, its verification and submission at zero cost.
    prompts = [t["usage"]["input_tokens"] for t in turns[:boundary]]
    missing = missing_tool_calls(turns[:boundary], trace["messages"])
    record = dict(exit_status=trace["info"]["exit_status"], public_pass=public["resolved"],
                  prefix_input=projected_cost(prompts, missing), shared_control=public["shared_control"])
    if record["exit_status"] != "Submitted":
        if trace["info"]["submission"] or record["public_pass"]:
            raise ValueError("unexpected unsubmitted trace")
        return record
    raw_report = (root / (key + ".report.json")).read_bytes()
    raw_log = (root / (key + ".test_output.txt")).read_bytes()
    report = json.loads(raw_report)[key]
    if report["resolved"] != public["resolved"] or not report["patch_successfully_applied"]:
        raise ValueError("verdict or patch differs")
    log = raw_log.decode()
    if task["repo"] == "sharkdp/bat":
        observed = {n: s == "ok" for n, s in re.findall(r"^test (\w+) \.\.\. (ok|FAILED)$", log, re.M)}
    else:
        record["test_build"] = fmt_test_build(log)
        observed = {n: s == "OK" for s, n in re.findall(r"\[\s+(OK|FAILED)\s+\] ([\w./]+) \(\d+ ms\)", log)}
    codes = sorted(set(re.findall(r"^error\[(E\d+)\]", log, re.M)))
    failed_names = []
    groups = {}
    for group in ("FAIL_TO_PASS", "PASS_TO_PASS"):
        status = report["tests_status"][group]
        expected = set(task[group])
        if set(status["success"]) | set(status["failure"]) != expected:
            raise ValueError(f"missing {group} verdicts in {key}")
        for name in status["success"]:
            if observed.get(name) is not True:
                raise ValueError(f"missing successful observation in {key}: {name}")
        for name in status["failure"]:
            if observed.get(name) is not False and not (codes and not observed):
                raise ValueError(f"missing failing observation in {key}: {name}")
            failed_names.append(name)
        groups[group] = dict(passed=len(status["success"]), failed=sorted(status["failure"]))
    record.update(report_sha256=digest(raw_report), output_sha256=digest(raw_log), groups=groups,
                  compiler_codes=codes, observed_tests=len(observed),
                  failed_test_bodies=failure_origins(root, task, failed_names) if failed_names else {})
    return record


def summarize(cases, selected):
    baseline = median(r["shared_control"] for r in cases.values())
    free = median(0 if k in selected else r["shared_control"] for k,r in cases.items())
    prefix = median(r["prefix_input"] for r in cases.values())
    # Basis points of each eligible case that can remain if all other costs stay fixed.
    def meets_target(basis_points):
        scaled = [r["shared_control"] * (basis_points if k in selected else 10000) for k,r in cases.items()]
        return 10 * median(scaled) <= 3 * 10000 * baseline
    max_residual = next((i for i in range(10000, -1, -1) if meets_target(i)), None)
    return dict(max_residual_basis_points=max_residual, n=len(cases), public_pass=sum(r["public_pass"] for r in cases.values()),
                zero_cost_cases=sorted(selected), shared_median=baseline,
                zero_cost_median=free, zero_cost_ratio=free/baseline,
                pre_edit_median=prefix, pre_edit_ratio=prefix/baseline)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    root = cli.parse_args().root
    index = {r["id"]:r for r in json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())["cases"]}
    all_cases, projects = {}, {}
    for project in ("bat", "fmt"):
        cases = {}
        for row in json.loads((root / (project + "-tasks.json")).read_text())["rows"]:
            task = row["row"]
            key = task["instance_id"]
            cases[key] = audit(root, task, index[key])
        selected = {k for k,r in cases.items() if r.get("compiler_codes") or r.get("test_build", {}).get("build_failed") or
                    "unchanged" in r.get("failed_test_bodies", {}).values()}
        # No Linux submission for this case. Native replay verified the failure
        # in the exact old string-elements client (independently archived).
        if project == "fmt":
            replay = json.loads((MEASUREMENTS / "fmt/fmt-candidate-replay.json").read_text())
            old = replay["3863"]["states"]["reconstructed_worktree"]["observations"]["c++20"]["old_string_elements"]
            if "compile_error" not in old:
                raise ValueError("missing reconstructed old-client regression")
            selected.add("fmtlib__fmt-3863")
        projects[project] = summarize(cases, selected)
        all_cases.update(cases)
    if all_cases.keys() != index.keys():
        raise ValueError("incomplete development cohorts")
    print(json.dumps(dict(cases=all_cases, projects=projects), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
