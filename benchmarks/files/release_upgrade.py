"""Replay the reviewed release-diff migration from the published v0.7.0 graph."""

from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
from shutil import copyfile
from subprocess import PIPE, run

from benchmarks.support import ROOT, call, git


BASELINE = "8109c4aa5028855a3758cd50adf4ef527cec22fa"
FORWARD = "dcb659f60d9d7073b17c2cb0af6b336807a26931"
APPROVED_SPG = "a8a4ffa561ab92ebcf0566a6dc20a576b0d42315a5d7088162303b64bc10c63e"
COMPONENT = "apps/release-diff/diff.component.json"
MODULE = "source_tar"


def tracked(commit, filename):
    return run(["git", "--no-replace-objects", "show", f"{commit}:{filename}"], cwd=ROOT,
               stdout=PIPE, check=True).stdout


def checked(binary, graph, tool, args):
    reply, value = call(binary, graph, tool, args)
    if reply["isError"]:
        raise ValueError(value)
    return value


def assemble(binary, data, name, commit):
    work = data / name
    work.mkdir()
    archive = data / f"{name}-modules"
    archive.mkdir()
    component = tracked(commit, COMPONENT)
    (data / f"{name}.component.json").write_bytes(component)
    (work / "diff.component.json").write_bytes(component)
    dependencies = json.loads(component)["dependencies"]
    pins = {}
    for dependency in dependencies:
        pin = dependency["source"]
        snapshot = pin["snapshot"]
        body = tracked(commit, f"stdlib/{snapshot}")
        (work / snapshot).write_bytes(body)
        (archive / snapshot).write_bytes(body)
        pins[dependency["module"]] = pin
    graph = work / "application.spg.json"
    checked(binary, graph, "apply", {
        "revision": 0, "edits": [dict(op="assemble_component", component="diff.component.json")],
    })
    copyfile(graph, data / f"{name}.spg.json")
    return pins


def upgrade(binary, work):
    work.mkdir(mode=0o700)
    data = work / "data"
    data.mkdir()
    prior = assemble(binary, data, "approved", BASELINE)
    forward = assemble(binary, data, "forward", FORWARD)
    # The planner reads these two fixed module sets.
    (data / "approved-modules").rename(data / "old-modules")
    (data / "forward-modules").rename(data / "new-modules")
    graph = work / "release.spg.json"
    copyfile(data / "approved.spg.json", graph)
    before = graph.read_bytes()
    if sha256(before).hexdigest() != APPROVED_SPG:
        raise ValueError("the baseline did not reproduce the published SPG")
    git(work, "init", "--quiet", "--template=")
    git(work, "add", graph.name)
    git(work, "commit", "--quiet", "-m", "Approve the frozen v0.7.0 release-diff SPG")
    approved = git(work, "rev-parse", "HEAD").stdout.strip()
    copyfile(data / "old-modules/source_tar.spg.json", work / "source_tar.spg.json")
    copyfile(data / "new-modules/source_tar.spg.json", work / "source_tar_new.spg.json")
    module_edit = {"op": "update_module", "module": MODULE, "from": prior[MODULE],
                   "to": {**forward[MODULE], "snapshot": "source_tar_new.spg.json"}}
    (data / "module-edit.json").write_text(json.dumps(module_edit))
    migrated = work / "module-updated.spg.json"
    copyfile(graph, migrated)
    checked(binary, migrated, "apply", dict(revision=1, edits=[module_edit]))
    copyfile(migrated, data / "module-updated.spg.json")
    env = {**os.environ, "MIZUME_RELEASE_UPGRADE_SNAPSHOTS": str(data)}
    run(["cargo", "test", "--locked", "--bin", "mizume",
         "component::upgrade_rehearsal::emit_release_upgrade", "--", "--exact", "--ignored"],
        cwd=ROOT, env=env, stdout=PIPE, check=True)
    edits = json.loads((data / "plan.json").read_bytes())
    if len(edits) != 240:
        raise ValueError("the reviewed migration must fit the original 240-edit transaction")
    overview = checked(binary, graph, "overview", {"include_snapshot_sha256": True})
    if graph.read_bytes() != before or overview["revision"] != 1:
        raise ValueError("the approved release SPG changed before migration")
    delivery = checked(binary, graph, "deliver", {
        "revision": overview["revision"], "snapshot_sha256": overview["snapshot_sha256"],
        "edits": edits, "output": "release-diff", "preserve_from": approved, "receipt": "summary",
    })
    checks = delivery["preservation"]["checks"]
    if (checks["old_examples"]["passed"], checks["old_examples"]["not_run"],
            checks["old_rules"]["passed"]) != (6, 0, 1):
        raise ValueError(checks)
    after = graph.read_bytes()
    snapshot = json.loads(after)
    if snapshot["entry"] != json.loads(before)["entry"] or snapshot["nodes"] != json.loads(
        (data / "expected-nodes.json").read_bytes()
    ):
        raise ValueError("the resulting graph differs from the reviewed plan")
    digest = sha256((work / "release-diff").read_bytes()).hexdigest()
    if digest != delivery["artifact"]["sha256"]:
        raise ValueError("the artifact does not match its receipt")

    rule_id = "3029"
    rule = snapshot["nodes"][rule_id]
    for read in rule["file_read_limits"]:
        if read["max_bytes"] == 8 << 20:
            read["max_bytes"] = 32 << 20
    review = checked(binary, graph, "overview", {"include_snapshot_sha256": True})
    reply, rejected = call(binary, graph, "deliver", {
        "revision": review["revision"], "snapshot_sha256": review["snapshot_sha256"],
        "edits": [dict(op="set_requirement_retained", id=int(rule_id), retained=False),
                  dict(op="replace", id=int(rule_id), node=rule)],
        "output": "forbidden", "preserve_from": approved, "receipt": "summary",
    })
    if (not reply["isError"] or rejected["diagnostics"][0]["code"] != "release_preservation_failed"
            or graph.read_bytes() != after or (work / "forbidden").exists()
            or sha256((work / "release-diff").read_bytes()).hexdigest() != digest):
        raise ValueError(rejected)
    return dict(baseline=BASELINE, forward=FORWARD, edits=len(edits), entry=snapshot["entry"],
                retention=checks, release_sha256=digest, relaxed_limit_rejected=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mizume", type=lambda filename: Path(filename).resolve(strict=True))
    parser.add_argument("workspace", type=lambda filename: Path(filename).absolute())
    args = parser.parse_args()
    print(json.dumps(upgrade(args.mizume, args.workspace), indent=2))
