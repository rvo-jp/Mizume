"""Exercise host-controlled delivery using component origins and compact node IDs."""

import argparse
from base64 import urlsafe_b64encode
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from subprocess import run
from tempfile import TemporaryDirectory

from benchmarks.support import ROOT, git

COMPONENT = "apps/gtfs-calendar-check/calendar.component.json"
SNAPSHOT = "calendar.spg.json"


def invoke(compiler, graph, tool, request, policy=None):
    env = dict(os.environ)
    env.pop("MIZUME_RELEASE_POLICY", None)
    if policy is not None:
        env["MIZUME_RELEASE_POLICY"] = str(policy)
    result = run([compiler, "call", graph, tool, json.dumps(request)], cwd=graph.parent,
                 env=env, capture_output=True, timeout=30)
    if result.returncode not in (0, 1) or not result.stdout:
        raise ValueError(result.stderr.decode(errors="replace"))
    return result.returncode == 0, json.loads(result.stdout)


def tracked(commit, path):
    return git(ROOT, "--no-replace-objects", "show", f"{commit}:{path}").stdout


def tag(*keys):
    encoded = json.dumps(keys, separators=(",", ":")).encode()
    return urlsafe_b64encode(sha256(encoded).digest()[:16]).decode().rstrip("=")


def assemble(args, commit, directory, *, baseline=False, candidate=False):
    directory.mkdir()
    component = directory / Path(COMPONENT).name
    recipe = json.loads(tracked(commit, COMPONENT))
    if candidate and args.omit:
        removed = recipe["nodes"].pop(str(args.omit))
        if removed["kind"] != "requirement" or not removed.get("retained"):
            raise ValueError("the negative control must remove a retained requirement")
    if candidate and args.reverse_dependencies:
        recipe["dependencies"].reverse()
    if args.imported_rule:
        if "950" in recipe["nodes"]:
            raise ValueError("the diagnostic requirement ID is already in use")
        recipe["nodes"]["950"] = dict(kind="requirement", retained=True, targets=[1002],
                                      statement="CSV status performs no file operations",
                                      allowed_file_effects=[])
    for dependency in recipe["dependencies"]:
        pin = dependency["source"]
        name = pin["snapshot"]
        if name not in ("text.spg.json", "io.spg.json"):
            raise ValueError("the approved workflow only reads its two known standard snapshots")
        source = directory / name
        refreshed = baseline and args.older_text and name == "text.spg.json"
        source.write_text(tracked(args.older_text if refreshed else commit, f"stdlib/{name}"))
        if refreshed:
            ok, digests = invoke(args.compiler, source, "overview",
                                 dict(view="module_pin", module=dependency["module"]))
            if not ok:
                raise ValueError(digests)
            pin["sha256"] = digests["sha256"]

    component.write_text(json.dumps(recipe))
    graph = directory / SNAPSHOT
    edit = dict(op="assemble_component", component=component.name)
    if args.reserved:
        edit["preserve_ids"] = True
    ok, receipt = invoke(args.compiler, graph, "apply", dict(revision=0, edits=[edit]))
    if not ok:
        raise ValueError(receipt)
    if args.reserved:
        return graph, {key: int(key) for key in recipe["nodes"]}

    origin = receipt["refactorings"][0]["assembled_component"]
    if not args.compact:
        sources = dict(origin["dependency_nodes"])
        sources[COMPONENT] = origin["source_nodes"]
        origins = {}
        for name, mapping in sources.items():
            namespace = tag("calendar-experiment-node", name)
            for local_id, assembled_id in mapping.items():
                key = str(assembled_id)
                row = dict(transaction=namespace, allocated_as=int(local_id))
                if origins.setdefault(key, row) != row:
                    raise ValueError(f"conflicting origin for assembled node {key}")
        draft = json.loads(graph.read_text())
        if set(draft["nodes"]) != set(origins):
            raise ValueError("every assembled node needs an origin")
        lineage = tag("calendar-experiment-lineage", COMPONENT, bool(candidate and args.other_lineage))
        draft["tracked_ids"] = dict(lineage=lineage, start_id=1, origins=origins)
        graph.write_text(json.dumps(draft))
    return graph, origin["source_nodes"]


def comparison(args, directory):
    workspace = directory / "release"
    workspace.mkdir()
    git(workspace, "init", "--quiet", "--template=")
    destination = workspace / SNAPSHOT
    sources = {}
    derived = {}
    for role in ("baseline", "plan", "candidate"):
        commit = git(ROOT, "--no-replace-objects", "rev-parse", "--verify", "--end-of-options",
                     getattr(args, role) + "^{commit}").stdout.strip()
        sources[role] = commit
        graph, mapping = assemble(args, commit, directory / role, baseline=role == "baseline",
                                  candidate=role == "candidate")
        copyfile(graph, destination)
        if role != "candidate":
            git(workspace, "add", SNAPSHOT)
            git(workspace, "commit", "--quiet", "--allow-empty", "-m", f"{role} {commit}")
            derived[role] = git(workspace, "rev-parse", "HEAD").stdout.strip()

    approval = directory / "trusted-release.json"
    approval.write_text(json.dumps(dict(format=1, artifact="executable",
                                        preserve_from=derived["baseline"], plan_from=derived["plan"],
                                        revise_requirements=[mapping[str(key)] for key in args.revise])))
    request = dict(revision=1, edits=[], output="checked", receipt="summary", diagnostics="summary")
    if args.unapproved_plan:
        request["plan_from"] = derived["baseline"]
    ok, receipt = invoke(args.compiler, destination, "deliver", request, approval)
    if (workspace / "checked").is_file() != ok:
        raise ValueError("publication result did not agree with the presence of an executable")
    allocation = ("reserved" if args.reserved else "compact" if args.compact else "origins")
    result = dict(sources=sources, allocation=allocation, older_text=args.older_text,
                  imported_rule=args.imported_rule, other_lineage=args.other_lineage,
                  unapproved_plan=args.unapproved_plan,
                  reverse_dependencies=args.reverse_dependencies, omitted=args.omit,
                  revised_component_requirements=args.revise, published=ok)
    if ok:
        preservation = receipt["preservation"]["checks"]
        result.update(old_examples=preservation["old_examples"], old_rules=preservation["old_rules"],
                      verified_requirements=receipt["verified_requirements_count"],
                      executable_sha256=receipt["artifact"]["sha256"])
    else:
        result["diagnostics"] = receipt["diagnostics"]
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler", type=lambda p: Path(p).resolve(strict=True), required=True)
    for role in ("baseline", "plan", "candidate"):
        parser.add_argument("--" + role, required=True)
    allocation = parser.add_mutually_exclusive_group()
    allocation.add_argument("--compact", action="store_true")
    allocation.add_argument("--reserved", action="store_true")
    parser.add_argument("--imported-rule", action="store_true")
    parser.add_argument("--older-text")
    parser.add_argument("--other-lineage", action="store_true")
    parser.add_argument("--unapproved-plan", action="store_true")
    parser.add_argument("--reverse-dependencies", action="store_true")
    parser.add_argument("--omit", type=int)
    parser.add_argument("--revise", type=int, action="append", default=[])
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-component-origins-") as temp:
        result = comparison(args, Path(temp))
    print(json.dumps(result, indent=2))
    return not result["published"]


if __name__ == "__main__":
    raise SystemExit(main())
