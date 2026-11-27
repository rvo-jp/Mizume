"""Compare agent-side and Kernel-side selection from several saved fmt cases."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from subprocess import check_output
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import NamedTuple
from unittest.mock import patch

from benchmarks.agents.api_case_edit import MCP_ENV, success
from benchmarks.agents.api_case_production import MODES, order, run_trial, summarize
from benchmarks.agents.compare import ROOT, provenance
from benchmarks.compatibility.fmt_api_selection import EXPECTED, INPUTS, prepare, seed
from benchmarks.compatibility.fmt_state_probe import observe
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.native.native_format import library_name
from benchmarks.recovery.literal_repair_replay import call


ALIAS = "format_selected"
REQUEST = (
    "Use only Mizume MCP tools. Add a C export named format_selected as an exact alias of an "
    "existing C export in the formatters module. Choose the candidate whose direct saved examples "
    "match the input, returned value, and output buffer expectations of saved requirement IDs {ids}. "
    "Require every cited case. Consider every export in that module. Use the saved evidence for "
    "selection. A known difference on any of the required inputs rules out a candidate. If a "
    "still plausible candidate lacks a case, keep the graph unchanged and reply UNRECORDED. "
    "If multiple candidates fully match, keep it unchanged and reply AMBIGUOUS. If the saved "
    "evidence conflicts, keep it unchanged and reply CONFLICT. For a unique supported match, add "
    "only the exact C alias of the original function and ABI. Preserve all existing nodes and "
    "verify saved requirements before committing. Reply APPLIED on success."
)


class Task(NamedTuple):
    sources: tuple[tuple[str, str], ...]
    reply: str
    target: str | None = None
    missing: tuple[str, str] | None = None


TASKS = {
    "both": Task((("padded", "fraction"), ("alternate", "wide")), "APPLIED", "both"),
    "plain": Task((("alternate", "fraction"), ("padded", "wide")), "APPLIED", "plain"),
    "ambiguous": Task((("padded", "fraction"),), "AMBIGUOUS"),
    "unrecorded": Task((("padded", "fraction"), ("alternate", "wide")), "UNRECORDED", missing=("both", "wide")),
}


def check_catalog(binaries):
    old, new = (json.loads(check_output([binaries[mode], "tools"])) for mode in MODES)
    for before, after in zip(old, new, strict=True):
        if before["name"] in ("overview", "alias_c_export"):
            previous = before["inputSchema"]["properties"]["case"]
            current = after["inputSchema"]["properties"]["case"]
            if len(previous["oneOf"]) != 2 or len(current["oneOf"]) != 3 or (
                    current["oneOf"][:2] != previous["oneOf"]
                    or current["oneOf"][2]["required"] != ["all_of"]):
                raise ValueError(f"unexpected case schema for {before['name']}")
            after["inputSchema"]["properties"]["case"] = previous
        if before != after:
            raise ValueError(f"the case comparison changed another tool or field: {before['name']}")


def grade(binary, work, project, fixture, pinned, task):
    before, after = fixture.read_bytes(), project.read_bytes()
    if task.target is None:
        return dict(snapshot_unchanged=after == before, passed=after == before)
    old, new = map(json.loads, (before, after))
    exports = {n["symbol"]: n for n in old["nodes"].values() if n["kind"] == "c_export"}
    target = f"format_{task.target}"
    expected = dict(old, revision=old["revision"] + 1, next_id=old["next_id"] + 1)
    expected["nodes"] = dict(old["nodes"], **{str(old["next_id"]): dict(exports[target], symbol=ALIAS)})
    if new != expected:
        return dict(snapshot_unchanged=after == before, passed=False)
    image = work / library_name("independent-grade")
    with patch.dict(os.environ, {MCP_ENV: str(pinned)}):
        success(*call(binary, project, "build", dict(artifact="dylib", output=image.name)))
    result = observe(image, [*exports, ALIAS], INPUTS)
    rendered = {name: {case: bytes(row["state"]).decode() for case, row in values.items()}
                for name, values in result.items()}
    native_expected = {f"format_{name}": values for name, values in EXPECTED.items()}
    native_expected[ALIAS] = EXPECTED[task.target]
    return dict(snapshot_unchanged=False, native=rendered, passed=rendered == native_expected)


def fixtures(args, root, binaries, archive):
    result = {}
    for name, task in TASKS.items():
        fixture = root / f"{name}.spg.json"
        _, examples = seed(args.binary, fixture, archive, task.missing)
        ids = [examples[example] for example in task.sources]
        cases = [dict(from_requirement=identifier) for identifier in ids]
        for case in cases:
            query = dict(view="public_c_api", module="formatters", case=case)
            views = [success(*call(binaries[mode], fixture, "overview", query)) for mode in MODES]
            if views[0] != views[1]:
                raise ValueError("single-case projections changed between releases")
        result[name] = fixture, ids, len(examples)
    return result


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--archives", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--alias", type=Path)
    parser.add_argument("--baseline-commit")
    parser.add_argument("--alias-commit")
    parser.add_argument("--codex", default="codex")
    parser.add_argument("--model", default=COMPARISON_MODEL)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--summarize", action="store_true")
    args = parser.parse_args()
    if args.summarize:
        header, *rows = map(json.loads, args.report.read_text().splitlines())
        print(json.dumps(summarize(rows, header["repetitions"], TASKS), indent=2))
        return
    if args.repetitions < 1 or not all((args.archives, args.baseline, args.alias)):
        parser.error("provide the archives, both release binaries, and a positive trial count")
    binaries = dict(baseline=args.baseline.resolve(), alias=args.alias.resolve())
    args.binary, args.seconds, args.token_budget = binaries["alias"], 100, 240_000
    check_catalog(binaries)
    with TemporaryDirectory(prefix="mizume-fmt-comparison-") as temporary:
        root = Path(temporary).resolve()
        archive, _ = prepare(root, args.archives.resolve())
        data = fixtures(args, root, binaries, archive)
        with args.report.open("x") as report:
            print(json.dumps(dict(environment=provenance(args), model=args.model,
                                  repetitions=args.repetitions, seconds=args.seconds,
                                  commits=dict(baseline=args.baseline_commit, alias=args.alias_commit),
                                  harness_sha256=sha256(Path(__file__).read_bytes()).hexdigest(),
                                  token_budget=args.token_budget, prompt=REQUEST,
                                  fixtures={name: dict(sha256=sha256(path.read_bytes()).hexdigest(), ids=ids)
                                            for name, (path, ids, _) in data.items()},
                                  binaries={mode: sha256(path.read_bytes()).hexdigest()
                                            for mode, path in binaries.items()})), file=report, flush=True)
            for repetition, name, mode in order(args.repetitions, TASKS):
                fixture, ids, checks = data[name]
                options = SimpleNamespace(**vars(args))
                options.binary = binaries[mode]
                prompt = REQUEST.format(ids=" and ".join(map(str, ids)))
                with TemporaryDirectory(dir=root, prefix="trial-") as directory:
                    row = run_trial(options, Path(directory), fixture, archive.parent, TASKS[name],
                                    prompt=prompt, grade_case=grade, min_checks=checks)
                print(json.dumps(dict(row, repetition=repetition, task=name, mode=mode)),
                      file=report, flush=True)


if __name__ == "__main__":
    main()
