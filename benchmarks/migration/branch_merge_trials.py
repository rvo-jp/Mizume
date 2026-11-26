"""Integrate independent XXH32 API additions using Git and native grading."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import shlex
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.history_patch_controls import history
from benchmarks.recovery.history_recovery_trials import git
from benchmarks.xxhash.integrated_maintenance import build_library
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.migration.migration_replay import restore
from benchmarks.native.native_example_batch_trials import workload
from benchmarks.native.upstream_abi import output
from benchmarks.xxhash.xxhash_contracts import fixture_bytes, reference_data
from benchmarks.xxhash.xxhash_examples import check, oracle_examples
from benchmarks.xxhash.xxhash_history_controls import CPP_WRAPPER, RUST_WRAPPER

EXISTING = {"XXH32_unseeded":0, "XXH32_record":1}
VARIANTS = {"local":("XXH32_local_seed",0), "incoming":("XXH32_incoming_seed",1)}
FOLLOW_UP = "XXH32_incoming_follow_up"
PROJECT = "solution.spg.json"


def commit(project, message, *paths):
    git(project, "add", "--force", "--", *paths)
    git(project, "commit", "--quiet", "-m", message)
    return git(project, "rev-parse", "HEAD").decode().strip()


def merge(project):
    try:
        output = git(project, "merge", "--no-edit", "--no-ff", "incoming").decode()
        reports = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
        return dict(success=True, reports=reports)
    except subprocess.CalledProcessError as error:
        if b"CONFLICT (content)" not in error.output:
            raise ValueError(error.output.decode()) from error
        return dict(success=False, conflict=True)


def grade(arm, project, directory, binary, seeds, extra_units=()):
    cases = oracle_examples(reference_data()[0], fixture_bytes, EXISTING | seeds)
    if extra_units:
        directory.mkdir()
        library = directory / "xxhash.dylib"
        output("clang++", "-std=c++17", "-O3", "-dynamiclib", "-x", "c++",
               "xxhash.c", "unseeded.cpp", *extra_units, "-o", library, cwd=project)
    else:
        library = build_library(arm, project, directory, binary)
    rows = check(library, cases)
    return dict(passes=dict(Counter(row["symbol"] for row in rows if row["passed"])),
                failures=dict(Counter(row["symbol"] for row in rows if not row["passed"])))


def graph_apply(binary, path, *edits):
    revision = json.loads(path.read_bytes())["revision"]
    reply, body = call(binary, path, "apply", dict(revision=revision, edits=edits, verify=True))
    if reply["isError"]:
        raise ValueError(body)
    return body


def exports(path):
    nodes = json.loads(path.read_bytes())["nodes"]
    return {node["symbol"]: node["function"] for node in nodes.values() if node["kind"] == "c_export"}


def fixture_example(path, seed):
    state = json.loads(path.read_bytes())
    by_symbol = exports(path)
    candidates = []
    for id, refs in state["byte_fixtures"]["requirements"].items():
        node = state["nodes"][id]
        if node.get("targets") == [by_symbol["XXH32"]] and node.get("inputs") == [seed]:
            fixture, = refs
            encoded = state["byte_fixtures"]["content"][fixture["sha256"]]
            candidates.append((len(encoded), int(id), node["expected_result"]))
    _, id, result = max(candidates)
    return id, result


def add_variant(binary, path, symbol, seed, from_requirement=None):
    state = json.loads(path.read_bytes())
    existing, = [n for n in state["nodes"].values() if n.get("symbol") == "XXH32"]
    argument, = [index for index, ty in enumerate(existing["signature"]["params"]) if ty == "u32"]
    graph_apply(binary, path, dict(op="bind_c_argument", symbol="XXH32", variant=symbol,
                                  argument=argument, value=seed))
    function = exports(path)[symbol]
    initial, result = fixture_example(path, seed)
    receipt = graph_apply(binary, path, dict(op="derive_example", from_requirement=from_requirement or initial,
                                           function=function, statement=f"Exercise {symbol} via the pinned oracle",
                                           inputs=[dict(from_input=0)], expected_result=result, retained=True))
    return function, receipt["inserted"][0]["id"]


def spg(binary, directory):
    directory.mkdir()
    path, _ = workload(directory / "project", binary, 480)
    project = path.parent
    subprocess.check_output([binary, "track-ids", path], cwd=project, timeout=20)
    old = json.loads(path.read_bytes())
    git(project, "init", "-b", "local", "--quiet")
    git(project, "config", "merge.mizume.driver", f"{shlex.quote(str(binary))} merge-driver %O %A %B")
    git(project, "config", "merge.mizume.recursive", "binary")
    (project / ".gitattributes").write_text("*.spg.json merge=mizume\n")
    base = commit(project, "Shared buildable baseline", PROJECT, ".gitattributes")
    git(project, "branch", "incoming")
    built = {}
    for side, (symbol, seed) in VARIANTS.items():
        git(project, "checkout", "--quiet", side)
        built[side] = add_variant(binary, path, symbol, seed)
        commit(project, f"Add {symbol}", PROJECT)
    if built["local"] != built["incoming"]:
        raise ValueError("both agents must have allocated the same numeric IDs")
    git(project, "checkout", "--quiet", "local")
    first = merge(project)
    if not first["success"]:
        raise ValueError("the SPG driver could not integrate the simultaneous additions")
    first["native"] = grade("mizume", project, directory / "first", binary, dict(VARIANTS.values()))
    if first["native"]["failures"]:
        raise ValueError("the merged image failed the independent native grade")
    arrow = exports(path)
    left, right = (arrow[VARIANTS[side][0]] for side in VARIANTS)
    cases = json.loads(path.read_bytes())
    if left != built["local"][0] or right == built["incoming"][0]:
        raise ValueError("the merge must relocate only the incoming allocation")
    if any(node != cases["nodes"].get(id) for id, node in old["nodes"].items()
           if node["kind"] != "module"):
        raise ValueError("the integration changed original program nodes beyond module membership")
    if first["reports"][0]["verified_requirements"] != 494:
        raise ValueError("the merge must run both branches' retained examples")
    git(project, "checkout", "--quiet", "incoming")
    add_variant(binary, path, FOLLOW_UP, 1, from_requirement=built["incoming"][1])
    incoming_commit = commit(project, "Follow-up on the incoming branch", PROJECT)
    git(project, "checkout", "--quiet", "local")
    second = merge(project)
    if not second["success"]:
        raise ValueError("the SPG driver could not integrate the follow-up")
    second["native"] = grade("mizume", project, directory / "second", binary,
                             dict(VARIANTS.values()) | {FOLLOW_UP:1})
    if second["native"]["failures"]:
        raise ValueError("the later merged image failed the independent native grade")
    arrow = exports(path)
    if arrow[VARIANTS["incoming"][0]] != right or second["reports"][0]["verified_requirements"] != 495:
        raise ValueError("the follow-up treated a moved handle as an unrelated allocation")
    review_request = {"base_commit": incoming_commit}
    reply, boundaries = call(binary, path, "review", dict(review_request, section="boundaries"))
    if reply["isError"]:
        raise ValueError(boundaries)
    reply, requirements = call(binary, path, "review", dict(review_request, section="requirement_changes"))
    if reply["isError"]:
        raise ValueError(requirements)
    local_function, local_example = built["local"]
    scope = [(row["change"], row["after"]["kind"]) for row in boundaries["items"]]
    c_export = next((row for row in boundaries["items"] if row["after"]["kind"] == "c_export"), None)
    if (set(scope) != {("added", "function"), ("added", "c_export")} or len(scope) != 2
            or c_export["after"]["function"] != local_function
            or [(row["id"], row["change"]) for row in requirements["items"]] != [(local_example, "added")]
            or boundaries["relocated_nodes"] != 16):
        raise ValueError("review from the second parent did not isolate the new local contract")
    second["review_from_incoming"] = dict(commit=incoming_commit, relocated_nodes=boundaries["relocated_nodes"],
                                           changes=boundaries["changes"], added_items=scope,
                                           added_requirement=local_example)
    return dict(arm="mizume", base=base, original_parallel_ids=built, current_wrapper_ids=arrow,
                first=first, follow_up=second)


def source_control(arm, binary, driver, tool, directory):
    directory.mkdir()
    _, _, accepted = history(arm, directory)
    project = directory / "project"
    archive = ROOT / f"docs/measurements/integrated-maintenance-{arm}.sources"
    restore(archive, accepted, project)
    file = "src/lib.rs" if arm == "rust" else "unseeded.cpp"
    git(project, "init", "-b", "local", "--quiet")
    if tool == "mergiraf":
        git(project, "config", "merge.mergiraf.driver",
            f"{shlex.quote(str(driver))} merge --git %O %A %B -s %S -x %X -y %Y -p %P -l %L")
        (project / ".gitattributes").write_text(f"{file} merge=mergiraf\n")
    elif tool == "union":
        (project / ".gitattributes").write_text(f"{file} merge=union\n")
    commit(project, "Shared buildable baseline", ".")
    git(project, "branch", "incoming")
    units = []
    for side, (symbol, seed) in VARIANTS.items():
        git(project, "checkout", "--quiet", side)
        destination = file
        if tool == "separate_units":
            destination = f"{symbol}.cpp"
            units.append(destination)
        with (project / destination).open("a") as stream:
            if arm == "rust":
                stream.write(RUST_WRAPPER.replace("XXH32_unseeded", symbol).replace("len, 0)",f"len, {seed})"))
            else:
                body = CPP_WRAPPER if tool == "separate_units" else CPP_WRAPPER.split("\n", 1)[1]
                stream.write("\n" + body.replace("XXH32_unseeded", symbol).replace("size, 0)",f"size, {seed})"))
        commit(project, f"Add {symbol}", destination)
    git(project, "checkout", "--quiet", "local")
    report = merge(project)
    if report["success"]:
        try:
            report["native"] = grade(arm, project, directory / "merged", binary, dict(VARIANTS.values()), units)
        except subprocess.CalledProcessError as error:
            report["native_build_exit"] = error.returncode
    return dict(arm=arm, tool=tool, **report)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--mergiraf", type=Path, help="also run Git, Mergiraf, and source layout controls")
    args = parser.parse_args()
    binary = args.binary.resolve()
    with TemporaryDirectory() as work:
        directory = Path(work)
        rows = [spg(binary, directory / "mizume")]
        report = dict(binary_sha256=sha256(binary.read_bytes()).hexdigest(), trials=rows)
        if args.mergiraf:
            driver = args.mergiraf.resolve()
            report["mergiraf"] = subprocess.check_output([driver, "--version"], text=True, timeout=10).strip()
            report["mergiraf_sha256"] = sha256(driver.read_bytes()).hexdigest()
            rows.extend(source_control(arm, binary, driver, label, directory / f"{arm}-{label}")
                        for arm in ("rust","cpp") for label in ("git","mergiraf","union"))
            rows.append(source_control("cpp", binary, driver, "separate_units", directory / "cpp-separate"))
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
