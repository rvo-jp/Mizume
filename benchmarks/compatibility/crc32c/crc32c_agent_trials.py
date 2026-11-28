"""Run a paired CRC32C handoff pilot from an independently accepted C API."""

import argparse
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from unittest.mock import patch

from benchmarks.agents.compare import ARTIFACTS, agent_run, codex_metrics, provenance, version
from benchmarks.compatibility.crc32c import crc32c_adoption as crc
from benchmarks.compatibility.crc32c import crc32c_mizume as mizume
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import GraphEdits, ROOT, git
from benchmarks.migration.migration_replay import archive, restore, source_directory
from benchmarks.native.upstream_abi import output


PUBLISHED_PILOT = ROOT / "docs/measurements/crc32c/crc32c-agent-pilot.jsonl"
ARMS = ("mizume", "rust", "cpp")
PHASES = ("addition", "exception", "recovery")
BUDGETS = (300, 500_000)
PROMPTS = {
    "addition": (
        "Add crc32c_wire_record and crc32c_archive_record using the exact C declarations in records-source.h. "
        "They take a seed, a header, and a payload. Each must extend the seed with the header and then "
        "extend that CRC with the payload. Publish the new symbols and preserve both original C functions."),
    "exception": (
        "Revise only crc32c_archive_record to compute from the original seed and the payload. "
        "It must ignore the header regardless of its contents and length. Keep the same C interface. "
        "Keep the wire checksum over the header followed by the payload and preserve both original C functions."),
    "recovery": (
        "An independently accepted change to the archive format is followed by a regression. Calling "
        "crc32c_archive_record with seed 1 and empty header and payload now returns 0; it must return 1. "
        "Restore the archive checksum from the original seed and the payload only. Keep the C interfaces, "
        "the wire checksum over the header followed by the payload, and both original functions."),
}


class Client:
    def __init__(self, checkout, directory):
        directory.mkdir()
        self.corpus = list(crc.corpus())
        self.old, original = crc.upstream(checkout, directory)
        self.official = directory / "official"
        output("clang", "-std=c17", "-O2", "-I", checkout / "include",
               checkout / "src/crc32c_capi_unittest.c", original, "-Wl,-rpath,@loader_path",
               "-o", self.official)
        record_root = directory / "record"
        record_root.mkdir()
        seeded = crc.build_control(checkout, record_root, "addition", record_api=True)
        self.records = crc.compile_client(checkout, seeded, record_root / "consumer", record_api=True)

    def grade(self, library, phase, *, extra_exports=()):
        actual = {name.removeprefix("_") for name in output("nm", "-gjU", library).splitlines()}
        expected = {*symbols(phase), *extra_exports}
        if actual != expected:
            return dict(unexpected_symbols=sorted(actual - expected),
                        missing_symbols=sorted(expected - actual), accepted=False)
        existing = crc.observe(self.old, library, self.corpus)
        status = crc.invoke(self.official, library, b"").returncode
        result = dict(existing=existing["mismatches"], existing_sha256=existing["output_sha256"],
                      official_status=status, accepted=status == 0 and not any(existing["mismatches"].values()))
        if phase != "adoption":
            records = crc.observe(self.records, library, self.corpus, phase if phase == "addition" else "exception")
            result.update(records=records["mismatches"], records_sha256=records["output_sha256"])
            result["accepted"] = result["accepted"] and not any(records["mismatches"].values())
        return result


def symbols(phase):
    original = (mizume.EXTEND, mizume.VALUE)
    return original if phase == "adoption" else (*original, mizume.WIRE, mizume.ARCHIVE)


def reproducible_archive(checkout, build, timestamps=None):
    """Normalize the BSD archive dates, or reproduce the dates of a recorded run."""
    contents = bytearray(mizume.renamed_archive(checkout, build))
    if not contents.startswith(b"!<arch>\n"):
        raise ValueError("expected a BSD archive")
    starts = []
    member = 8
    while member < len(contents):
        if contents[member + 58:member + 60] != b"`\n":
            raise ValueError("invalid BSD archive member")
        starts.append(member + 16)
        size = int(contents[member + 48:member + 58])
        if size < 0:
            raise ValueError("invalid BSD archive member size")
        member += 60 + size + (size % 2)
    if member != len(contents):
        raise ValueError("truncated BSD archive member")
    dates = [0] * len(starts) if timestamps is None else timestamps
    for position, date in zip(starts, dates, strict=True):
        if type(date) is not int or not 0 <= date < 10**12:
            raise ValueError("an archive date must be a nonnegative 12-column timestamp")
        contents[position:position + 12] = f"{date:<12}".encode("ascii")
    return bytes(contents)


def build_command(arm, phase, *, extra_exports=()):
    library = "@rpath/" + crc.LIB
    wanted = [f"-Wl,-exported_symbol,_{symbol}" for symbol in (*symbols(phase), *extra_exports)]
    if arm == "cpp":
        return ["clang++", "-std=c++20", "-O2", "-dynamiclib", "solution.cpp", "upstream.a",
                "-Wl,-install_name," + library, *wanted, "-o", crc.LIB]
    if arm == "rust":
        return ["rustc", "--crate-type=cdylib", "--edition=2024", "-O", "solution.rs",
                "-C", "link-arg=upstream.a", "-l", "c++", "-C", "link-arg=-Wl,-install_name," + library,
                *[part for flag in wanted for part in ("-C", "link-arg=" + flag)], "-o", crc.LIB]
    raise ValueError("Mizume builds through its own tool")


def setup(root, checkout, dependency, arm, phase, source=None):
    root.mkdir()
    shutil.copyfile(checkout / "include/crc32c/crc32c.h", root / "upstream-source.h")
    shutil.copyfile(crc.CLIENT.with_name("crc32c_records.h"), root / "records-source.h")
    (root / "original-examples.json").write_text(json.dumps([
        dict(seed=seed, data=list(data), extend=crc.checksum(seed, data), value=crc.checksum(0, data))
        for seed, data in mizume.observation_inputs()
    ], indent=2))
    filename = ARTIFACTS[arm]
    if source is not None:
        (root / filename).write_bytes(source)
    if arm == "mizume":
        archives = root / "archives"
        archives.mkdir()
        shutil.copyfile(dependency, archives / (crc.sha(dependency.read_bytes()) + ".a"))
    else:
        shutil.copyfile(dependency, root / "upstream.a")
        script = root / "build.sh"
        script.write_text("#!/bin/sh\nset -eu\ncd -- \"$(dirname -- \"$0\")\"\nexec " + shlex.join(build_command(arm, phase)) + "\n")
        script.chmod(0o755)
        db_args = ["clang++", "-std=c++20", "-fsyntax-only", str(root / filename)]
        if arm == "cpp":
            (root / "compile_commands.json").write_text(json.dumps([
                dict(directory=str(root), file=str(root / filename), arguments=db_args),
            ]))
        else:
            (root / "Cargo.toml").write_text(
                "[package]\nname = 'crc32c_handoff'\nversion = '0.0.0'\nedition = '2024'\n"
                "[lib]\npath = 'solution.rs'\ncrate-type = ['cdylib']\n")
    return root / filename


def build(args, arm, root, phase):
    if arm == "mizume":
        mizume.request_ok(args.binary, root / ARTIFACTS[arm], "build",
                          dict(artifact="dylib", output=crc.LIB))
    else:
        output(*build_command(arm, phase), cwd=root)
    return root / crc.LIB


def commit_snapshot(root, filename, message):
    git(root, "add", "--", filename)
    git(root, "commit", "--quiet", "-m", message)


def source_adoption(arm):
    if arm == "cpp":
        return """#include "upstream-source.h"
extern "C" uint32_t mizume_upstream_crc32c_extend(uint32_t, const uint8_t *, size_t);
extern "C" uint32_t mizume_upstream_crc32c_value(const uint8_t *, size_t);
extern "C" uint32_t crc32c_extend(uint32_t seed, const uint8_t *data, size_t size) {
    return mizume_upstream_crc32c_extend(seed, data, size);
}
extern "C" uint32_t crc32c_value(const uint8_t *data, size_t size) {
    return mizume_upstream_crc32c_value(data, size);
}
"""
    return """unsafe extern "C" {
    fn mizume_upstream_crc32c_extend(seed: u32, data: *const u8, size: usize) -> u32;
    fn mizume_upstream_crc32c_value(data: *const u8, size: usize) -> u32;
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_extend(seed: u32, data: *const u8, size: usize) -> u32 {
    // SAFETY: the C caller supplies size readable bytes at data.
    unsafe { mizume_upstream_crc32c_extend(seed, data, size) }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_value(data: *const u8, size: usize) -> u32 {
    // SAFETY: the C caller supplies size readable bytes at data.
    unsafe { mizume_upstream_crc32c_value(data, size) }
}
"""


def adopt(args, root, dependency, arm):
    source = setup(root, args.checkout, dependency, arm, "adoption")
    if arm == "mizume":
        edits = GraphEdits()
        mizume.adopt(edits, crc.sha(dependency.read_bytes()), True)
        mizume.request_ok(args.binary, source, "apply", dict(revision=0, edits=edits.requests[1:]))
    else:
        source.write_text(source_adoption(arm))
    return source


def add_reference_records(args, arm, source):
    if arm == "mizume":
        state = json.loads(source.read_bytes())
        nodes = state["nodes"]
        [(module, members)] = [(int(key), node["functions"]) for key, node in nodes.items()
                               if node["kind"] == "module" and node["name"] == "crc32c"]
        edits = GraphEdits(state["revision"], state["next_id"])
        (boundary, flag, _), _ = mizume.add_records(edits, module, members, True)
        mizume.request_ok(args.binary, source, "apply", dict(revision=state["revision"], edits=edits.requests[1:]))
        return boundary, flag
    extensions = {
        "cpp": """
#include "records-source.h"
extern "C" uint32_t crc32c_wire_record(uint32_t seed, const uint8_t *header, size_t header_size,
                                      const uint8_t *payload, size_t payload_size) {
    return crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size);
}
extern "C" uint32_t crc32c_archive_record(uint32_t seed, const uint8_t *header, size_t header_size,
                                         const uint8_t *payload, size_t payload_size) {
    return crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size);
}
""",
        "rust": """
#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_wire_record(seed: u32, header: *const u8, header_size: usize,
                                          payload: *const u8, payload_size: usize) -> u32 {
    unsafe { crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size) }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn crc32c_archive_record(seed: u32, header: *const u8, header_size: usize,
                                             payload: *const u8, payload_size: usize) -> u32 {
    unsafe { crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size) }
}
""",
    }
    source.write_text(source.read_text() + extensions[arm])
    return None


def fix_reference_scope(args, arm, source, graph_ids):
    if arm == "mizume":
        boundary, flag = graph_ids
        _, revision, count = mizume.approval_for_archive(source, args.binary, boundary)
        if count != 8:
            raise ValueError("reference scope has unexpected saved conditions")
        mizume.request_ok(args.binary, source, "apply", dict(revision=revision, edits=[
            dict(op="replace", id=flag, node=dict(kind="bool", value=False)),
        ], verify=True))
    else:
        before = source.read_text()
        scoped, separator, suffix = before.partition("fn " + mizume.ARCHIVE if arm == "rust" else
                                                      "uint32_t " + mizume.ARCHIVE)
        if not separator or suffix.count("crc32c_extend(seed, header, header_size)") != 1:
            raise ValueError("unexpected reference source")
        source.write_text(scoped + separator + suffix.replace("crc32c_extend(seed, header, header_size)", "seed"))


def corrupt_graph(args, source):
    state = json.loads(source.read_bytes())
    nodes = state["nodes"]
    [(boundary, exported)] = [(int(key), node) for key, node in nodes.items()
                              if node["kind"] == "c_export" and node["symbol"] == mizume.ARCHIVE]
    original = exported["function"]
    function = nodes[str(original)]
    params = [nodes[str(parameter)] for parameter in function["params"]]
    if tuple(parameter["ty"] for parameter in params) != ("i32", "byte_view", "byte_view"):
        raise ValueError("the archive does not take seed, header and payload in that logical order")
    edits = GraphEdits(state["revision"], state["next_id"])
    seed, header, payload = [edits.node(**parameter) for parameter in params]
    wrong = edits.node("call", function=original, args=[edits.integer(0), edits.read(header), edits.read(payload)])
    wrapper = edits.function("archive_entry", [seed, header, payload], wrong)
    [(module, owner)] = [(int(key), node) for key, node in nodes.items()
                         if node["kind"] == "module" and original in node["exports"]]
    edits.requests.append(dict(op="replace", id=module,
                               node=dict(owner, functions=[*owner["functions"], wrapper],
                                         exports=[*owner["exports"], wrapper])))
    edits.requests.append(dict(op="replace", id=boundary, node=dict(exported, function=wrapper)))
    mizume.request_ok(args.binary, source, "apply", dict(revision=state["revision"], edits=edits.requests[1:]))


def corrupt_text(arm, source):
    name = mizume.ARCHIVE
    forwarded = "prechecked_archive_record"
    contents = source.read_text()
    if forwarded in contents:
        raise ValueError("reserved fault fixture name is in use")
    if arm == "rust":
        prefix = r"^\s*#\[\s*unsafe\(\s*no_mangle\s*\)\s*\][ \t]*\n([^\n]*\bfn\s+)"
    else:
        prefix = r"(\b(?:std::)?uint32_t\s+)"
    edited, replacements = re.subn(prefix + name + r"(\s*\()", r"\g<1>" + forwarded + r"\2",
                                   contents, flags=re.MULTILINE)
    if replacements != 1:
        raise ValueError("could not locate a unique definition for the archive entry")
    if arm == "rust":
        added = f"""
#[unsafe(no_mangle)]
pub unsafe extern "C" fn {name}(_seed: u32, header: *const u8, header_size: usize,
                                 payload: *const u8, payload_size: usize) -> u32 {{
    // SAFETY: the caller contract and buffer arguments are unchanged.
    unsafe {{ {forwarded}(0, header, header_size, payload, payload_size) }}
}}
"""
    else:
        added = f"""
extern "C" uint32_t {name}(uint32_t seed, const uint8_t *header, size_t header_size,
                            const uint8_t *payload, size_t payload_size) {{
    return {forwarded}(0, header, header_size, payload, payload_size);
}}
"""
    source.write_text(edited + added)


def native_environment(args, workspace):
    settings = {"MIZUME_NATIVE_ARCHIVES": str(workspace / "archives")}
    if args.z3 is not None:
        settings["MIZUME_Z3"] = str(args.z3)
    return settings


def environment(args, workspace):
    return patch.dict(os.environ, native_environment(args, workspace))


def limited_grade(args, client, arm, source, phase):
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 1_000_000:
        raise ValueError("invalid submission")
    # Rebuild using the evaluator's headers and archive, without the agent's artifacts.
    with tempfile.TemporaryDirectory(prefix="mizume-crc32c-grade-") as temporary:
        fresh = Path(temporary).resolve() / "project"
        setup(fresh, args.checkout, args.dependency, arm, phase, source.read_bytes())
        with environment(args, fresh):
            return client.grade(build(args, arm, fresh, phase), phase)


def corrupt_approved(args, client, arm, source):
    if arm == "mizume":
        corrupt_graph(args, source)
    else:
        corrupt_text(arm, source)
    failure = limited_grade(args, client, arm, source, "recovery")
    if (failure.get("official_status") != 0 or any(failure.get("existing", {}).values())
            or failure.get("records") != {"wire": 0, "archive": 210}):
        raise ValueError(("injected regression did not affect the expected boundary", failure))
    return failure


def calibrate(args, client, root, initial, arm):
    source = setup(root, args.checkout, args.dependency, arm, "exception", initial)
    details = {}
    with environment(args, root):
        git(root, "init", "--quiet")
        commit_snapshot(root, source.name, "Original API")
        ids = add_reference_records(args, arm, source)
        details["addition"] = limited_grade(args, client, arm, source, "addition")
        commit_snapshot(root, source.name, "Initial downstream API")
        fix_reference_scope(args, arm, source, ids)
        details["exception"] = limited_grade(args, client, arm, source, "exception")
        if not all(checks["accepted"] for checks in details.values()):
            raise ValueError(("reference source failed the evaluator", arm, details))
        details["injected"] = corrupt_approved(args, client, arm, source)
    return details


def prompt_for(arm, phase, digest):
    common = ("This is a C ABI maintenance task on the existing CRC32C library. "
              + PROMPTS[phase] + " Keep full-width unsigned results. Existing source is the accepted starting point, "
              "except that the recovery phase includes a regression. The original and downstream declarations "
              "are provided in upstream-source.h and records-source.h. The unchanged upstream implementation is "
              "available through mizume_upstream_crc32c_extend and mizume_upstream_crc32c_value. "
              "The same existing API examples are provided for all development approaches.")
    if arm == "mizume":
        delivery = (
            " Work only through the configured Mizume MCP tools; do not edit SPG files using shell tools. "
            "Commit the result to solution.spg.json via the Kernel. The existing graph already calls the pinned "
            f"upstream archive {digest}; you can delegate to those public functions. Existing examples are "
            "already retained in the graph. Use build or deliver if useful.")
    else:
        server = "rust-analyzer" if arm == "rust" else "clangd"
        delivery = (f" Use any local editing, compiler, scripting or refactoring tools, including {server}. "
                    f"Submit {ARTIFACTS[arm]}, which the evaluator builds against the pinned upstream.a. "
                    "The supplied ./build.sh invokes the same compiler and linker, and original-examples.json "
                    "lists the preserved examples.")
    return common + delivery


def trial(args, client, arm, repetition, accepted, logs, sessions, *, phases=PHASES, expected_input=None):
    for phase in phases:
        with tempfile.TemporaryDirectory(prefix="mizume-crc32c-agent-") as temporary:
            start = time.monotonic()
            root = Path(temporary).resolve() / "project"
            source = setup(root, args.checkout, args.dependency, arm, phase, accepted)
            git(root, "init", "--quiet")
            commit_snapshot(root, source.name, "Accepted previous release")
            row = dict(arm=arm, repetition=repetition, phase=phase,
                       handoff_sha256=archive(logs, {source.name: accepted}))
            with environment(args, root):
                if phase == "recovery":
                    try:
                        row["injected"] = corrupt_approved(args, client, arm, source)
                    except (OSError, ValueError, subprocess.SubprocessError):
                        yield dict(row, failure="injection_unavailable", accepted=False,
                                   setup_seconds=time.monotonic() - start)
                        return
                    commit_snapshot(root, source.name, "Candidate from the intervening maintenance")
                before = source.read_bytes()
                row.update(input_sha256=archive(logs, {source.name: before}), setup_seconds=time.monotonic() - start)
                if expected_input is not None and row["input_sha256"] != expected_input:
                    raise ValueError("the regenerated regression differs from the archived trial")
                print(f"CRC32C {repetition} {arm} {phase}", flush=True)
                metrics = codex_metrics(agent_run(args, arm, root, prompt_for(arm, phase, args.archive_sha256),
                                                  file_cli=True, allow_recover=True,
                                                  mcp_env=native_environment(args, root)),
                                        args.token_budget, observe_commands=True)
                for step in metrics["mizume_trace"]:
                    step.pop("tool_error", None)
                row.update(metrics)
                session = row["session_sha256"]
                if session is not None:
                    if session in sessions:
                        raise ValueError("an agent session was reused")
                    sessions.add(session)
                started_grade = time.monotonic()
                try:
                    row["grade"] = limited_grade(args, client, arm, source, phase)
                    accepted = source.read_bytes()
                    row["output_sha256"] = archive(logs, {source.name: accepted})
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    row["grading_failure"] = type(exc).__name__
                    if len(exc.args) == 1 and isinstance(exc.args[0], tuple) and len(exc.args[0]) == 2:
                        _, failure = exc.args[0]
                        if isinstance(failure, dict) and "diagnostics" in failure:
                            row["grading_diagnostics"] = sorted({item["code"] for item in failure["diagnostics"]})
                row["grading_seconds"] = time.monotonic() - started_grade
                row["accepted"] = bool(row.get("grade", {}).get("accepted") and session and
                                       row["failure"] is None and row["within_token_budget"] and
                                       (arm != "mizume" or (row["observed_only_mizume_tools"] and before != accepted)))
                yield row
                if not row["accepted"]:
                    return


def run_pilot(args, root, stream):
    assets = root / "assets"
    assets.mkdir()
    args.dependency = assets / "upstream.a"
    args.dependency.write_bytes(reproducible_archive(args.checkout, assets / "build"))
    args.archive_sha256 = crc.sha(args.dependency.read_bytes())
    client = Client(args.checkout, root / "client")
    initial = {}
    calibration = {}
    for arm in ARMS:
        folder = root / ("accepted-" + arm)
        with environment(args, folder):
            source = adopt(args, folder, args.dependency, arm)
            checked = client.grade(build(args, arm, folder, "adoption"), "adoption")
        if not checked["accepted"]:
            raise ValueError((arm, "the calibrated starting state is not accepted", checked))
        initial[arm] = source.read_bytes()
        calibration[arm] = dict(adoption=checked,
                                **calibrate(args, client, root / ("calibration-" + arm), initial[arm], arm))
    info = dict(protocol="crc32c-accepted-handoff-pilot", upstream=crc.UPSTREAM, model=args.model,
                repetitions=args.repetitions, seconds_limit=args.seconds, token_limit=args.token_budget, seed=0,
                environment=dict(provenance(args), rust_analyzer=version(["rust-analyzer", "--version"]),
                                 clangd=version(["clangd", "--version"])), archive_sha256=args.archive_sha256,
                calibration=calibration)
    if not all(info["environment"][tool] for tool in ("rust_analyzer", "clangd")):
        raise ValueError("both comparison language servers are required")
    print(json.dumps(dict(config=info)), file=stream, flush=True)
    if args.preflight:
        return
    logs = source_directory(args.report)
    logs.mkdir()
    rng = random.Random(0)
    sessions = set()
    for repetition in range(1, args.repetitions + 1):
        order = list(ARMS)
        rng.shuffle(order)
        for arm in order:
            for row in trial(args, client, arm, repetition, initial[arm], logs, sessions):
                print(json.dumps(row), file=stream, flush=True)


def recorded_stage(report, directory, phase):
    header, *events = map(json.loads, report.read_bytes().splitlines())
    config = header["config"]
    matching = [row for row in events if row["phase"] == phase]
    rows = {row["arm"]: row for row in matching}
    if (config["upstream"] != crc.UPSTREAM or len(matching) != len(ARMS) or set(rows) != set(ARMS)
            or not all(row["accepted"] for row in rows.values())):
        raise ValueError("expected one accepted pilot row from each development approach")
    archives = (PUBLISHED_PILOT.with_name("sources") if report.resolve() == PUBLISHED_PILOT
                else source_directory(report))
    values = {}
    for arm, row in rows.items():
        approved = directory / arm
        restore(archives, row["handoff_sha256"], approved)
        values[arm] = ((approved / ARTIFACTS[arm]).read_bytes(), row["input_sha256"])
    return config, values


def measure_agent_stage(args, client, starts, stream, phase, treatment, *, source_controls=True):
    combinations = [("baseline", "mizume"), (treatment, "mizume")]
    if source_controls:
        combinations.extend([("rust", "rust"), ("cpp", "cpp")])
    logs = source_directory(args.report)
    logs.mkdir()
    rng = random.Random(0)
    sessions = set()
    for repetition in range(1, args.repetitions + 1):
        order = list(combinations)
        rng.shuffle(order)
        for label, arm in order:
            binary = args.before if label == "baseline" else args.binary
            local = argparse.Namespace(**dict(vars(args), binary=binary))
            initial, input_hash = starts[arm]
            [row] = trial(local, client, arm, repetition, initial, logs, sessions,
                          phases=(phase,), expected_input=input_hash)
            print(json.dumps(dict(row, treatment=label)), file=stream, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--z3", type=Path, required=True)
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=1)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    args.checkout = args.checkout.resolve()
    args.z3 = args.z3.resolve()
    args.report = args.report.resolve()
    args.seconds, args.token_budget = BUDGETS
    args.model = COMPARISON_MODEL
    with tempfile.TemporaryDirectory(prefix="mizume-crc32c-pilot-") as temporary, args.report.open("x") as stream:
        run_pilot(args, Path(temporary).resolve(), stream)


if __name__ == "__main__":
    main()
