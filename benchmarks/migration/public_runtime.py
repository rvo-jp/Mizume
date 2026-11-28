"""Measure the native clients of accepted public API recovery submissions."""

import argparse
import hashlib
import json
import math
import random
import statistics
import tempfile
from pathlib import Path

from benchmarks.migration.api_migration import ARTIFACTS
from benchmarks.support import GraphEdits, ROOT, inspect_solution, run, submit
from benchmarks.agents.compare import provenance
from benchmarks.migration.migration_replay import restore, source_directory
from benchmarks.migration.migration_report import is_digest, summarize
from benchmarks.native.native_process import measured
from benchmarks.migration.public_migration import ADJUSTABLE, LEGACY, cpp_library_units, function, wrap

CALLERS = 200
ROUNDS = 131_072
SEED = 17


def rounds_for(callers):
    if callers not in (2, 32, 200):
        raise ValueError("unregistered caller count")
    return ROUNDS * (CALLERS + 2) // (callers + 2)


def targets(callers):
    yield "rates", LEGACY
    yield "rates", ADJUSTABLE
    for i in range(callers):
        yield "routes", f"route_{i:04d}"


def expected(seed, rounds, callers):
    increments = (3, -7, *range(3, callers + 3))
    v = seed
    for _ in range(rounds):
        for increment in increments:
            v = (v * (2 * v + 1) + increment) & 0xffffffff
    return wrap(v)


def graph_client(root, binary, callers):
    source = root / ARTIFACTS["mizume"]
    graph, names = inspect_solution(binary, source)
    edits = GraphEdits(graph["revision"], graph["next_id"])
    seed, rounds, want = edits.parameters(("seed", "rounds", "expected"))

    def local(name, value):
        return edits.node("let", name=name, ty="i32", value=value)

    state = local("state", edits.read(seed))
    counter = local("round", edits.integer(0))
    loop_body = []
    for module, name in targets(callers):
        factor = edits.binary("add", edits.binary("multiply", edits.integer(2), edits.read(state)), edits.integer(1))
        args = [edits.binary("multiply", edits.read(state), factor)]
        if name == ADJUSTABLE:
            args.append(edits.integer(-7))
        value = edits.node("call", function=function(names, module, name), args=args)
        loop_body.append(edits.node("set", binding=state, value=value))
    increment = edits.binary("add", edits.read(counter), edits.integer(1))
    loop_body.append(edits.node("set", binding=counter, value=increment))
    loop = edits.node("while", condition=edits.binary("less_than", edits.read(counter), edits.read(rounds)),
                      body=edits.node("block", statements=loop_body))
    status = local("status", edits.integer(1))
    success = edits.node("set", binding=status, value=edits.integer(0))
    check = edits.node("if", condition=edits.binary("equal", edits.read(state), edits.read(want)),
                       then_block=edits.node("block", statements=[success]), else_block=edits.node("block", statements=[]))
    body = edits.node("block", statements=[state, counter, loop, status, check])
    entry = edits.node("function", name="runtime_client", params=[seed, rounds, want], body=body,
                       result=edits.read(status), returns="i32")
    edits.node("module", name="runtime_consumer", functions=[entry], exports=[])
    edits.requests.append({"op": "set_entry", "entry": entry})
    edits.commit(binary, source)
    exe = root / "runtime-client"
    submit(binary, source, [{"op": "compile", "output": str(exe)}])
    return exe


def text_client(root, arm, callers):
    directory = root.parent / "consumer"
    directory.mkdir()
    rust = arm == "rust"
    if rust:
        source = directory / "main.rs"
        opening = ("fn main(){let mut a=std::env::args().skip(1).map(|s|s.parse::<i32>().unwrap());"
                   "let mut v=a.next().unwrap();let rounds=a.next().unwrap();let want=a.next().unwrap();"
                   "for _ in 0..rounds {")
        closing = "} std::process::exit(i32::from(v!=want));}"
        mixed = "v.wrapping_mul(v.wrapping_mul(2).wrapping_add(1))"
        (directory / "Cargo.toml").write_text(
            '[package]\nname="runtime-client"\nversion="0.1.0"\nedition="2024"\n'
            '[dependencies]\nbilling={path="../project"}\n[[bin]]\nname="runtime-client"\npath="main.rs"\n'
            '[profile.release]\nopt-level=2\nlto="fat"\ncodegen-units=1\n')
        command = ["cargo", "build", "--offline", "--target-dir", "target", "--release"]
        exe = directory / "target/release/runtime-client"
    else:
        source = directory / "main.cpp"
        opening = ('#include "rates.hpp"\n#include "routes.hpp"\n#include <cstdlib>\n'
                   'int main(int argc,char** argv){if(argc!=4)return 64;std::int32_t v=std::strtol(argv[1],nullptr,10);'
                   'int rounds=std::strtol(argv[2],nullptr,10);std::int32_t want=std::strtol(argv[3],nullptr,10);'
                   'for(int i=0;i<rounds;++i){')
        closing = "} return v!=want;}"
        mixed = "v*(2*v+1)"
        exe = directory / "runtime-client"
        units = cpp_library_units(root)
        command = ["clang++", "-std=c++20", "-O2", "-flto", "-fwrapv", "-I", root,
                   "-include", "rates.hpp", "-include", "routes.hpp", *units, source, "-o", exe]
    lines = [opening]
    for module, name in targets(callers):
        prefix = ("billing::" if rust else "") + ("rates::" if module == "rates" else "")
        delta = ",-7" if name == ADJUSTABLE else ""
        lines.append(f"v={prefix}{name}({mixed}{delta});")
    source.write_text("\n".join([*lines, closing]))
    code, _, error, _ = run(command, directory, 120)
    if code != 0:
        raise ValueError(f"{arm} runtime client build failed: {error[-1000:]}")
    return exe


def probe(exe, seed, rounds, want):
    return run([exe, str(seed), str(rounds), str(want)], exe.parent, 10)[0]


def schedule(keys):
    rng = random.Random(0)
    for lap in range(8):
        sequence = sorted(keys)
        rng.shuffle(sequence)
        for key in sequence:
            yield lap, key


def trial_submissions(report):
    raw = report.read_bytes()
    header, *rows = map(json.loads, raw.splitlines())
    config = header["config"]
    summarize(config, rows)
    if (config.get("scenario"), config["mode"]) != ("public", "comparison"):
        raise ValueError("expected a registered public comparison")
    # The end-to-end adoption comparison uses the new server and both shared controls.
    accepted = {(r["arm"], r["repetition"]): r["output_sha256"] for r in rows
                if r["phase"] == "recovery" and r["passed"] and r.get("condition") != "before"}
    return hashlib.sha256(raw).hexdigest(), config, accepted


def measure(args):
    digest, trial, accepted = trial_submissions(args.report)
    environment = provenance(args)
    if trial["environment"]["mizume_sha256"] != environment["mizume_sha256"]:
        raise ValueError("use the Mizume binary from the agent comparison")
    callers = trial["callers"]
    rounds = rounds_for(callers)
    want = expected(SEED, rounds, callers)
    with tempfile.TemporaryDirectory() as tmp, args.output.open("x") as report:
        def emit(row):
            print(json.dumps(row), file=report, flush=True)
        emit({"config": {"report_sha256": digest, "environment": environment, "seed": SEED,
                         "callers": callers, "unrelated": trial["unrelated"], "rounds": rounds, "expected": want, "shuffle_seed": 0, "warmups": 1, "timed_runs": 7}})
        executables = {}
        for (arm, repetition), digest in sorted(accepted.items()):
            root = Path(tmp).resolve() / f"{arm}-{repetition}" / "project"
            root.mkdir(parents=True)
            restore(args.sources or source_directory(args.report), digest, root)
            details = {"arm": arm, "repetition": repetition, "source_sha256": digest}
            try:
                exe = graph_client(root, args.binary, callers) if arm == "mizume" else text_client(root, arm, callers)
                # A high-bit error must change the exit status, even though the low byte agrees.
                short = expected(-13, 1, callers)
                codes = [probe(exe, SEED, 0, SEED), probe(exe, -13, 1, short), probe(exe, -13, 1, wrap(short + 256))]
                if codes == [0, 0, 1]:
                    executables[arm, repetition] = exe
                emit({**details, "checks": codes, "executable_sha256": hashlib.sha256(exe.read_bytes()).hexdigest()})
            except (ValueError, OSError, TimeoutError) as error:
                emit({**details, "build_failure": type(error).__name__})
        for lap, key in schedule(executables):
            arm, repetition = key
            identity = {"arm": arm, "repetition": repetition, "lap": lap}
            try:
                code, metrics = measured([executables[key], str(SEED), str(rounds), str(want)])
                emit({**identity, "exit": code, **metrics})
            except (OSError, TimeoutError) as error:
                emit({**identity, "failure": type(error).__name__})


def assess(header, rows, accepted):
    fixed = {"rounds": rounds_for(header.get("callers", CALLERS)), "seed": SEED, "shuffle_seed": 0, "warmups": 1, "timed_runs": 7}
    if any(header.get(k) != v for k, v in fixed.items()):
        raise ValueError("unexpected runtime protocol")
    builds = rows[:len(accepted)]

    def identity(row):
        return row["arm"], row["repetition"]

    if [(identity(r), r.get("source_sha256")) for r in builds] != sorted(accepted.items()):
        raise ValueError("builds disagree with accepted recovery sources")
    runnable = []
    for build in builds:
        if build.get("build_failure"):
            if "checks" in build:
                raise ValueError("failed build also has execution checks")
            continue
        checks = build.get("checks")
        if (not isinstance(checks, list) or len(checks) != 3 or any(n is not None and type(n) is not int for n in checks)
                or not is_digest(build.get("executable_sha256"))):
            raise ValueError("invalid executable or preliminary checks")
        if checks == [0, 0, 1]:
            runnable.append(identity(build))
    samples = rows[len(builds):]
    if [(r["lap"], identity(r)) for r in samples] != list(schedule(runnable)):
        raise ValueError("incomplete or out-of-order native measurements")
    metrics = ("wall_ns", "user_seconds", "system_seconds", "max_rss_bytes")
    per_arm = {arm: [] for arm in ARTIFACTS}
    for key in runnable:
        group = [r for r in samples if identity(r) == key]
        if any(type(r.get("exit")) is not int or r["exit"] != 0 or r.get("failure") for r in group):
            continue
        for r in group:
            if (any(type(r.get(k)) not in (int, float) or not math.isfinite(r[k]) or r[k] < 0 for k in metrics)
                    or r["wall_ns"] == 0 or r["max_rss_bytes"] == 0):
                raise ValueError("invalid native process measurement")
        per_arm[key[0]].append({k: statistics.median(r[k] for r in group[1:]) for k in metrics})
    summary = {}
    for arm, artifacts in per_arm.items():
        summary[arm] = {"eligible": sum(key[0] == arm for key in accepted), "complete": len(artifacts),
                        "medians": {k: statistics.median(a[k] for a in artifacts) for k in metrics} if artifacts else None}
    decision = None
    if all(len(artifacts) == 5 for artifacts in per_arm.values()):
        decision = {arm: {k: summary["mizume"]["medians"][k] <= 1.1 * summary[arm]["medians"][k]
                          for k in ("wall_ns", "max_rss_bytes")} for arm in ("rust", "cpp")}
    return {"summary": summary, "within_native_margin": decision}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--summarize", action="store_true", help="validate an existing runtime log against its trial report")
    parser.add_argument("--sources", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    args.codex = "codex"
    if args.summarize:
        origin_hash, trial, accepted = trial_submissions(args.report)
        header, *rows = map(json.loads, args.output.read_bytes().splitlines())
        config = header["config"]
        if (config["report_sha256"] != origin_hash or config["environment"]["mizume_sha256"] != trial["environment"]["mizume_sha256"]
                or (config.get("callers", 200), config.get("unrelated", 200)) != (trial["callers"], trial["unrelated"])
                or config["expected"] != expected(SEED, rounds_for(trial["callers"]), trial["callers"])):
            raise ValueError("native measurement provenance or expected result differs")
        print(json.dumps(assess(config, rows, accepted), indent=2))
    else:
        measure(args)


if __name__ == "__main__":
    main()
