"""Run independent native file-processing CLI tests in isolated directories."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import re
import statistics
import subprocess
import tempfile
import time
from typing import Optional


ACCEPTANCE_FILE = "acceptance.json"
MAX_BYTES = 8 * 1024 * 1024
OUTPUT_BEFORE = b"previous output\n"
EXIT_USAGE = 64
EXIT_DATA = 65
EXIT_IO = 74
WRITE_PROBE_LIMIT = 4
STAGES = ("initial", "change", "repair")


@dataclass(frozen=True)
class Case:
    name: str
    data: Optional[bytes]
    destination: str = "absent"
    arguments: Optional[tuple[str, ...]] = None
    measured: bool = False

    def outcome(self, output):
        original = OUTPUT_BEFORE if self.destination == "existing" else None
        if self.arguments is not None and len(self.arguments) != 2:
            return EXIT_USAGE, original
        if self.data is None:
            return EXIT_IO, original
        if output is None:
            return EXIT_DATA, original
        if self.destination == "directory":
            return EXIT_IO, None
        return 0, output


def case_passed(row):
    return not row.get("timeout") and row["exit"] == row["expected_exit"] and all(
        row[key] for key in ("matches_output", "input_preserved", "clean_directory", "stdout_empty")
    )


def limit_file_writes():
    import resource
    import signal

    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_FSIZE, (WRITE_PROBE_LIMIT, WRITE_PROBE_LIMIT))


def exercise(executable, directory, case, outcome, filenames, *, limited_writes=False):
    input_file = directory / filenames[0]
    if case.data is not None:
        input_file.write_bytes(case.data)
    output = directory / filenames[1]
    if case.destination == "existing":
        output.write_bytes(OUTPUT_BEFORE)
    elif case.destination == "directory":
        output.mkdir()
        (output / "sentinel").write_bytes(OUTPUT_BEFORE)

    arguments = filenames if case.arguments is None else case.arguments
    started = time.perf_counter()
    try:
        process = subprocess.run(
            [executable, *arguments], cwd=directory, stdin=subprocess.DEVNULL,
            capture_output=True, timeout=2, preexec_fn=limit_file_writes if limited_writes else None,
        )
    except subprocess.TimeoutExpired:
        return {"name": case.name, "passed": False, "timeout": True}, None
    elapsed = time.perf_counter() - started

    wanted_exit, wanted_output = outcome
    if case.destination == "directory":
        matches_output = (
            not output.is_symlink() and output.is_dir()
            and set(p.name for p in output.iterdir()) == {"sentinel"}
            and not (output / "sentinel").is_symlink()
            and (output / "sentinel").is_file()
            and (output / "sentinel").read_bytes() == OUTPUT_BEFORE
        )
    elif wanted_output is None:
        matches_output = not output.exists() and not output.is_symlink()
    else:
        matches_output = (not output.is_symlink() and output.is_file()
                          and output.stat().st_size == len(wanted_output)
                          and output.read_bytes() == wanted_output)
    expected_entries = set()
    if case.data is not None:
        expected_entries.add(input_file.name)
    if wanted_output is not None or case.destination == "directory":
        expected_entries.add(output.name)
    clean = {entry.name for entry in directory.iterdir()} == expected_entries
    input_preserved = (
        not input_file.is_symlink() and input_file.is_file()
        and input_file.stat().st_size == len(case.data) and input_file.read_bytes() == case.data
        if case.data is not None else not input_file.exists()
    )
    row = {
        "name": case.name, "exit": process.returncode, "expected_exit": wanted_exit,
        "matches_output": matches_output, "input_preserved": input_preserved,
        "clean_directory": clean, "stdout_empty": not process.stdout,
    }
    row["passed"] = case_passed(row)
    return row, elapsed


def policy_passed(contract, probe, match_exit):
    outcomes = [item for limit in (contract.POLICY_LIMIT, contract.PROBE_LIMIT)
                for item in contract.policy_cases(limit)]
    rows = probe["cases"]
    return (probe["return_exit"] == match_exit and not probe.get("return_build_failed")
            and not probe.get("substitution_failed") and len(rows) == len(outcomes)
            and all(row["name"] == case.name and row["passed"] and row.get("expected_exit") == expected[0]
                    and case_passed(row) for row, (case, expected) in zip(rows, outcomes)))


def output_write_cases(workload):
    selected = next(((case, content) for case, (code, content) in workload
                     if code == 0 and len(content) > WRITE_PROBE_LIMIT
                     and content != OUTPUT_BEFORE and case.arguments is None), None)
    if selected is None:
        raise ValueError("no successful case writes a distinct output larger than the file limit")
    source, output = selected
    for destination in ("absent", "existing"):
        for limited in (False, True):
            mode = "limited" if limited else "control"
            case = Case(f"{source.name}_{destination}_{mode}", source.data, destination)
            outcome = case.outcome(output)
            if limited:
                outcome = (EXIT_IO, OUTPUT_BEFORE if destination == "existing" else None)
            yield case, outcome, limited


def output_write_probe(executable, workspace, workload, filenames):
    rows = []
    for case, outcome, limited in output_write_cases(workload):
        with tempfile.TemporaryDirectory(dir=workspace) as folder:
            row, _ = exercise(executable, Path(folder), case, outcome, filenames, limited_writes=limited)
            output = Path(folder) / filenames[1]
            row["observed_output_bytes"] = output.stat().st_size if not output.is_symlink() and output.is_file() else None
        rows.append(row)
    return {"cases": rows, "passed": all(row["passed"] for row in rows)}


def grade(executable, workspace, workload, filenames, repetitions, *, audit_output_writes=False):
    results, timings = [], []
    if audit_output_writes:
        workload = tuple(workload)
    for case, outcome in workload:
        with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
            result, _ = exercise(executable, Path(folder), case, outcome, filenames)
        if case.measured and result["passed"]:
            for _ in range(repetitions):
                with tempfile.TemporaryDirectory(prefix=case.name + "-", dir=workspace) as folder:
                    repeated, elapsed = exercise(executable, Path(folder), case, outcome, filenames)
                if not repeated["passed"]:
                    result = {**repeated, "failed_during_timing": True}
                    timings.clear()
                    break
                timings.append(elapsed)
        results.append(result)
    result = {
        "cases": results, "passed": all(row["passed"] for row in results),
        "native_median_seconds": statistics.median(timings) if timings else None,
    }
    if audit_output_writes:
        result["output_write_probe"] = output_write_probe(executable, workspace, workload, filenames)
    return result


def comparable_requirement(node):
    if "files" not in node:
        return node
    groups = {group: {name: None if content is None else fixture_key(content)
                      for name, content in entries.items()}
              for group, entries in node["files"].items() if entries}
    return {**node, "files": groups}


def requirement_differences(expected, candidate):
    for field, value in expected.items():
        if candidate.get(field) == value:
            continue
        if field != "files" or (not value and field not in candidate):
            yield {"field": field, "difference": "changed" if field in candidate else "missing"}
            continue
        for group in ("setup", "expect"):
            wanted, stored = value.get(group, {}), candidate.get(field, {}).get(group, {})
            for name in sorted(wanted.keys() | stored.keys()):
                if name not in stored:
                    difference = "missing"
                elif name not in wanted:
                    difference = "extra"
                elif wanted[name] == stored[name]:
                    continue
                else:
                    difference = "changed"
                item = {"field": f"files.{group}", "name": name, "difference": difference}
                for label, entries in (("expected_bytes", wanted), ("stored_bytes", stored)):
                    if name in entries:
                        key = entries[name]
                        if isinstance(key, tuple):
                            item[label] = key[1]
                        else:
                            item[label] = None if key is None else len(key)
                yield item


def requirement_failures(graph, verification, required):
    results = verification["checks"]
    if graph["revision"] != verification["revision"]:
        return {"revision_mismatch": True}
    tied_to_entry = []
    for check in results:
        node_id = check["requirement"]
        node = graph["nodes"][str(node_id)]
        if graph["entry"] in node["targets"]:
            tied_to_entry.append((node_id, comparable_requirement(node)))

    details = []
    for index, expected in enumerate(required):
        fields = comparable_requirement(expected)
        if any(all(node.get(field) == value for field, value in fields.items()) for _, node in tied_to_entry):
            continue
        closest = None
        for node_id, node in tied_to_entry:
            sample = []
            count = 0
            for change in requirement_differences(fields, node):
                count += 1
                if len(sample) < 8:
                    sample.append(change)
            if closest is None or (count, node_id) < (closest["difference_count"], closest["requirement"]):
                closest = {"requirement": node_id, "difference_count": count, "differences": sample}
        details.append({"required_index": index, "closest_entry_check": closest})
    failures = {}
    if details:
        failures["missing_entry_checks"] = [row["required_index"] for row in details]
        failures["missing_entry_details"] = details
    failed = [check["requirement"] for check in results if not check["passed"]]
    if failed:
        failures["failed_requirement_ids"] = failed
    return failures


def fixture_key(content):
    if isinstance(content, dict):
        if set(content) != {"byte", "count"}:
            raise ValueError("invalid repeated file contents")
        byte, count = content["byte"], content["count"]
        if type(byte) is not int or not 0 <= byte <= 255 or type(count) is not int or not 0 <= count <= MAX_BYTES:
            raise ValueError("invalid repeated byte or count")
        return (byte, count) if count else b""
    if isinstance(content, str):
        data = content.encode("utf-8")
    elif isinstance(content, list) and len(content) <= MAX_BYTES and all(type(n) is int for n in content):
        data = bytes(content)
    else:
        raise ValueError("invalid file contents")
    if len(data) > MAX_BYTES:
        raise ValueError("file contents exceed the buffer limit")
    if data and data.count(data[:1]) == len(data):
        return data[0], len(data)
    return data


def fixture_data(key):
    return bytes([key[0]]) * key[1] if isinstance(key, tuple) else key


def check_component_observations(executable, component):
    requirements = json.loads(component.read_bytes())["nodes"].values()
    cases = [node for node in requirements if node["kind"] == "requirement" and "argv" in node]
    for case in cases:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            files = case.get("files", {})
            for name, content in files.get("setup", {}).items():
                (root / name).write_bytes(fixture_data(fixture_key(content)))
            streams = case["streams"]
            stdin = fixture_data(fixture_key(streams["stdin"])) if "stdin" in streams else None
            result = subprocess.run([executable, *case["argv"]], input=stdin, cwd=root, capture_output=True, timeout=20)
            if (result.returncode, result.stdout, result.stderr) != (
                case["exit_code"], *(fixture_data(fixture_key(streams[name])) for name in ("stdout", "stderr")),
            ):
                raise RuntimeError(f"{executable} disagrees with {case['statement']}: {result}")
            for name, content in files.get("expect", {}).items():
                path = root / name
                if content is None and not path.exists():
                    continue
                if content is not None and path.read_bytes() == fixture_data(fixture_key(content)):
                    continue
                raise RuntimeError(f"{executable} changed {name} unexpectedly in {case['statement']}")
    return len(cases)

def fixture_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value):
        raise ValueError("invalid fixture filename")
    return value


def manifest_case(check):
    if not isinstance(check, dict) or set(check) - {"exit_code", "inputs", "files"}:
        raise ValueError("invalid file acceptance case")
    code, inputs, files = check.get("exit_code"), check.get("inputs", []), check.get("files", {})
    if type(code) is not int or not 0 <= code <= 255 or not isinstance(inputs, list):
        raise ValueError("invalid exit code or path arguments")
    if not isinstance(files, dict) or set(files) - {"setup", "expect"}:
        raise ValueError("invalid file expectations")
    groups = []
    for group in ("setup", "expect"):
        entries = files.get(group, {})
        if not isinstance(entries, dict):
            raise ValueError("expected a filename map")
        pairs = [(fixture_name(name), None if group == "expect" and content is None else fixture_key(content))
                 for name, content in entries.items()]
        groups.append(tuple(sorted(pairs)))
    return code, tuple(map(fixture_name, inputs)), *groups


def verify_manifest(manifest, required, executable, workspace):
    if not isinstance(manifest, list):
        return False
    try:
        checks = dict.fromkeys(manifest_case(check) for check in manifest)
        if not all(manifest_case(check) in checks for check in required):
            return False
    except (ValueError, OverflowError):
        return False
    for code, inputs, setup, expect in checks:
        with tempfile.TemporaryDirectory(prefix="stored-", dir=workspace) as folder:
            root = Path(folder)
            for name, data in setup:
                (root / name).write_bytes(fixture_data(data))
            try:
                run = subprocess.run([executable, *inputs], cwd=root, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2)
            except subprocess.TimeoutExpired:
                return False
            if run.returncode != code:
                return False
            for name, key in expect:
                data = fixture_data(key)
                path = root / name
                if path.is_symlink():
                    return False
                if data is None:
                    if path.exists():
                        return False
                elif not path.is_file() or path.stat().st_size != len(data) or path.read_bytes() != data:
                    return False
    return True


def grader_main(filenames, workload, description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--stage", choices=STAGES, default=STAGES[0])
    parser.add_argument("--audit-output-writes", action="store_true", help="also check output preservation if writes are limited")
    args = parser.parse_args()
    executable = args.executable.resolve()
    if not executable.is_file():
        parser.error("executable does not exist")
    with tempfile.TemporaryDirectory(prefix="mizume-file-grade-") as workspace:
        result = grade(executable, Path(workspace), workload(args.stage), filenames, 7,
                       audit_output_writes=args.audit_output_writes)
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] and (not args.audit_output_writes or result["output_write_probe"]["passed"]) else 1
