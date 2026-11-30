"""Prepare and deliver checked-in application components for native tests."""

from hashlib import file_digest
import json
from pathlib import Path
from shutil import copyfile

from benchmarks.support import ROOT, call


def publish_component(binary, graph, component):
    directory = graph.parent
    local = directory / component.name
    copyfile(component, local)
    spec = json.loads(local.read_bytes())
    dependencies = {item["source"]["snapshot"] for item in spec.get("dependencies", [])}
    for snapshot in sorted(dependencies):
        if Path(snapshot).name != snapshot or not snapshot.endswith(".spg.json"):
            raise ValueError(f"invalid standard module filename: {snapshot!r}")
        copyfile(ROOT / "stdlib" / snapshot, directory / snapshot)
    reply, evidence = call(binary, graph, "deliver", dict(
        revision=0, output=component.parent.name,
        edits=[dict(op="assemble_component", component=local.name)],
    ))
    if reply["isError"]:
        raise ValueError(evidence)
    artifact = evidence.get("artifact", {})
    if artifact.get("status") != "published":
        raise ValueError(f"verified artifact was not published: {artifact}")
    with (directory / component.parent.name).open("rb") as executable:
        if artifact.get("sha256") != file_digest(executable, "sha256").hexdigest():
            raise ValueError("published executable differs from the verified artifact")
    return evidence
