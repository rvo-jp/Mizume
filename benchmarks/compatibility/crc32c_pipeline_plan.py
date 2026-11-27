"""Revise one published CRC32C pipeline through an approved, unfinished SPG."""

from argparse import ArgumentParser
import ctypes
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.compatibility import crc32c_adoption as crc
from benchmarks.compatibility import crc32c_agent_trials as pilot
from benchmarks.compatibility import crc32c_mizume as mizume
from benchmarks.compatibility.crc32c_pipelines import wrappers
from benchmarks.migration.api_migration import ROOT
from benchmarks.recovery.literal_repair_replay import call
from benchmarks.native.upstream_abi import output


ALIAS = "crc32c_archive_compat"
ISOLATED = "archive_payload_only"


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


def alias_observations(library, corpus, *, revised):
    image = ctypes.CDLL(str(library))
    arguments = (ctypes.c_uint32, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t)
    alias, archive = (getattr(image, symbol) for symbol in (ALIAS, mizume.ARCHIVE))
    for function in (alias, archive):
        function.argtypes = arguments
        function.restype = ctypes.c_uint32
    mismatches = 0
    for seed, data, split, _ in corpus:
        header, payload = data[:split], data[split:]
        args = (seed, header, len(header), payload, len(payload))
        mismatches += alias(*args) != crc.checksum(seed, data)
        assert archive(*args) == crc.checksum(seed, payload if revised else data)
    return dict(cases=len(corpus), mismatches=mismatches)


def publish_alias(args, graph, client):
    released = state(graph)
    boundary, declaration = export(released, mizume.ARCHIVE)
    alias = released["next_id"]
    edits = [dict(op="insert", node=dict(declaration, symbol=ALIAS))]
    edits.extend(dict(op="insert", node=dict(node, targets=[alias])) for node in released["nodes"].values()
                 if node["kind"] == "requirement" and node["targets"] == [boundary] and node["retained"])
    library = graph.parent / crc.LIB
    with pilot.environment(args, graph.parent):
        checked = mizume.request_ok(args.binary, graph, "deliver", dict(
            revision=released["revision"], edits=edits, artifact="dylib", output=library.name,
        ))
    assert checked["artifact"]["status"] == "published"
    assert client.grade(library, "addition", extra_exports=(ALIAS,))["accepted"]


def plan(args, root, dependency, client):
    old = wrappers(args, root, dependency, client, "release")
    graph = root / pilot.ARTIFACTS["mizume"]
    library = root / crc.LIB
    library.rename(root / ("old-" + crc.LIB))
    if args.isolate_shared:
        publish_alias(args, graph, client)
        shared_library = library.rename(root / ("shared-" + crc.LIB))
        prior_alias_cases = alias_observations(shared_library, client.corpus, revised=False)
        assert prior_alias_cases["mismatches"] == 0
    base = mizume.checkpoint(graph, "Approve released CRC32C pipelines")
    initial = state(graph)
    boundary, declaration = export(initial, mizume.ARCHIVE)
    wire, _ = export(initial, mizume.WIRE)
    source, _ = export(initial, mizume.EXTEND)
    statement = "Process only the archive payload from the original seed"
    operation = dict(op="plan_c_byte_pipeline", symbol=mizume.ARCHIVE, views=[1], statement=statement,
                     example_source=dict(commit=base, entry=source))
    if args.isolate_shared:
        shared = refuse(args.binary, graph, "apply", dict(revision=initial["revision"], edits=[operation]),
                        code="shared_byte_pipeline")
        duplicate_name = initial["nodes"][str(declaration["function"])]["name"]
        bad_name = refuse(args.binary, graph, "apply", dict(revision=initial["revision"],
                          edits=[dict(operation, isolate_as=duplicate_name)]), code="invalid_variant_name")
        operation["isolate_as"] = ISOLATED
    else:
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
        expected_export = dict(declaration, function=selection["function"])
        if args.isolate_shared:
            assert selection["preserved_function"] == declaration["function"]
            assert selection["function"] != declaration["function"]
            selected_nodes = {str(boundary), *(str(key) for key in modified)}
            for key, old_node in initial["nodes"].items():
                if key not in selected_nodes and old_node["kind"] != "module":
                    assert planned["nodes"][key] == old_node, (key, old_node)
            assert export(planned, ALIAS) == export(initial, ALIAS)
        else:
            assert expected_export == declaration and "preserved_function" not in selection
        if (selection["boundary"] != boundary or selection["views"] != [1]
                or modified != {rule, *selection["adjusted_examples"]}
                or not selection["adjusted_examples"]
                or planned["nodes"][str(rule)]["statement"] != statement
                or any(planned["nodes"][str(node)]["targets"] != [boundary] for node in modified)
                or export(planned, mizume.ARCHIVE) != (boundary, expected_export)):
            raise ValueError(("the plan revised an unrelated contract", selection))
        unfinished = refuse(args.binary, graph, "build", dict(artifact="dylib", output=crc.LIB))
        approved = mizume.checkpoint(graph, "Approve payload-only archive processing")
        delivery = dict(revision=receipt["revision"], output=crc.LIB, artifact="dylib",
                        edits=[dict(op="implement_delegation", requirement=rule)],
                        preserve_from=base)
        unapproved = refuse(args.binary, graph, "deliver", delivery)
        wrong_target = refuse(args.binary, graph, "deliver",
                             dict(delivery, plan_from=approved, revise_requirements_for=wire))

        approval = dict(delivery, plan_from=approved, revise_requirements_for=boundary)
        if args.isolate_shared:
            alias_id, alias = export(planned, ALIAS)
            leaking = dict(op="replace", id=alias_id, node=dict(alias, function=selection["function"]))
            wrong_alias = refuse(args.binary, graph, "deliver",
                                 dict(approval, edits=[*delivery["edits"], leaking]), code="conflicting_delegation_requirements")
        released = mizume.request_ok(args.binary, graph, "deliver", approval)
        scope = released["preservation"]["approved_revision_scope"]
        if (released["artifact"]["status"] != "published" or scope["target"] != boundary
                or scope["count"] != len(modified) or released["planned_requirements"]["unchecked"]):
            raise ValueError(("the release did not honor the approved plan", released))
        if export(state(graph), mizume.ARCHIVE) != (boundary, expected_export):
            raise ValueError("the published C entry changed")
        checked = client.grade(library, "exception", extra_exports=(ALIAS,) if args.isolate_shared else ())
        if not checked["accepted"]:
            raise ValueError(("independent consumers rejected the planned release", checked))
    result = dict(original=old, plan=selection, planned_commit=approved, baseline=base,
                  refused=dict(combined=protected, shared=shared, unfinished=unfinished,
                               unapproved=unapproved, wrong_target=wrong_target),
                  released=scope, verified_native=len(released["verified_requirements"]),
                  independent=checked)
    if args.isolate_shared:
        after_alias_cases = alias_observations(library, client.corpus, revised=True)
        assert after_alias_cases["mismatches"] == 0
        result["alias"] = dict(before=prior_alias_cases, after=after_alias_cases)
        result["refused"].update(duplicate_name=bad_name, wrong_alias=wrong_alias)
    return result


def source_routes(arm, routes):
    if arm == "cpp":
        params = "uint32_t seed, const uint8_t* header, size_t header_size, const uint8_t* payload, size_t payload_size"
        call = "seed, header, header_size, payload, payload_size"
        lines = [
            f"static uint32_t whole_record({params}) {{",
            "    return crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size);",
            "}",
        ]
        if "payload_only" in routes.values():
            lines.extend((f"static uint32_t payload_only({params}) {{",
                          "    return crc32c_extend(seed, payload, payload_size);", "}"))
        lines.extend(f'extern "C" uint32_t {symbol}({params}) {{ return {handler}({call}); }}'
                     for symbol, handler in routes.items())
    else:
        params = "seed: u32, header: *const u8, header_size: usize, payload: *const u8, payload_size: usize"
        call = "seed, header, header_size, payload, payload_size"
        lines = [
            f"unsafe fn whole_record({params}) -> u32 {{",
            "    unsafe { crc32c_extend(crc32c_extend(seed, header, header_size), payload, payload_size) }",
            "}",
        ]
        if "payload_only" in routes.values():
            lines.extend(("unsafe fn payload_only(seed: u32, _header: *const u8, _header_size: usize,",
                          "                       payload: *const u8, payload_size: usize) -> u32 {",
                          "    unsafe { crc32c_extend(seed, payload, payload_size) }", "}"))
        for symbol, handler in routes.items():
            lines.extend(("#[unsafe(no_mangle)]",
                          f'pub unsafe extern "C" fn {symbol}({params}) -> u32 {{ unsafe {{ {handler}({call}) }} }}'))
    return "\n".join(lines) + "\n"


def controls(args, root, dependency, client):
    rows = {}
    initial_routes = {symbol: "whole_record" for symbol in (mizume.WIRE, mizume.ARCHIVE, ALIAS)}
    revised_routes = dict(initial_routes, **{mizume.ARCHIVE: "payload_only"})
    leaking_routes = dict(revised_routes, **{ALIAS: "payload_only"})
    for arm in ("cpp", "rust"):
        rows[arm] = {}
        for name, phase, routes in (("addition", "addition", initial_routes),
                                    ("exception", "exception", revised_routes),
                                    ("wrong_alias", "exception", leaking_routes)):
            directory = root / f"{arm}-{name}"
            source = pilot.adopt(args, directory, dependency, arm)
            with source.open("a") as file:
                file.write(source_routes(arm, routes))
            output(*pilot.build_command(arm, phase, extra_exports=(ALIAS,)), cwd=directory)
            image = directory / crc.LIB
            grade = client.grade(image, phase, extra_exports=(ALIAS,))
            assert grade["accepted"], grade
            alias = alias_observations(image, client.corpus, revised=phase == "exception")
            assert bool(alias["mismatches"]) == (name == "wrong_alias"), alias
            rows[arm][name] = dict(independent=grade, alias=alias, accepted=alias["mismatches"] == 0)
    assert rows["cpp"] == rows["rust"]
    return rows


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--isolate-shared", action="store_true", help="also preserve a published alias of the old body")
    args = parser.parse_args()
    args.checkout, args.binary = args.checkout.resolve(), args.binary.resolve()
    args.z3 = None
    with TemporaryDirectory(prefix="mizume-crc32c-byte-plan-") as temporary:
        root = Path(temporary).resolve()
        dependency = root / "upstream.a"
        dependency.write_bytes(pilot.reproducible_archive(args.checkout, root / "build"))
        client = pilot.Client(args.checkout, root / "client")
        result = plan(args, root / "project", dependency, client)
        if args.isolate_shared:
            result["source_control"] = controls(args, root, dependency, client)
            assert result["independent"] == result["source_control"]["cpp"]["exception"]["independent"]
        print(json.dumps(dict(upstream=crc.UPSTREAM, archive_sha256=crc.sha(dependency.read_bytes()),
                              mizume_sha256=crc.sha(args.binary.read_bytes()), **result), indent=2))


if __name__ == "__main__":
    main()
