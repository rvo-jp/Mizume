"""Compare hand-built and generated CRC32C C wrappers using the same upstream code."""

from argparse import ArgumentParser
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from benchmarks.agents.compare import provenance
from benchmarks.compatibility.crc32c import crc32c_adoption as crc
from benchmarks.compatibility.crc32c import crc32c_agent_trials as pilot
from benchmarks.compatibility.crc32c import crc32c_mizume as native
from benchmarks.migration.api_migration import COMPARISON_MODEL
from benchmarks.support import GraphEdits, ROOT


def edit_size(edits):
    return len(json.dumps(edits, separators=(",", ":")).encode())


def wrappers(args, root, dependency, client, mode):
    with pilot.environment(args, root):
        graph = pilot.adopt(args, root, dependency, "mizume")
        state = json.loads(graph.read_bytes())
        release = mode in {"release", "release_exception"}
        settings = {}
        if mode == "manual":
            module, = [int(key) for key, node in state["nodes"].items()
                       if node["kind"] == "module" and node["name"] == "crc32c"]
            public = state["nodes"][str(module)]["exports"]
            draft = GraphEdits(state["revision"], state["next_id"])
            native.add_records(draft, module, public, True)
            edits = [edit for edit in draft.requests[1:] if edit.get("node", {}).get("kind") != "requirement"]
            phase = "addition"
        else:
            symbols = [dict(symbol=native.WIRE), dict(symbol=native.ARCHIVE)]
            if mode in {"exception", "release_exception"}:
                symbols[1]["views"] = [1]
            if release:
                native.git(root, "init", "--quiet")
                approved = native.checkpoint(graph, "Approve the existing CRC32C C API")
                arguments = dict(header="records-source.h", symbols=[entry["symbol"] for entry in symbols],
                                 release=dict(output=crc.LIB, preserve_from="HEAD"))
                before = graph.read_bytes()
                planned = native.request_ok(args.binary, graph, "inspect_c_header", arguments)
                call = planned["byte_pipeline"]["candidate_call"]
                settings = call["arguments"]
                if (call["tool"] != "deliver" or settings["preserve_from"] != approved
                        or settings["revision"] != state["revision"] or graph.read_bytes() != before):
                    raise ValueError("the offer must pin the approved version without editing the graph")
                edits = settings["edits"]
                edits[0]["pipelines"] = symbols
            else:
                edits = [dict(op="export_c_byte_pipelines", header="records-source.h", accumulator=native.EXTEND,
                              pipelines=symbols, retained=True)]
            phase = "exception" if mode in {"exception", "release_exception"} else "addition"
        delivery = native.request_ok(args.binary, graph, "deliver", dict(settings,
            revision=state["revision"], edits=edits, output=crc.LIB, artifact="dylib", receipt="full"))
        if delivery["artifact"]["status"] != "published":
            raise ValueError(("pipeline did not publish", delivery))
        native.verify_declarations(args.checkout, args.binary, graph, records=True)
        grade = client.grade(root / crc.LIB, phase)
        if not grade["accepted"]:
            raise ValueError(("independent C client rejected the wrapper", grade))
        rows = delivery.get("refactorings", [])
        requirements = [item["requirement"] for row in rows for item in row["declared_exports"]
                        if "requirement" in item]
        if mode != "manual" and len(requirements) != 2:
            raise ValueError("both generated bindings need structural contracts")
        generated_checks = [check for row in rows for item in row["declared_exports"]
                            for check in item.get("examples", [])]
        if release and (not generated_checks or any(
                check not in delivery["verified_requirements"] for check in generated_checks)):
            raise ValueError("new C boundaries did not inherit verified results")
        return dict(mode=mode, edit_bytes=edit_size(edits), edits=len(edits), structural_requirements=requirements,
                    derived_examples=generated_checks, saved_examples=len(delivery["verified_requirements"]),
                    independent=grade,
                    changed_nodes=len(delivery["changes"]["added"]) + len(delivery["changes"]["updated"]))


def agent_comparison(args, root, stream):
    recorded, starts = pilot.recorded_stage(args.pilot, root / "accepted", "addition")
    args.dependency = root / "upstream.a"
    args.dependency.write_bytes(pilot.reproducible_archive(
        args.checkout, root / "build", recorded.get("archive_timestamps")))
    args.archive_sha256 = crc.sha(args.dependency.read_bytes())
    if args.archive_sha256 != recorded["archive_sha256"]:
        raise ValueError("dependency archive differs from the one used in the pilot")
    client = pilot.Client(args.checkout, root / "client")
    tool_catalogs = [crc.sha(subprocess.check_output([processor, "tools"], timeout=10))
                     for processor in (args.before, args.binary)]
    treatment = "release" if args.release else "offer" if args.offers else "pipeline"
    config = dict(upstream=crc.UPSTREAM, archive_sha256=args.archive_sha256,
                  pilot_sha256=crc.sha(args.pilot.read_bytes()), baseline_sha256=crc.sha(args.before.read_bytes()),
                  catalogs=dict(zip(("baseline", treatment), tool_catalogs)), model=args.model,
                  repetitions=args.repetitions, seconds_limit=args.seconds, token_limit=args.token_budget,
                  seed=0, environment=provenance(args))
    print(json.dumps(dict(config=config)), file=stream, flush=True)
    pilot.measure_agent_stage(args, client, starts, stream, "addition", treatment,
                              source_controls=not args.offers)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--report", type=Path, help="new JSONL report for the matched agent stage")
    parser.add_argument("--before", type=Path, help="processor from before the pipeline operation")
    parser.add_argument("--z3", type=Path)
    parser.add_argument("--pilot", type=Path, default=ROOT / "docs/measurements/crc32c/crc32c-agent-pilot.jsonl")
    parser.add_argument("--codex", default="codex")
    comparison = parser.add_mutually_exclusive_group()
    comparison.add_argument("--offers", action="store_true", help="compare two processors with the same pipeline edits")
    comparison.add_argument("--release", action="store_true", help="evaluate actionable C delivery and derived checks")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=3)
    args = parser.parse_args()
    for key in ("binary", "checkout", "report", "before", "z3", "pilot"):
        if (value := getattr(args, key)) is not None:
            setattr(args, key, value.resolve())
    if args.report and (not args.before or not args.z3):
        parser.error("an agent comparison requires --before and --z3")
    args.model = COMPARISON_MODEL
    args.seconds, args.token_budget = pilot.BUDGETS
    with TemporaryDirectory(prefix="mizume-crc32c-pipelines-") as folder:
        root = Path(folder).resolve()
        if args.report:
            with args.report.open("x") as stream:
                agent_comparison(args, root, stream)
            return
        dependency = root / "upstream.a"
        dependency.write_bytes(pilot.reproducible_archive(args.checkout, root / "build"))
        client = pilot.Client(args.checkout, root / "client")
        modes = ("release", "release_exception") if args.release else ("manual", "generated", "exception")
        results = {mode: wrappers(args, root / mode, dependency, client, mode) for mode in modes}
        if not args.release and results["manual"]["independent"] != results["generated"]["independent"]:
            raise ValueError("generated and manual wrappers have different external observations")
        print(json.dumps(dict(upstream=crc.UPSTREAM, dependency_sha256=crc.sha(dependency.read_bytes()),
                              mizume_sha256=crc.sha(args.binary.read_bytes()), cases=results), indent=2))


if __name__ == "__main__":
    main()
