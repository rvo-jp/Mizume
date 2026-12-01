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

from benchmarks.files.wave_shared_layout import (
    PCM_FIELDS, build, field_layout, invoke, pcm_peak, reader, reference, writer,
)
from benchmarks.support import call, git

LAYOUTS = {"rear": 0x3f, "side": 0x60f}
MASK_IN_EXTENSION = 4
USAGE = "Usage: wav-wrap-surround --layout rear|side INPUT OUTPUT 6 RATE BITS\n"
# Channel bit numbers from WAVEFORMATEXTENSIBLE, kept independent of the application codes.
EXPECTED_CHANNEL_POSITIONS = {
    "rear": (0, 1, 2, 3, 4, 5),
    "side": (0, 1, 2, 3, 9, 10),
}
INPUT_SHA256 = "320f176771a3dfe82d852768ef1e2292bedc6e56729f9967e06ff2f3a1134e64"


def expected_mask(layout):
    return sum(1 << position for position in EXPECTED_CHANNEL_POSITIONS[layout])


def graph_nodes(nodes):
    next_id = max(map(int, nodes)) + 1

    def node(kind, **fields):
        nonlocal next_id
        identifier = next_id
        next_id += 1
        nodes[str(identifier)] = dict(kind=kind, **fields)
        return identifier

    return node


def surround_component(layout_codes):
    spec = writer(field_layout(PCM_FIELDS), True)
    nodes = spec["nodes"]
    for case in range(123, 130):
        del nodes[str(case)]
    node = graph_nodes(nodes)
    variants = [node("choice_variant", name=name, code=mask) for name, mask in layout_codes.items()]
    layouts = node("choice_type", name="surround_layout", variants=variants)
    selected = node("parameter", name="layout", ty={"choice": layouts})
    mask = node("choice_code", value=node("read", binding=selected))
    fmt_bytes = sum(width // 8 for _, width in PCM_FIELDS)
    nodes["40"]["fields"].append(dict(
        offset=20 + fmt_bytes + MASK_IN_EXTENSION, format="u32_le",
        value=node("size_from_u32", value=mask),
    ))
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


def speaker_reader(layout_codes):
    spec = reader(field_layout(PCM_FIELDS))
    nodes = spec["nodes"]
    node = graph_nodes(nodes)

    variants = [node("choice_variant", name=name, code=mask) for name, mask in layout_codes.items()]
    unspecified = node("choice_variant", name="unspecified", code=0)
    layouts = node("choice_type", name="speaker_layout", variants=[*variants, unspecified])
    layout = node("record_field", name="speaker_layout", ty={"choice": layouts})
    nodes["41"]["fields"].append(layout)
    nodes["509"]["fields"].append(dict(field=layout, value=node("choose", choice=layouts, variant=unspecified)))

    channels = node("record_get", value=node("read", binding=741), field=35)
    is_surround = node("binary", op="size_equal", left=channels, right=node("size", value=6))
    raw = node("view_word", view=node("read", binding=742), index=node("size", value=MASK_IN_EXTENSION),
               format="u32_le", on_short=0)
    decoded = node("choice_from_code", choice=layouts, value=raw, fallback=unspecified)
    layout_value = node("if_value", returns={"choice": layouts}, condition=is_surround, when_true=decoded,
                        when_false=node("choose", choice=layouts, variant=unspecified))
    nodes["785"]["fields"].append(dict(field=layout, value=layout_value))

    legacy, peak, speakers = [node("choice_variant", name=name, code=code)
                              for code, name in enumerate(("layout", "peak", "speakers"))]
    mode = node("choice_type", name="wav_read_mode", variants=[legacy, peak, speakers])
    nodes["618"].update(name="mode", ty={"choice": mode})
    nodes["595"]["choice"] = dict(parameter=618, option="--mode", default_variant=legacy)
    nodes["595"]["help"] = nodes["595"]["help"].replace("layout|peak", "layout|peak|speakers")
    nodes["614"]["streams"]["stdout"] = nodes["614"]["streams"]["stdout"].replace(
        "layout|peak", "layout|peak|speakers"
    )
    for old in (619, 670):
        nodes[str(old)] = dict(kind="choice_is", choice=mode, variant=peak, value=node("read", binding=618))
    selection = node("choice_is", choice=mode, variant=speakers, value=node("read", binding=618))
    result = node("record_get", value=node("read", binding=544), field=layout)
    render = node("append_json_line", buffer=560, fields=[dict(name="layout", value=result)])
    branch = node("if", condition=selection, then_block=node("block", statements=[render]),
                  else_block=nodes["673"]["else_block"])
    nodes["673"]["else_block"] = node("block", statements=[branch])

    cases = [
        (6, True, expected_mask("rear"), "rear"),
        (6, True, expected_mask("side"), "side"),
        (6, True, 0x1f, "unspecified"),
        (2, True, expected_mask("rear"), "unspecified"),
        (2, False, 0, "unspecified"),
    ]
    for channels, extended, mask, expected in cases:
        pcm = bytes(channels * 3)
        audio = list(reference(pcm, channels, 96000, 24, extended, speaker_mask=mask))
        node("requirement", statement="Report only a supported explicit six-channel layout",
             targets=[spec["entry"]], retained=True, exit_code=0,
             argv=["--mode", "speakers", "input"],
             streams=dict(stdout=json.dumps({"layout": expected}, separators=(",", ":")) + "\n", stderr=""),
             files=dict(setup={"input": audio}, expect={"input": audio}))
    return spec


def confirm(program, inspector, folder, source):
    source_bytes = source.read_bytes()
    if sha256(source_bytes).hexdigest() != INPUT_SHA256:
        raise ValueError("the recording must match the pinned source")
    if source_bytes[12:20] != b"fmt (\0\0\0" or unpack_from("<I", source_bytes, 40)[0] != expected_mask("rear"):
        raise ValueError("the source must declare the rear 5.1 channel order")
    with wave.open(BytesIO(source_bytes)) as decoded:
        shape = decoded.getparams()[:4]
        channels, width, rate, frames = shape
        pcm = decoded.readframes(frames)
    approved_audio = folder / "approved.wav"
    approved_audio.write_bytes(source_bytes)
    expected_layout = dict(channels=channels, sample_rate=rate, bits_per_sample=width * 8,
                           block_align=channels * width, frames=frames, chunks=3)
    if json.loads(invoke([inspector, approved_audio])) != expected_layout:
        raise ValueError("reader changed the default report on the real source")
    if json.loads(invoke([inspector, "--mode", "peak", approved_audio])) != {"peak": pcm_peak(pcm, width)}:
        raise ValueError("reader changed the measured peak on the real source")
    if json.loads(invoke([inspector, "--mode", "speakers", approved_audio])) != {"layout": "rear"}:
        raise ValueError("reader did not report the original channel positions")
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
            view = invoke([inspector, "--mode", "speakers", output]) if mode == "file" else invoke(
                [inspector, "--mode", "speakers", "-"], actual
            )
            if json.loads(view) != {"layout": layout}:
                raise ValueError("reader did not report the expected channel positions")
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
        inspector, read_cases = build(compiler, folder, "inspect-speakers", speaker_reader(LAYOUTS))
        result = confirm(program, inspector, folder, args.input.resolve())
        swapped = {"rear": LAYOUTS["side"], "side": LAYOUTS["rear"]}
        wrong = build(compiler, folder, "wrong-surround", surround_component(swapped), reject=True)
        wrong_read = build(compiler, folder, "wrong-inspector", speaker_reader(swapped), reject=True)
        release_protection = check_prior_approval(compiler, program, swapped)
        result.update(retained=count, reader_retained=read_cases,
                      swapped_layout_failures=wrong, swapped_layout_reader_failures=wrong_read,
                      reader_sha256=sha256(inspector.read_bytes()).hexdigest(),
                      artifact_sha256=sha256(program.read_bytes()).hexdigest(),
                      approved_revision=release_protection)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
