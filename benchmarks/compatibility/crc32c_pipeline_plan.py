"""Revise one published CRC32C pipeline through an approved, unfinished SPG."""

from argparse import ArgumentParser
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.compatibility import crc32c_agent_trials as pilot
from benchmarks.compatibility import crc32c_mizume as mizume
from benchmarks.compatibility.crc32c_pipelines import wrappers
from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.literal_repair_replay import call


def state(graph):
    return json.loads(graph.read_bytes())


def export(graph, symbol):
    return next((int(key), node) for key, node in graph["nodes"].items()
                if node["kind"] == "c_export" and node["symbol"] == symbol)


def refuse(binary, graph, tool, arguments, *, code=None):
    before = graph.read_bytes()
    envelope, payload = call(binary, graph, tool, arguments)
    if (not envelope["isError"] or graph.read_bytes() != before
            or (graph.parent / crc.LIB).exists()):
        raise ValueError((tool, "a rejected change affected the release", payload))
    diagnostics = [item["code"] for item in payload["diagnostics"]]
    if code is not None and code not in diagnostics:
        raise ValueError((tool, diagnostics, code))
    return diagnostics


def plan(args, root, dependency, client):
    old = wrappers(args, root, dependency, client, "release")
    graph = root / pilot.ARTIFACTS["mizume"]
    library = root / crc.LIB
    library.rename(root / ("old-" + crc.LIB))
    base = mizume.checkpoint(graph, "Approve released CRC32C pipelines")
    initial = state(graph)
    boundary, declaration = export(initial, mizume.ARCHIVE)
    wire, _ = export(initial, mizume.WIRE)
    source, _ = export(initial, mizume.EXTEND)
    statement = "Process only the archive payload from the original seed"
    operation = dict(op="plan_c_byte_pipeline", symbol=mizume.ARCHIVE, views=[1], statement=statement,
                     example_source=dict(commit=base, entry=source))
    aliases = root.with_name(root.name + "-alias")
    aliases.mkdir()
    aliased = aliases / graph.name
    aliased.write_bytes(graph.read_bytes())
    alias = dict(declaration, symbol="alternate_archive_record")
    mizume.request_ok(args.binary, aliased, "apply", dict(revision=initial["revision"],
        edits=[dict(op="insert", node=alias)]))
    shared = refuse(args.binary, aliased, "apply", dict(revision=state(aliased)["revision"],
                    edits=[operation]), code="shared_byte_pipeline")

    with pilot.environment(args, root):
        protected = refuse(args.binary, graph, "deliver", dict(revision=initial["revision"],
                           edits=[operation], artifact="dylib", output=crc.LIB),
                           code="invalid_pipeline_plan")
        receipt = mizume.request_ok(args.binary, graph, "apply", dict(
            revision=initial["revision"], edits=[operation]))
        selection = receipt["refactorings"][0]["pipeline_plan"]
        planned = state(graph)
        rule = selection["requirement"]
        modified = {int(key) for key, node in initial["nodes"].items()
                    if node["kind"] == "requirement" and planned["nodes"][key] != node}
        if (selection["boundary"] != boundary or selection["views"] != [1]
                or modified != {rule, *selection["adjusted_examples"]}
                or not selection["adjusted_examples"]
                or planned["nodes"][str(rule)]["statement"] != statement
                or any(planned["nodes"][str(node)]["targets"] != [boundary] for node in modified)
                or export(planned, mizume.ARCHIVE) != (boundary, declaration)):
            raise ValueError(("the plan revised an unrelated contract", selection))
        unfinished = refuse(args.binary, graph, "build", dict(artifact="dylib", output=crc.LIB))
        approved = mizume.checkpoint(graph, "Approve payload-only archive processing")
        delivery = dict(revision=receipt["revision"], output=crc.LIB, artifact="dylib",
                        edits=[dict(op="implement_delegation", requirement=rule)],
                        preserve_from=base)
        unapproved = refuse(args.binary, graph, "deliver", delivery)
        wrong_target = refuse(args.binary, graph, "deliver",
                             dict(delivery, plan_from=approved, revise_requirements_for=wire))

        released = mizume.request_ok(args.binary, graph, "deliver", dict(
            delivery, plan_from=approved, revise_requirements_for=boundary))
        scope = released["preservation"]["approved_revision_scope"]
        if (released["artifact"]["status"] != "published" or scope["target"] != boundary
                or scope["count"] != len(modified) or released["planned_requirements"]["unchecked"]):
            raise ValueError(("the release did not honor the approved plan", released))
        if export(state(graph), mizume.ARCHIVE) != (boundary, declaration):
            raise ValueError("the published C entry changed")
        checked = client.grade(library, "exception")
        if not checked["accepted"]:
            raise ValueError(("independent consumers rejected the planned release", checked))
    return dict(original=old, plan=selection, planned_commit=approved, baseline=base,
                refused=dict(combined=protected, shared=shared, unfinished=unfinished,
                             unapproved=unapproved, wrong_target=wrong_target),
                released=scope, verified_native=len(released["verified_requirements"]),
                independent=checked)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    args = parser.parse_args()
    args.checkout, args.binary = args.checkout.resolve(), args.binary.resolve()
    args.z3 = None
    with TemporaryDirectory(prefix="mizume-crc32c-byte-plan-") as temporary:
        root = Path(temporary).resolve()
        dependency = root / "upstream.a"
        dependency.write_bytes(pilot.reproducible_archive(args.checkout, root / "build"))
        client = pilot.Client(args.checkout, root / "client")
        result = plan(args, root / "project", dependency, client)
        print(json.dumps(dict(upstream=crc.UPSTREAM, archive_sha256=crc.sha(dependency.read_bytes()),
                              mizume_sha256=crc.sha(args.binary.read_bytes()), **result), indent=2))


if __name__ == "__main__":
    main()
