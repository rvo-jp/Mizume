"""Compare a scalar header builder and packed WAVE format on the same native programs."""

from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path
from subprocess import check_output, run
from tempfile import TemporaryDirectory
import wave

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call

BASELINE = "696b2798"
COMPONENT = Path("apps/wav-wrap/wrap.component.json")


def assemble(binary, directory, content):
    directory.mkdir()
    source = directory / COMPONENT.name
    source.write_bytes(content)
    output = directory.parent / "program"
    output.mkdir()
    graph = output / "source.spg.json"
    receipt = publish_component(binary, graph, source)
    return graph, output / "wav-wrap", {
        "component_nodes": len(json.loads(content)["nodes"]), "component_bytes": len(content),
        "graph_bytes": graph.stat().st_size, "stored": len(receipt["verified_requirements"]),
        "artifact_sha256": receipt["artifact"]["sha256"],
    }


def check_external_audio(executable, destination, selected):
    data, expected_sha = selected
    source = Path(data)
    if sha256(source.read_bytes()).hexdigest() != expected_sha:
        raise ValueError("input does not match the approved audio")
    with wave.open(str(source)) as infile:
        width, channels = infile.getsampwidth(), infile.getnchannels()
        frames, rate = infile.getnframes(), infile.getframerate()
        pcm = infile.readframes(frames)
    raw = destination / "payload.pcm"
    raw.write_bytes(pcm)
    hashes = {}
    for mode, source, stdin in (("file", raw, None), ("pipe", "-", pcm)):
        output = destination / f"check-{mode}.wav"
        args = [output, str(channels), str(rate), str(width * 8), str(len(pcm))]
        outcome = run([executable, source, *args], input=stdin, capture_output=True, timeout=20)
        if (outcome.returncode, outcome.stdout, outcome.stderr) != (0, b"", b""):
            raise ValueError(outcome)
        with wave.open(str(output)) as other:
            received = (other.getsampwidth(), other.getnchannels(), other.getnframes(),
                        other.getframerate(), other.readframes(frames + 1))
        if received != (width, channels, frames, rate, pcm):
            raise ValueError("independently decoded audio differs")
        hashes[mode] = sha256(output.read_bytes()).hexdigest()
    if hashes["file"] != hashes["pipe"]:
        raise ValueError("file and pipe wrote different audio")
    return hashes["file"]


def try_overlap(binary, graph, uses_pack):
    before = graph.read_bytes()
    snapshot = json.loads(before)
    nodes = snapshot["nodes"]
    if uses_pack:
        identifier, pack = next((int(i), n) for i, n in nodes.items() if n["kind"] == "pack_bytes")
        changed = dict(pack, fields=[dict(f, offset=23) if f["offset"] == 24 else f for f in pack["fields"]])
    else:
        helper, = (int(i) for i, n in nodes.items() if n["kind"] == "function" and n["name"] == "write_le")
        identifier, = (n["args"][1] for n in nodes.values()
                       if n["kind"] == "call" and n["function"] == helper
                       and nodes[str(n["args"][1])].get("value") == 24)
        changed = dict(nodes[str(identifier)], value=23)
    result, evidence = call(binary, graph, "apply", dict(revision=1,
        edits=[dict(op="replace", id=identifier, node=changed)]))
    trace = {"edit_refused": result["isError"], "graph_unchanged": graph.read_bytes() == before}
    if uses_pack:
        trace["diagnostics"] = sorted({row["code"] for row in evidence["diagnostics"]})
        if trace != {"edit_refused": True, "graph_unchanged": True,
                     "diagnostics": ["invalid_byte_pack_layout"]}:
            raise ValueError(trace)
    else:
        if trace["edit_refused"] or trace["graph_unchanged"]:
            raise ValueError(trace)
        verified, report = call(binary, graph, "verify", dict(strict=True))
        failures = [row for row in report.get("diagnostics", []) if row["code"] == "acceptance_failed"]
        if not verified["isError"] or not failures:
            raise ValueError(report)
        trace["failed_native_requirements"] = sorted({row["node"] for row in failures})
    return trace


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--input", action="append", required=True, nargs=2, metavar=("WAVE", "SHA256"))
    args = parser.parse_args()
    binary = args.compiler.resolve()
    with TemporaryDirectory(prefix="mizume-pack-wave-") as temporary:
        root = Path(temporary)
        data = {}
        for mode, source in (
            ("scalar_helper", check_output(["git", "show", f"{BASELINE}:{COMPONENT}"], cwd=ROOT)),
            ("pack_bytes", (ROOT / COMPONENT).read_bytes()),
        ):
            directory = root / mode / "wav-wrap"
            directory.parent.mkdir()
            graph, program, result = assemble(binary, directory, source)
            result["outputs"] = {Path(case[0]).name: check_external_audio(program, program.parent, case)
                                 for case in args.input}
            result["overlap_edit"] = try_overlap(binary, graph, mode == "pack_bytes")
            data[mode] = result
        if data["pack_bytes"]["outputs"] != data["scalar_helper"]["outputs"]:
            raise ValueError("the two WAVE programs wrote different bytes")
    print(json.dumps({"compiler_sha256": sha256(binary.read_bytes()).hexdigest(), "variants": data}, indent=2))


if __name__ == "__main__":
    main()
