"""One four-condition pilot on a production XXH32 ABI and a downstream change sequence."""
import argparse
import json
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import time

from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import GraphEdits, ROOT, call, run, run_python_module, submit
from benchmarks.native.byte_boundary import DRIVER, SIZES, loaded_library, schedule
from benchmarks.agents.compare import agent_run, codex_metrics, provenance, version
from benchmarks.migration.migration_replay import archive, restore, write_sources
from benchmarks.native.native_process import measured
from benchmarks.native.upstream_abi import output
from benchmarks.compatibility.xxhash.xxhash_contracts import example_edits, fixture_bytes, reference_data
from benchmarks.compatibility.xxhash.xxhash_handoff import reference_commit
from benchmarks.compatibility.xxhash.xxhash_handoff_grade import change_word_read, changed_words, native_signatures, upstream_client
from benchmarks.compatibility.xxhash.xxhash_history import check_consumers, edit_graph, inject_graph_fault
from benchmarks.compatibility.xxhash.xxhash_history_controls import CPP_WRAPPER, RUST_WRAPPER, build, inject_control_fault, prepare, saved_examples
from benchmarks.compatibility.xxhash.xxhash_migration import LIB, UPSTREAM, core, sha
from benchmarks.compatibility.xxhash.xxhash_trials import files, observations, prove_mcp, safe_error


INTEGRATED_REPORTS = {
    arm: ROOT / f"docs/measurements/integrated-maintenance-{arm}.jsonl"
    for arm in ("codex", "cpp", "rust")
}
PUBLISHED_SOURCES = ROOT / "docs/measurements/xxhash/maintenance/sources"


PHASES = ("add", "record", "recovery")
PROMPTS = {
    "add": "Publish a new C API XXH32_unseeded(const void *data, size_t length) -> uint32_t, "
           "using the existing XXH32 result with seed 0 for every input.",
    "record": "Publish an independent C API XXH32_record(const void *data, size_t length) -> uint32_t. "
              "Use the existing XXH32 result with seed 1. Keep XXH32_unseeded using seed 0.",
    "recovery": "A regression now changes seeded results for some inputs of at least 16 bytes. "
                "Restore the seeded results. Keep both new APIs and their different defaults. "
                "The previous passing reference predates XXH32_record.",
}


def save_examples(project, binary, oracle, phase, target=None):
    symbols = {"add": ("XXH32_unseeded", 0), "record": ("XXH32_record", 1)}
    symbol, seed = symbols[phase]
    # Fixed public examples. The independent caller varies length and alignment.
    cases = [(length, offset) for length, offset in ((1, 1), (17, 3))]
    rows = [{"symbol": symbol, "bytes": fixture_bytes(n, o), "expected": oracle[n, o, seed]}
            for n, o in cases]
    if binary:
        graph = project / "solution.spg.json"
        state = json.loads(graph.read_bytes())
        e = GraphEdits(state["revision"], state["next_id"])
        for row in rows:
            e.node("requirement", statement=f"{symbol} uses seed {seed}", retained=True,
                   targets=[target], inputs=[row["bytes"]], expected_result=row["expected"])
        edit_graph(binary, graph, e.requests[1:])
    else:
        path = project / "examples.json"
        examples = json.loads(path.read_bytes())
        path.write_text(json.dumps([*examples, *[{**row, "expected": row["expected"] % (1 << 32)}
                                                for row in rows]], indent=2) + "\n")


def starting_state(arm, project, args, oracle):
    if arm == "mizume":
        project.mkdir()
        core(project, args.binary, "migrated", direct=True, word_read=True)
        (project / LIB).unlink()
        graph = (project / "mix.spg.json").rename(project / "solution.spg.json")
        _, rotation, edits = example_edits(graph, oracle)
        edit_graph(args.binary, graph, edits)
        return graph, rotation
    source, rotation = prepare(arm, project, args.checkout, args.crate)
    if arm == "cpp":
        (project / "unseeded.cpp").touch()
        commands = [{"file": unit, "directory": str(project),
                     "arguments": ["clang++", "-x", "c++", "-std=c++17", "-O2", "-c", unit]}
                    for unit in ("xxhash.c", "unseeded.cpp")]
        (project / "compile_commands.json").write_text(json.dumps(commands) + "\n")
    (project / "examples.json").write_text(json.dumps(saved_examples(oracle, False), indent=2) + "\n")
    shutil.copyfile(ROOT / "benchmarks/compatibility/xxhash/xxhash_examples.py", project / "check.py")
    return source, rotation


def build_library(arm, project, directory, binary):
    directory.mkdir()
    library = directory / LIB
    if arm == "mizume":
        submit(binary, project / "solution.spg.json",
               [{"op": "compile", "artifact": "dylib", "output": str(library)}])
    else:
        build(arm, project, directory)
    return library


def probe(library, client, stage, word_probe=False):
    import ctypes

    raw = bytes(fixture_bytes(1048576 + 3, 0))
    oracle = changed_words(client.parent / LIB, raw) if word_probe else reference_data()[0]
    data = ctypes.create_string_buffer(raw)
    legacy = check_consumers(library.parent, client, oracle, data, stage == "fault", False)
    lib = ctypes.CDLL(str(library))
    wrappers = [("XXH32_unseeded", 0)] if stage != "start" else []
    if stage in ("record", "fault", "recovery"):
        wrappers.append(("XXH32_record", 1))
    results = {}
    for symbol, seed in wrappers:
        function = getattr(lib, symbol)
        function.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
        function.restype = ctypes.c_uint32
        cases = {(n, o): expected % (1 << 32)
                 for (n, o, s), expected in oracle.items() if s == seed}
        failures = []
        for (n, o), expected in cases.items():
            if function(ctypes.byref(data, o), n) != expected:
                failures.append(n)
        if any(n < 16 for n in failures) or bool(failures) != (stage == "fault"):
            raise ValueError("downstream_consumer_failed")
        results[symbol] = {"inputs": len(cases), "mismatches": len(failures)}
    return {**legacy, **results}


def audit(project, arm, phase, binary, client, before):
    """Use the archived source and build in a fresh directory. No agent-produced binary is trusted."""
    with tempfile.TemporaryDirectory() as temp:
        library = build_library(arm, project, Path(temp) / "native", binary)
        code, stdout, _, _ = run_python_module(__spec__.name, ["--probe", library, client, phase], project, 30)
        if code != 0:
            raise ValueError("independent_native_check_failed")
        checks = json.loads(stdout)
        if arm == "mizume":
            old = json.loads(before["solution.spg.json"])
            new = json.loads((project / "solution.spg.json").read_bytes())
            protected = {i: n for i, n in old["nodes"].items() if n["kind"] in ("c_export", "requirement")}
            if any(new["nodes"].get(i) != node for i, node in protected.items()):
                raise ValueError("changed_requirement_or_c_export")
            env = {n["symbol"]: n["function"] for n in new["nodes"].values() if n["kind"] == "c_export"}
            if env.keys() != (checks.keys() - {"original"}) | {"XXH32"}:
                raise ValueError("public_symbol_set_changed")
            response, report = call(binary, project / "solution.spg.json", "verify", {})
            rows = report.get("function_checks", [])
            if response["isError"] or not rows or any(not row["passed"] for row in rows) != (phase == "fault"):
                raise ValueError("saved_example_verdict_mismatch")
        else:
            if any((project / n).read_bytes() != before[n] for n in ("check.py", "examples.json")):
                raise ValueError("changed_supplied_checks")
            code, stdout, _, _ = run([sys.executable, "check.py", library], project, 20)
            rows = json.loads(stdout)
            if code != int(phase == "fault") or not rows:
                raise ValueError("saved_example_verdict_mismatch")
            if phase in ("add", "record", "recovery"):
                signatures = {"XXH32":["ptr","i64","i32"], "XXH32_unseeded":["ptr","i64"]}
                if phase != "add":
                    signatures["XXH32_record"] = ["ptr","i64"]
                checks["native_signatures"] = native_signatures(arm, project, library.parent, signatures)
        checks["saved_examples"] = len(rows)
        if phase != "fault":
            modified = Path(temp) / "word_sources"
            write_sources(modified, files(project))
            change_word_read(arm, modified, binary)
            word_library = build_library(arm, modified, Path(temp) / "word_native", binary)
            code, stdout, _, _ = run_python_module(
                __spec__.name, ["--probe", word_library, client, phase, "word"], project, 30)
            if code != 0:
                raise ValueError("word_probe_consumer_failed")
            checks["word_read_probe"] = json.loads(stdout)
        return checks


def deliver(arm, phase, args):
    if arm == "mizume":
        history = " The passing reference is passing.spg.json, available to the verification tool." if phase == "recovery" else ""
        return ("Commit using the configured Mizume MCP tools. Preserve supplied requirements and validate "
                "your change against them." + history)
    server = args.rust_analyzer if arm == "rust" else args.clangd
    command = ("cargo build --offline --locked --release && python3 check.py target/release/libxxhash_api.dylib"
               if arm == "rust" else "clang++ -x c++ -std=c++17 -O2 -dynamiclib xxhash.c unseeded.cpp "
                                     "-o check.dylib && python3 check.py check.dylib")
    history = " Git HEAD is the earlier passing reference." if phase == "recovery" else ""
    layout = "Place C++ wrapper definitions in unseeded.cpp. " if arm == "cpp" else ""
    return ("Use local editors, Git, batch changes, compilers, and saved examples. "
            f"{layout}Keep the supplied examples.json and check.py unchanged. Run {command}. "
            f"Language server: {server}. The optional lsp_query.py supports reference queries." + history)


def reference_step(args, arm, phase, project, source, rotation, integrated):
    if phase == "recovery":
        if arm == "mizume":
            ref = json.loads((project / "passing.spg.json").read_bytes())
            if integrated:
                envelope, preview = call(args.binary, source, "verify",
                                         {"reference":"passing.spg.json","summary":True})
                if (envelope["isError"] or preview["snapshot_repair"]["node"] != rotation
                        or not preview["failed"]):
                    raise ValueError("failed reference repair preview")
                receipt, _ = call(args.binary, source, "apply", preview["suggested_call"]["arguments"])
                if receipt["isError"]:
                    raise ValueError("preview edit refused")
            else:
                edit_graph(args.binary, source, [{"op":"replace","id":rotation,"node":ref["nodes"][str(rotation)]}])
        else:
            output("git", "restore", "--", source.relative_to(project), cwd=project)
        return
    symbol, bound = ("XXH32_unseeded", 0) if phase == "add" else ("XXH32_record", 1)
    if arm == "mizume":
        if integrated:
            edit_graph(args.binary, source, [{"op":"bind_c_argument","symbol":"XXH32","variant":symbol,
                                                "argument":1,"value":bound}])
            return
        snapshot = json.loads(source.read_bytes())
        function, = [n["function"] for n in snapshot["nodes"].values() if n.get("symbol") == "XXH32"]
        module, = [(int(i), n) for i, n in snapshot["nodes"].items()
                   if n["kind"] == "module" and function in n["exports"]]
        mid, old = module
        e = GraphEdits(snapshot["revision"], snapshot["next_id"])
        data = e.node("parameter", name="data", ty="byte_view")
        wrapper = e.function(symbol, [data], e.node("call", function=function, args=[e.read(data), e.integer(bound)]))
        e.node("c_export", symbol=symbol, function=wrapper, signature={"params":["const_bytes"],"returns":"u32"})
        edit_graph(args.binary, source, [*e.requests[1:], {"op":"replace","id":mid,"node":{
            **old,"functions":[*old["functions"],wrapper],"exports":[*old["exports"],wrapper]}}])
    elif arm == "rust":
        path = project / "src/lib.rs"
        with path.open("a") as out:
            out.write(RUST_WRAPPER.replace("XXH32_unseeded", symbol).replace(", 0)", f", {bound})"))
    else:
        path = project / "unseeded.cpp"
        with path.open("a") as out:
            out.write(CPP_WRAPPER.replace("XXH32_unseeded", symbol).replace(", 0)", f", {bound})"))


def series(args, condition, project, client, oracle, report):
    arm = condition if condition in ("rust", "cpp") else "mizume"
    args.binary = args.baseline if condition == "baseline" else args.integrated
    start = time.monotonic()
    source, rotation = starting_state(arm, project, args, oracle)
    if arm != "mizume":
        shutil.copyfile(ROOT / "benchmarks/agents/lsp_query.py", project / "lsp_query.py")
    initial_files = files(project)
    checks = audit(project, arm, "start", args.binary, client, initial_files)
    print(json.dumps({"condition": condition, "phase": "setup", "checks": checks,
                      "seconds": time.monotonic() - start,
                      "input_sha256": archive(args.sources, initial_files)}), file=report, flush=True)
    accepted = initial_files
    for phase in PHASES:
        start = time.monotonic()
        fault_checks = None
        if phase == "recovery":
            try:
                if arm == "mizume":
                    inject_graph_fault(args.binary, source, rotation)
                else:
                    inject_control_fault(source, rotation)
                fault_checks = audit(project, arm, "fault", args.binary, client, accepted)
            except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
                if args.preflight:
                    raise
                print(json.dumps({"condition": condition, "phase": phase, "passed": False,
                                  "failure": "fault_injection_failed", "detail": safe_error(exc)}),
                      file=report, flush=True)
                return None
        before = files(project, accepted)
        row = {"condition": condition, "phase": phase, "fault_checks": fault_checks,
               "input_sha256": archive(args.sources, before), "setup_seconds": time.monotonic() - start}
        print(f"pilot {condition} {phase}", flush=True)
        prompt = (PROMPTS[phase] + " Keep the existing seeded public API, all other public behavior, and the "
                  "four-byte little-endian read path. Work only in this workspace. " + deliver(arm, phase, args))
        edits = []
        if args.preflight:
            reference_step(args, arm, phase, project, source, rotation, condition == "integrated")
            row["mizume_trace"] = []
        else:
            result = agent_run(args, arm, project, prompt)
            row.update(codex_metrics(result, args.token_budget, observe_commands=True))
            edits, _ = observations(result[1])
        for step in row["mizume_trace"]:
            step.pop("tool_error", None)
        row["passed"] = False
        grading = time.monotonic()
        try:
            after = files(project, before)
            row["output_sha256"] = archive(args.sources, after)
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                if arm == "mizume" and not args.preflight:
                    row["kernel_replay"] = prove_mcp(before, after, edits, args.binary, root / "replay")
                    row["edits_sha256"] = archive(args.sources, {"edits.json": json.dumps(edits).encode()})
                    row["successful_apply_ops"] = [[e.get("op") for e in a["edits"]] for a in edits]
                submitted = root / "submitted"
                restore(args.sources, row["output_sha256"], submitted)
                row["checks"] = audit(submitted, arm, phase, args.binary, client, before)
            row["passed"] = args.preflight or bool(row["session_sha256"] and row["failure"] is None and row["within_token_budget"])
        except (ValueError, OSError, subprocess.SubprocessError, KeyError) as exc:
            if args.preflight:
                raise
            row["grading_failure"] = safe_error(exc)
        row["grading_seconds"] = time.monotonic() - grading
        print(json.dumps(row), file=report, flush=True)
        if not row["passed"]:
            return None

        accepted = after
        if phase != "recovery":
            start = time.monotonic()
            target = None
            if arm == "mizume":
                symbol = {"add": "XXH32_unseeded", "record": "XXH32_record"}[phase]
                snapshot = json.loads(source.read_bytes())
                target, = [n["function"] for n in snapshot["nodes"].values()
                           if n["kind"] == "c_export" and n["symbol"] == symbol]
            save_examples(project, args.binary if arm == "mizume" else None, oracle, phase, target)
            if phase == "add":
                if arm == "mizume":
                    reference = project / "passing.spg.json"
                    shutil.copy2(source, reference)
                    accepted[reference.name] = reference.read_bytes()
                else:
                    reference_commit(project, sorted(accepted))
            accepted = files(project, accepted)
            print(json.dumps({"condition": condition, "phase": phase + "_handoff",
                              "seconds": time.monotonic() - start,
                              "output_sha256": archive(args.sources, accepted)}), file=report, flush=True)
    return arm, project, args.binary


def timing(args, results, report):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        upstream = root / "upstream"
        upstream.mkdir()
        lib = upstream / LIB
        driver = upstream / "driver"
        output("clang", "-std=c17", "-O2", "-dynamiclib", args.checkout / "xxhash.c",
               f"-Wl,-install_name,@rpath/{LIB}", "-o", lib)
        output("clang", "-std=c17", "-O2", "-I", args.checkout, DRIVER, lib,
               "-Wl,-rpath,@loader_path", "-o", driver)
        expected = {n: int(output(driver, "reference", str(n), str(count)).split()[0])
                    for n, count in SIZES.items()}
        drivers = {}
        for name, (arm, project, binary) in results.items():
            library = build_library(arm, project, root / name, binary)
            exe = Path(shutil.copy2(driver, library.parent / "driver"))
            loaded_library(exe, library)
            drivers[name] = exe
        with tempfile.TemporaryFile(mode="w+") as capture:
            for lap, n, name in schedule(drivers):
                capture.seek(0)
                capture.truncate()
                code, metrics = measured([drivers[name], "reference", str(n), str(SIZES[n])], stdout=capture)
                capture.seek(0)
                if code != 0:
                    raise ValueError("native_timing_failed")
                value, elapsed = map(int, capture.read().split())
                if value != expected[n]:
                    raise ValueError("native_timing_result_differs")
                print(json.dumps({"condition": name, "phase": "timing", "lap": lap, "bytes": n,
                                  "hash": value, "loop_ns": elapsed, **metrics}), file=report, flush=True)


def retime(args, root, client, report):
    results = {}
    for path in args.retime:
        config, *rows = map(json.loads, path.read_bytes().splitlines())
        config = config["config"]
        sources = (PUBLISHED_SOURCES if path.resolve() in INTEGRATED_REPORTS.values()
                   else path.with_suffix(".sources"))
        if (config["preflight"] or config["upstream"] != UPSTREAM
                or config["baseline_sha256"] != sha(args.baseline)
                or config["environment"]["mizume_sha256"] != sha(args.integrated)):
            raise ValueError("report must name the same pilot binaries and upstream")
        for row in rows:
            if row["phase"] != "recovery" or not row["passed"]:
                continue
            condition = row["condition"]
            if condition in results:
                raise ValueError("ambiguous final submission for " + condition)
            arm = condition if condition in ("rust", "cpp") else "mizume"
            binary = args.baseline if condition == "baseline" else args.integrated
            project = root / condition
            before = root / (condition + "-before")
            restore(sources, row["input_sha256"], before)
            restore(sources, row["output_sha256"], project)
            checks = audit(project, arm, "recovery", binary, client, files(before))
            if checks != row["checks"]:
                raise ValueError("archived submission differs from the original grading")
            print(json.dumps({"condition": condition, "phase": "regrade", "checks": checks,
                              "output_sha256": row["output_sha256"]}), file=report, flush=True)
            results[condition] = (arm, project, binary)
    if not results:
        raise ValueError("no accepted final submissions")
    timing(args, dict(sorted(results.items())), report)


def main():
    if len(sys.argv) in (5, 6) and sys.argv[1] == "--probe":
        print(json.dumps(probe(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], len(sys.argv) == 6)))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    for name in ("checkout", "crate", "baseline", "integrated"):
        parser.add_argument("--" + name, type=lambda path: Path(path).resolve(), required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--condition", choices=("baseline", "integrated", "rust", "cpp"),
                      help="run one specified condition with the same phase budgets")
    mode.add_argument("--retime", nargs="+", type=Path, metavar="REPORT",
                      help="independently regrade and time accepted, archived final submissions together")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--rust-analyzer", default="rust-analyzer")
    parser.add_argument("--clangd", default="clangd")
    args = parser.parse_args()
    args.model, args.seconds, args.token_budget = COMPARISON_MODEL, 180, 350_000
    args.binary = args.integrated
    if output("git", "rev-parse", "HEAD", cwd=args.checkout) != UPSTREAM:
        raise ValueError("expected the pinned xxHash checkout")
    if output("git", "status", "--porcelain", cwd=args.checkout):
        raise ValueError("expected a clean xxHash checkout")
    tools = {name: version([getattr(args, name), "--version"]) for name in ("rust_analyzer", "clangd")}
    if not all(tools.values()):
        raise ValueError("both language servers must be available")
    args.sources = args.output.with_suffix(".sources")
    if not args.retime:
        args.sources.mkdir()
    oracle = reference_data()[0]
    order = ["baseline", "integrated", "rust", "cpp"]
    random.Random(0).shuffle(order)
    if args.condition:
        order = [args.condition]
    with args.output.open("x") as report, tempfile.TemporaryDirectory(prefix="mizume-maintenance-") as temp:
        root = Path(temp)
        upstream = root / "upstream"
        upstream.mkdir()
        client = upstream_client(args.checkout, upstream)
        print(json.dumps({"config": {"order": order, "model": args.model, "seconds_per_phase": args.seconds,
              "token_budget_per_phase": args.token_budget, "upstream": UPSTREAM, "crate_sha256": sha(args.crate),
              "baseline_sha256": sha(args.baseline), "preflight": args.preflight, "approach": "four-arm, one trajectory each",
              "retime_reports": [sha(path) for path in args.retime or ()],
              "time_margin": 1.10, "rss_margin": 1.25, "material_improvement": 0.70,
              "environment": {**provenance(args), **tools}}}), file=report, flush=True)
        if args.retime:
            retime(args, root, client, report)
            return
        results = {}
        for condition in order:
            result = series(args, condition, root / condition, client, oracle, report)
            if result:
                results[condition] = result
        if results and not args.preflight:
            timing(args, results, report)


if __name__ == "__main__":
    main()
