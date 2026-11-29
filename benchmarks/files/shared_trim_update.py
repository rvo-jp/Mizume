"""Replay the same library change for two existing native file applications."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.files.module_import_runtime import version_file
from benchmarks.support import call

OLD = "eee9bbe1"
NEW = "302f8452"
PRODUCTS = {"line-trim": ("trim", 10), "line-uniq": ("uniq", 14)}


def checked_call(binary, graph, tool, args):
    reply, result = call(binary, graph, tool, args)
    if reply["isError"]:
        raise ValueError(result)
    return result


def module_pin(binary, snapshot):
    body = checked_call(binary, snapshot, "overview", dict(view="module_pin", module="ascii"))
    return dict(snapshot=snapshot.name, scope=body["scope"], sha256=body["sha256"])


def update(elder, successor):
    return dict(op="update_module", module="ascii", **{"from": elder, "to": successor})


def deliver(binary, graph, output, revision, edit):
    return checked_call(binary, graph, "deliver", dict(output=output, revision=revision, edits=[edit]))


def verify_program(binary, directory, product, stem, expected):
    directory.mkdir()
    component = f"{stem}.component.json"
    for source in (f"apps/{product}/{component}", "stdlib/text.spg.json", "stdlib/io.spg.json"):
        (directory / Path(source).name).write_bytes(version_file(OLD, source))
    graph = directory / "project.spg.json"
    initial = deliver(binary, graph, product, 0, dict(op="assemble_component", component=component))
    if len(initial["verified_requirements"]) != expected:
        raise ValueError(initial)
    before = graph.read_bytes()
    artifact_before = sha256((directory / product).read_bytes()).hexdigest()
    original = json.loads(before)

    old_pin = module_pin(binary, directory / "text.spg.json")
    latest = directory / "updated.spg.json"
    latest.write_bytes(version_file(NEW, "stdlib/text.spg.json"))
    new_pin = module_pin(binary, latest)
    defective = directory / "defective.spg.json"
    defective.write_bytes(latest.read_bytes())
    definition = json.loads(defective.read_bytes())
    nodes = definition["nodes"]
    # The two bound checks in ascii.is_content define whether space is retained.
    bounds = [2713, 2715]
    assert all(nodes[str(node)] == {"kind":"i32","value":32} for node in bounds)
    checked_call(binary, defective, "apply", dict(revision=definition["revision"], edits=[
        dict(op="replace",id=node,node=dict(kind="i32",value=33)) for node in bounds
    ]))
    defect_pin = module_pin(binary, defective)
    failed_artifact = directory / "failed"
    envelope, refused = call(binary, graph, "deliver", dict(
        revision=1, edits=[update(old_pin, defect_pin)], output=failed_artifact.name,
    ))
    diagnostics = [item["code"] for item in refused.get("diagnostics", [])] if envelope["isError"] else []
    if not diagnostics or not any("acceptance" in item for item in refused["diagnostics"]):
        raise ValueError(refused)
    if (failed_artifact.exists() or before != graph.read_bytes() or
        artifact_before != sha256((directory / product).read_bytes()).hexdigest()):
        raise ValueError("a failed change modified the published application")

    released = deliver(binary, graph, f"{product}-updated", 1, update(old_pin, new_pin))
    changed = json.loads(graph.read_bytes())
    requirements = {key: node for key,node in original["nodes"].items() if node["kind"] == "requirement"}
    if (changed["entry"] != original["entry"] or
        any(changed["nodes"][key] != node for key,node in requirements.items()) or
        released["verified_requirements"] != initial["verified_requirements"]):
        raise ValueError("the module update changed a consumer's required behavior or identity")
    receipt, = [item["updated_module"] for item in released["refactorings"] if "updated_module" in item]
    return dict(
        verified=len(released["verified_requirements"]), original_entry=original["entry"],
        original_nodes=len(original["nodes"]), final_nodes=len(changed["nodes"]),
        updated_module=receipt, refused_diagnostics=diagnostics,
    )


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    with TemporaryDirectory(prefix="mizume-trim-update-") as d:
        root = Path(d)
        apps = {product: verify_program(binary, root / product, product, *settings)
                for product, settings in PRODUCTS.items()}
    args.report.write_text(json.dumps(dict(before=OLD, after=NEW, apps=apps), indent=2) + "\n")


if __name__ == "__main__":
    main()
