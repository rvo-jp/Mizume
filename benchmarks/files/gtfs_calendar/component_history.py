"""Rebuild calendar release approvals from committed components and module pins."""

import argparse
import json
from pathlib import Path
from shutil import copyfile
from subprocess import check_output
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT, call

COMPONENT = "apps/gtfs-calendar-check/calendar.component.json"
SNAPSHOT = "calendar.spg.json"


def git(directory, *args):
    return check_output([
        "git", "-C", directory, "-c", "core.hooksPath=/dev/null",
        "-c", "user.name=Mizume experiment", "-c", "user.email=experiment@example.test",
        "-c", "commit.gpgsign=false", *args,
    ])


def tracked(commit, name):
    return git(ROOT, "show", f"{commit}:{name}")


def assemble(binary, commit, folder, preserve_ids, omit_requirement=None):
    folder.mkdir()
    component = folder / Path(COMPONENT).name
    component.write_bytes(tracked(commit, COMPONENT))
    spec = json.loads(component.read_bytes())
    if omit_requirement is not None:
        node = spec["nodes"].pop(str(omit_requirement))
        if node["kind"] != "requirement" or not node.get("retained"):
            raise ValueError("the negative control must omit a retained requirement")
        component.write_text(json.dumps(spec))
    dependencies = {item["source"]["snapshot"] for item in spec.get("dependencies", [])}
    for name in dependencies:
        if Path(name).name != name or not name.endswith(".spg.json"):
            raise ValueError(f"invalid standard module filename: {name!r}")
        (folder / name).write_bytes(tracked(commit, f"stdlib/{name}"))
    graph = folder / SNAPSHOT
    reply, evidence = call(binary, graph, "apply", dict(
        revision=0, edits=[dict(op="assemble_component", component=component.name,
                                preserve_ids=preserve_ids)],
    ))
    if reply["isError"]:
        raise ValueError(evidence)
    return graph, spec


def comparison(args, directory):
    workspace = directory / "approvals"
    workspace.mkdir()
    git(workspace, "init", "--quiet", "--template=")
    report = {"preserved_component_ids": not args.compact, "sources": {}}
    materialized = {}
    for role in ("baseline", "plan", "candidate"):
        commit = git(ROOT, "rev-parse", "--verify", "--end-of-options",
                     getattr(args, role) + "^{commit}").decode().strip()
        omitted = args.omit_requirement if role == "candidate" else None
        graph, spec = assemble(args.compiler, commit, directory / role, not args.compact, omitted)
        report["sources"][role] = commit
        materialized[role] = graph
        if role == "baseline":
            baseline_spec = spec
        if role != "candidate":
            copyfile(graph, workspace / SNAPSHOT)
            git(workspace, "add", SNAPSHOT)
            git(workspace, "commit", "--quiet", "--allow-empty", "-m", f"{role} {commit}")
            materialized[role + "_commit"] = git(workspace, "rev-parse", "HEAD").decode().strip()

    # A release approval selects requirements by component ID. The compact
    # assembly used as the control allocates those declarations consecutively.
    revisions = args.revise
    if args.compact:
        base = json.loads(materialized["baseline"].read_bytes())
        symbols = sorted(map(int, baseline_spec["nodes"]))
        start = base["next_id"] - len(symbols)
        revisions = [start + symbols.index(symbol) for symbol in revisions]

    source = workspace / SNAPSHOT
    copyfile(materialized["candidate"], source)
    revision = json.loads(source.read_bytes())["revision"]
    reply, receipt = call(args.compiler, source, "deliver", dict(
        revision=revision, edits=[], output="checked",
        preserve_from=materialized["baseline_commit"], plan_from=materialized["plan_commit"],
        revise_requirements=revisions, receipt="summary", diagnostics="summary",
    ))
    report["revised_component_requirements"] = args.revise
    if args.omit_requirement is not None:
        report["omitted_requirement_in_negative_control"] = args.omit_requirement
    report["published"] = not reply["isError"]
    if reply["isError"]:
        if (workspace / "checked").exists():
            raise ValueError("a rejected release left an executable")
        report["diagnostics"] = receipt["diagnostics"]
    else:
        report["old_examples"] = receipt["preservation"]["checks"]["old_examples"]
        report["old_rules"] = receipt["preservation"]["checks"]["old_rules"]
        report["verified_requirements"] = receipt["verified_requirements_count"]
        report["executable_sha256"] = receipt["artifact"]["sha256"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=lambda p: Path(p).resolve(strict=True), required=True)
    for role in ("baseline", "plan", "candidate"):
        parser.add_argument("--" + role, required=True)
    parser.add_argument("--revise", type=int, action="append", default=[])
    parser.add_argument("--compact", action="store_true",
                        help="reconstruct graphs with the existing compact allocation as a control")
    parser.add_argument("--omit-requirement", type=int,
                        help="negative control that removes a retained candidate requirement")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-component-history-") as temp:
        report = comparison(args, Path(temp))
    print(json.dumps(report, indent=2))
    return 0 if report["published"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
