"""Compare PNG framing with the same CRC on three Mizume representations."""

from argparse import ArgumentParser
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from subprocess import check_output
from tempfile import TemporaryDirectory, TemporaryFile

from benchmarks.files.components import publish_component
from benchmarks.files.png_chunks import COMPONENT, check, controls, digest, reference
from benchmarks.native.native_process import measured
from benchmarks.support import GraphEdits, ROOT


def fixed_batch(source):
    """Keep the byte-by-byte state machine, executing it in one fixed block callback."""
    component = json.loads(source)
    nodes = component["nodes"]
    outer = next(node for node in nodes.values() if node["kind"] == "fold_file")
    invocation = nodes[str(outer["update"])]
    step = invocation["function"]
    byte = outer.pop("byte")
    nodes[str(byte)].update(name="span", ty="byte_view")
    outer["block"] = dict(binding=byte, width=8192)
    state_ty = nodes[str(outer["state"])]["ty"]
    error = next((int(id), node) for id, node in nodes.items()
                 if node["kind"] == "record_field" and node["name"] == "error")
    choice = error[1]["ty"]["choice"]
    ok = next(int(id) for id, node in nodes.items()
              if node["kind"] == "choice_variant" and node["name"] == "ok")

    first = max(map(int, nodes)) + 1
    g = GraphEdits(next_id=first)
    state = g.node("parameter", name="seed", ty=state_ty)
    view = g.node("parameter", name="span", ty="byte_view")
    updated = g.node("let", name="state", ty=state_ty, value=g.read(state))
    index = g.node("parameter", name="index", ty="size")
    data = g.node("view_byte", view=g.read(view), index=g.read(index))
    change = g.node("call", function=step, args=[g.read(updated), data])
    store = g.node("set", binding=updated, value=change)
    diagnostic = g.node("record_get", value=g.read(updated), field=error[0])
    condition = g.node("choice_is", value=diagnostic, choice=choice, variant=ok)
    step_if_valid = g.node("if", condition=condition,
                           then_block=g.node("block", statements=[store]),
                           else_block=g.node("block", statements=[]))
    iterate = g.node("for_range", index=index, start=g.node("size", value=0),
                     end=g.node("view_len", view=g.read(view)),
                     body=g.node("block", statements=[step_if_valid]))
    invocation["function"] = g.node(
        "function", name="consume_png_window", params=[state, view], returns=state_ty,
        body=g.node("block", statements=[updated, iterate]), result=g.read(updated))
    nodes.update({str(id): edit["node"] for id, edit in enumerate(g.requests[1:], first)})
    return component


def deliver_variant(compiler, root, name, component):
    variant = root / name
    sources = variant / "source/png-chunks"
    sources.mkdir(parents=True)
    spec = sources / COMPONENT.name
    spec.write_text(component)
    result = publish_component(compiler, variant / "program.spg.json", spec)
    return variant / "png-chunks", len(result["verified_requirements"])


def trials(programs, source, expected, rounds):
    rows = []
    names = list(programs)
    for round in range(rounds + 1):
        start = round % len(names)
        for name in names[start:] + names[:start]:
            with TemporaryFile() as output, TemporaryFile() as errors:
                command = [*programs[name], source]
                status, usage = measured(command, stdout=output, stderr=errors, timeout=45)
                output.seek(0)
                errors.seek(0)
                assert status == 0 and not errors.read() and json.load(output) == expected, command
            if round:
                rows.append(dict(round=round, program=name,
                                 cpu_seconds=usage["user_seconds"] + usage["system_seconds"],
                                 wall_seconds=usage["wall_ns"] / 1e9, rss_bytes=usage["max_rss_bytes"]))
    summary = {
        name: {field: median(row[field] for row in rows if row["program"] == name)
               for field in ("cpu_seconds", "wall_seconds", "rss_bytes")}
        for name in names
    }
    return dict(medians=summary, trials=rows)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rust", type=Path, required=True)
    parser.add_argument("--byte-revision", required=True)
    parser.add_argument("--span-revision")
    parser.add_argument("--input", nargs=2, action="append", metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--rounds", type=int, default=9)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("rounds must be positive")
    def component_at(revision):
        return check_output(
            ["git", "show", f"{revision}:apps/png-chunks/png.component.json"], cwd=ROOT, text=True)

    byte = component_at(args.byte_revision)
    variants = {
        "mizume_byte": byte,
        "mizume_fixed_batch": json.dumps(fixed_batch(byte)),
    }
    if args.span_revision:
        variants["mizume_requested_spans"] = component_at(args.span_revision)
        variants["mizume_sliced_crc"] = COMPONENT.read_text()
    else:
        variants["mizume_requested_spans"] = COMPONENT.read_text()
    compiler = args.binary.resolve(strict=True)
    rust = args.rust.resolve(strict=True)
    with TemporaryDirectory(prefix="mizume-png-framing-") as temporary:
        root = Path(temporary)
        builds = {name: deliver_variant(compiler, root, name, program)
                  for name, program in variants.items()}
        programs = {name: [program] for name, (program, _) in builds.items()}
        programs.update(rust_table=[rust, "--table"], rust_crc32fast=[rust])
        fixture = root / "case.png"
        for data in controls().values():
            expectation = reference(BytesIO(data))
            fixture.write_bytes(data)
            for program, *flags in programs.values():
                check(program, fixture, expectation, arguments=flags)
                check(program, "-", expectation, input=data, arguments=flags)
        reports = []
        for filename, proof in args.input:
            source = Path(filename).resolve(strict=True)
            if digest(source) != proof:
                parser.error(f"the input {source.name} does not match the approved SHA-256")
            with source.open("rb") as file:
                expected = reference(file)
            assert expected[0] == 0, expected
            for program, *flags in programs.values():
                with source.open("rb") as file:
                    check(program, "-", expected, stdin=file, arguments=flags)
            reports.append(dict(source=source.name, bytes=source.stat().st_size, sha256=proof,
                                **expected[1], **trials(programs, source, expected[1], args.rounds)))
        result = dict(compiler_sha256=digest(compiler), controls=list(controls()),
                      spg_nodes={name: len(json.loads(s)["nodes"]) for name, s in variants.items()},
                      native_cases={name: result for name, (_, result) in builds.items()},
                      programs={name: digest(command[0]) for name, command in programs.items()},
                      inputs=reports)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
