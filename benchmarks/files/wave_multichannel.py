"""Check an explicit six-channel packing operation on a real recording."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
from struct import unpack_from
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch
import wave

from benchmarks.files.wave_shared_layout import PCM_FIELDS, build, field_layout, reference, writer
from benchmarks.support import call, git

LAYOUTS = {"rear": 0x3f, "side": 0x60f}
USAGE = "Usage: wav-wrap-surround --layout rear|side INPUT OUTPUT 6 RATE BITS\n"
# Channel bit numbers from WAVEFORMATEXTENSIBLE, kept independent of the application codes.
EXPECTED_CHANNEL_POSITIONS = {
    "rear": (0, 1, 2, 3, 4, 5),
    "side": (0, 1, 2, 3, 9, 10),
}
INPUT_SHA256 = "320f176771a3dfe82d852768ef1e2292bedc6e56729f9967e06ff2f3a1134e64"


def expected_mask(layout):
    return sum(1 << position for position in EXPECTED_CHANNEL_POSITIONS[layout])


def surround_component(layout_codes):
    spec = writer(field_layout(PCM_FIELDS), True)
    nodes = spec["nodes"]
    for case in range(123, 130):
        del nodes[str(case)]
    next_id = max(map(int, nodes)) + 1

    def node(kind, **fields):
        nonlocal next_id
        identifier = next_id
        next_id += 1
        nodes[str(identifier)] = dict(kind=kind, **fields)
        return identifier

    variants = [node("choice_variant", name=name, code=mask) for name, mask in layout_codes.items()]
    layouts = node("choice_type", name="surround_layout", variants=variants)
    selected = node("parameter", name="layout", ty={"choice": layouts})
    mask = node("choice_code", value=node("read", binding=selected))
    nodes["40"]["fields"].append(dict(offset=40, format="u32_le", value=node("size_from_u32", value=mask)))
    nodes["46"]["value"] = 6
    nodes["47"]["op"] = "size_equal"
    nodes["120"]["params"].append(selected)
    nodes["121"]["choice"] = dict(parameter=selected, option="--layout")
    nodes["121"]["help"] = USAGE
    payload = b"0123456789abcdefghiJKLMNOPQRSTUVWXYZ"
    assert len(payload) == 36
    for name in EXPECTED_CHANNEL_POSITIONS:
        node("requirement", statement=f"Preserve PCM and publish the declared {name} channel positions",
             targets=[spec["entry"]], retained=True,
             exit_code=0, argv=["--layout", name, "input", "output", "6", "96000", "24"],
             streams=dict(stdout="", stderr=""),
             files=dict(setup={"input": list(payload), "output": "previous"}, expect={
                 "output": list(reference(payload, 6, 96000, 24, True, speaker_mask=expected_mask(name))),
             }))
    node("requirement", statement="Reject an incomplete six-channel frame and preserve prior output",
         targets=[spec["entry"]], retained=True,
         exit_code=65, argv=["--layout", "rear", "input", "output", "6", "96000", "24"],
         streams=dict(stdout="", stderr='{"error":"partial_frame"}\n'),
         files=dict(setup={"input": list(payload[:-1]), "output": "previous"},
                    expect={"output": "previous"}))
    node("requirement", statement="Reject a stereo input with declared six-channel positions",
         targets=[spec["entry"]], retained=True,
         exit_code=65, argv=["--layout", "side", "input", "output", "2", "96000", "24"],
         streams=dict(stdout="", stderr='{"error":"invalid_pcm_format"}\n'),
         files=dict(setup={"output": "previous"}, expect={"output": "previous"}))
    for label, switches in (("missing", []), ("unknown", ["--layout", "unspecified"])):
        node("requirement", statement=f"Reject a {label} speaker layout without writing output",
             targets=[spec["entry"]], retained=True, exit_code=64,
             argv=[*switches, "input", "output", "6", "96000", "24"],
             streams=dict(stdout="", stderr=USAGE),
             files=dict(setup={"output": "previous"}, expect={"output": "previous"}))
    return spec


def confirm(program, folder, source):
    source_bytes = source.read_bytes()
    if sha256(source_bytes).hexdigest() != INPUT_SHA256:
        raise ValueError("the recording must match the pinned source")
    if source_bytes[12:20] != b"fmt (\0\0\0" or unpack_from("<I", source_bytes, 40)[0] != expected_mask("rear"):
        raise ValueError("the source must declare the rear 5.1 channel order")
    with wave.open(BytesIO(source_bytes)) as decoded:
        shape = decoded.getparams()[:4]
        channels, width, rate, frames = shape
        pcm = decoded.readframes(frames)
    raw = folder / "samples.pcm"
    raw.write_bytes(pcm)
    result = {}
    for layout in EXPECTED_CHANNEL_POSITIONS:
        declared_mask = expected_mask(layout)
        expected = reference(pcm, channels, rate, width * 8, True, speaker_mask=declared_mask)
        digests = {}
        for mode, given, stdin in (("file", raw, None), ("pipe", "-", pcm)):
            output = folder / f"{layout}-{mode}.wav"
            execution = run([program, "--layout", layout, given, output, "6", str(rate), str(width * 8)],
                            input=stdin, capture_output=True, timeout=15)
            if (execution.returncode, execution.stdout, execution.stderr) != (0, b"", b""):
                raise ValueError(execution)
            actual = output.read_bytes()
            if actual != expected or unpack_from("<I", actual, 40)[0] != declared_mask:
                raise ValueError(f"incorrect {layout} WAVE")
            with wave.open(BytesIO(actual)) as decoded:
                if decoded.getparams()[:4] != shape or decoded.readframes(frames + 1) != pcm:
                    raise ValueError("independent decoder recovered different audio")
            digests[mode] = sha256(expected).hexdigest()
        result[layout] = dict(mask=declared_mask, sha256=digests)
    return dict(input_sha256=INPUT_SHA256, pcm_sha256=sha256(pcm).hexdigest(), pcm_bytes=len(pcm),
                frames=frames, outputs=result)


def check_prior_approval(compiler, program, swapped):
    folder = program.parent
    graph = folder / "program.spg.json"
    before = graph.read_bytes()
    approved_binary = program.read_bytes()
    snapshot = json.loads(before)
    git(folder, "init", "--quiet", "-b", "main")
    git(folder, "add", "--", graph.name)
    git(folder, "commit", "--quiet", "-m", "Approve the rear and side channel positions")
    approved = git(folder, "rev-parse", "HEAD").stdout.strip()

    edits = []
    for identifier, definition in snapshot["nodes"].items():
        if definition["kind"] == "choice_variant" and definition["name"] in swapped:
            edits.append(dict(op="replace", id=int(identifier),
                              node=dict(definition, code=swapped[definition["name"]])))
        if (definition["kind"] == "requirement" and definition.get("exit_code") == 0
                and definition.get("argv", [])[:1] == ["--layout"]):
            identifier = int(identifier)
            old = definition["files"]["expect"]["output"]
            wrong = swapped[definition["argv"][1]].to_bytes(4, "little")
            files = dict(definition["files"], expect={"output": old[:40] + list(wrong) + old[44:]})
            edits.append(dict(op="set_requirement_retained", id=identifier, retained=False))
            edits.append(dict(op="replace", id=identifier, node=dict(definition, files=files)))
    if len(edits) != 6:
        raise ValueError("exercise two layout variants and their two stored expectations")

    policy = folder / "approved-release.json"
    policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=approved)))
    request = dict(revision=snapshot["revision"], edits=edits, output="changed-layout")
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        rejected, evidence = call(compiler, graph, "deliver", request)
    issue = next((d for d in evidence.get("diagnostics", [])
                  if d["code"] == "release_preservation_failed"), None)
    if (not rejected["isError"] or issue is None or graph.read_bytes() != before
            or program.read_bytes() != approved_binary or (folder / request["output"]).exists()):
        raise ValueError(evidence)

    # The candidate updates its own expectations as well as its implementation.
    # Publishing without the independent policy shows why the old rules matter.
    with patch.dict(os.environ):
        os.environ.pop("MIZUME_RELEASE_POLICY", None)
        accepted, local = call(compiler, graph, "deliver", request)
    if accepted["isError"] or local["artifact"]["status"] != "published":
        raise ValueError(local)
    bad = folder / request["output"]
    result = folder / "witness.wav"
    launch = run([bad, "--layout", "rear", "-", result, "6", "96000", "24"], input=bytes(18),
                 capture_output=True, timeout=15)
    if launch.returncode or unpack_from("<I", result.read_bytes(), 40)[0] != expected_mask("side"):
        raise ValueError("unprotected candidate did not have the intended regression")
    checks = issue["release_preservation"]["checks"]
    regressions = checks["baseline_comparison"]["regression"]
    if regressions != 2:
        raise ValueError("expected the release gate to detect both approved output regressions")
    return dict(code=issue["code"], observed_regressions=regressions,
                original_graph_and_artifact_preserved=True, unprotected_candidate_published=True)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("input", type=Path)
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    with TemporaryDirectory(prefix="mizume-surround-") as temporary:
        folder = Path(temporary).resolve()
        program, count = build(compiler, folder, "wav-wrap-surround", surround_component(LAYOUTS))
        result = confirm(program, folder, args.input.resolve())
        swapped = {"rear": LAYOUTS["side"], "side": LAYOUTS["rear"]}
        wrong = build(compiler, folder, "wrong-surround", surround_component(swapped), reject=True)
        release_protection = check_prior_approval(compiler, program, swapped)
        result.update(retained=count, swapped_layout_failures=wrong,
                      artifact_sha256=sha256(program.read_bytes()).hexdigest(),
                      approved_revision=release_protection)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
