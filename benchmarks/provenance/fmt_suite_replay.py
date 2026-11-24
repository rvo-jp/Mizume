"""Replay the benchmark's fmt test targets before and after their expectations changed."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree

from native_source import extract, patch
from fmt_candidate_replay import MEASUREMENTS, apply_observed, published_patch


def evaluate(project, build, target, wanted, standard):
    subprocess.run(["cmake", "-S", project, "-B", build, "-DFMT_DOC=OFF", "-DFMT_TEST=ON",
                    "-DCMAKE_CXX_STANDARD=" + str(standard), "-DCMAKE_CXX_FLAGS=-I" + str(project / "include"),
                    "-DCMAKE_POLICY_VERSION_MINIMUM=3.5"], capture_output=True, text=True, check=True)
    run = subprocess.run(["cmake", "--build", build, "--target", target, "--parallel", "2"],
                         capture_output=True, text=True)
    if run.returncode:
        errors = re.findall(r"(?:fatal )?error: (.+)", run.stderr)
        if not errors:
            raise RuntimeError(run.stderr[-1200:] + run.stdout[-1200:])
        return {"status": "build_error", "diagnostic": errors[0].replace(str(build.parent), "<work>")}
    binary = build / "bin" / target
    with tempfile.TemporaryDirectory(dir=build) as tmp:
        xml = Path(tmp) / "result.xml"
        result = subprocess.run([binary, "--gtest_output=xml:" + str(xml)], cwd=build,
                                capture_output=True, text=True)
        if not xml.exists():
            raise RuntimeError(f"{target} exited {result.returncode} without test outcomes: {result.stderr[-500:]}")
        cases = {}
        for case in ElementTree.parse(xml).iter("testcase"):
            name = case.attrib["classname"] + "." + case.attrib["name"]
            if name in cases:
                raise ValueError("duplicate test case")
            failed = case.find("failure") is not None or case.find("error") is not None
            skipped = (case.get("status") != "run" or case.get("result") in ("skipped", "suppressed")
                       or case.find("skipped") is not None)
            cases[name] = "failed" if failed else ("skipped" if skipped else "passed")
    failed = sorted(k for k, v in cases.items() if v == "failed")
    if not cases or bool(failed) != bool(result.returncode):
        raise RuntimeError("inconsistent gtest status")
    return dict(status="failed" if failed else "passed", tests=len(cases), failed=failed,
                skipped=sorted(k for k, v in cases.items() if v == "skipped"),
                names_sha256=hashlib.sha256("\n".join(sorted(cases)).encode()).hexdigest(),
                required={name: cases.get(name, "absent") for name in wanted})


def replay(root, task, public):
    key, rev = task["instance_id"], task["base_commit"]
    raw = (root / (key + ".traj.json")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != public["sha256"]:
        raise ValueError("unexpected trace")
    trace = json.loads(raw)
    candidate = published_patch(trace)
    target, = re.findall(r"^diff --git a/test/([\w-]+)\.cc b/test/\1\.cc$", task["test_patch"], re.M)
    if not re.search(r"cmake --build .* --target " + re.escape(target) + r"$", task["eval_script"], re.M):
        raise ValueError("test target differs from public evaluation")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        project = work / "source"
        extract(root, rev, project, "fmt")
        standard = 17
        if key == "fmtlib__fmt-1683":
            # This unused draft <format> shadows the SDK header via -Itest on libc++.
            # Leaving it visible defines std::vformat in multiple Google Test objects.
            (project / "test/format").rename(project / "test/format-draft")
        wanted = task["FAIL_TO_PASS"]
        if not isinstance(wanted, list) or not wanted:
            raise ValueError("missing target assertions")
        # Build from scratch after each change. Save the original headers so the
        # unfinished candidate's final literal edit is restored as well as its patch.
        paths = re.findall(r"^\+\+\+ b/(include/fmt/[\w.-]+\.h)$", candidate, re.M)
        original = {name: (project / name).read_bytes() for name in paths}
        states = {}
        for state in ("base", "candidate", "upstream"):
            if state == "candidate":
                apply_observed(project, trace, candidate)
            elif state == "upstream":
                for name, contents in original.items():
                    (project / name).write_bytes(contents)
                patch(project, task["patch"])
            states[state] = {"old": evaluate(project, work / (state + "-old"), target, wanted, standard)}
            patch(project, task["test_patch"])
            states[state]["new"] = evaluate(project, work / (state + "-new"), target, wanted, standard)
            patch(project, task["test_patch"], reverse=True)
        return dict(base=rev, target=target, cxx_standard=standard, public_pass=public["resolved"],
                    exit_status=trace["info"]["exit_status"], states=states)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    cli.add_argument("--case", dest="cases", action="append", help="replay one named instance (repeatable)")
    args = cli.parse_args()
    public = {r["id"]: r for r in json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())["cases"]
              if r["id"].startswith("fmtlib__fmt-")}
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((args.root / "fmt-tasks.json").read_text())["rows"]}
    if tasks.keys() != public.keys():
        raise ValueError("incomplete cohort")
    if args.cases:
        tasks = {key: tasks[key] for key in args.cases}
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = {pool.submit(replay, args.root, task, public[key]): key for key, task in tasks.items()}
        for job in as_completed(jobs):
            key = jobs[job]
            results[key] = job.result()
            print(key, {k: v['status'] for k,v in results[key]['states']['candidate'].items()}, file=sys.stderr, flush=True)
    print(json.dumps(results, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
