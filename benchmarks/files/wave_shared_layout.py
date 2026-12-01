"""Generate two WAVE directions from one declaration of the common fmt payload."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
import json
from pathlib import Path
from struct import iter_unpack, pack
from subprocess import run
from tempfile import TemporaryDirectory
import wave

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT

# The stable SPG identifiers below bind logical fields to expressions. They hold no layout.
READER_WORDS = dict(encoding=680, channels=684, rate=688, byte_rate=310, align=692, bits=696)
WRITER_VALUES = dict(channels=33, rate=34, byte_rate=36, align=38, bits=39)
PCM_FIELDS = (("encoding", 16), ("channels", 16), ("rate", 32),
              ("byte_rate", 32), ("align", 16), ("bits", 16))
PCM_GUID = bytes.fromhex("01000000 0000 1000 8000 00aa00389b71")
FIXTURES = (
    ("apps/wav-layout/wave.component.json", "wav-layout"),
    ("apps/wav-wrap-stream/wave-stream.component.json", "wav-wrap-stream"),
)


def field_layout(fields):
    offset = 0
    layout = {}
    for name, width in fields:
        if name in layout or width not in (16, 32):
            raise ValueError("expected distinct unsigned 16- or 32-bit fields")
        layout[name] = (offset, width)
        offset += width // 8
    if layout.keys() != READER_WORDS.keys() or offset != 16:
        raise ValueError("unexpected fixed WAVE fmt payload")
    return layout


def component(relative):
    return json.loads((ROOT / relative).read_bytes())


def reader(layout):
    spec = component(FIXTURES[0][0])
    nodes = spec["nodes"]
    for name, (offset, width) in layout.items():
        word = nodes[str(READER_WORDS[name])]
        if word["kind"] != "view_word":
            raise ValueError("expected the pinned reader field")
        nodes[str(word["index"])]["value"] = offset
        word["format"] = f"u{width}_le"
    return spec


def reference(pcm, channels, rate, bits, extended, *, speaker_mask=0):
    if speaker_mask and not extended:
        raise ValueError("a speaker mask requires the extensible format")
    align = channels * (bits // 8)
    fmt = pack("<HHIIHH", 0xfffe if extended else 1, channels, rate, rate * align, align, bits)
    if extended:
        fmt += pack("<HHI", 22, bits, speaker_mask) + PCM_GUID
    remainder = b"WAVEfmt " + pack("<I", len(fmt)) + fmt + b"data" + pack("<I", len(pcm))
    remainder += pcm + b"\0" * (len(pcm) % 2)
    return b"RIFF" + pack("<I", len(remainder)) + remainder


def writer(layout, extended):
    spec = component(FIXTURES[1][0])
    nodes = spec["nodes"]
    common = bytearray(16)
    tag_offset, tag_width = layout["encoding"]
    common[tag_offset:tag_offset + tag_width // 8] = (0xfffe if extended else 1).to_bytes(
        tag_width // 8, "little"
    )
    fields = [dict(offset=20 + offset, format=f"u{width}_le", value=WRITER_VALUES[name])
              for name, (offset, width) in layout.items() if name in WRITER_VALUES]
    if extended:
        fields.append(dict(offset=38, format="u16_le", value=130))
        nodes["130"] = dict(kind="read", binding=20)
        common.extend(b"\x16\x00" + bytes(6) + PCM_GUID)
    header = b"RIFF" + bytes(4) + b"WAVEfmt " + len(common).to_bytes(4, "little")
    header += common + b"data" + bytes(4)
    nodes["40"].update(template=list(header), fields=fields)
    nodes["30"]["value"] = len(header)
    nodes["74"]["value"] = len(header) - 8
    transfer = nodes["96"]
    transfer["output"]["prefix_patch"][1]["offset"] = len(header) - 4
    input_limit = transfer["output"]["max_bytes"] - len(header)
    transfer["stdin_max_bytes"] = input_limit
    nodes["122"]["file_read_limits"][0]["max_bytes"] = input_limit
    # Keep the existing cases and generate their expected bytes with a separate oracle.
    for case in (nodes[str(i)] for i in (123, 124, 125, 129)):
        source, _, channels, rate, bits = case["argv"]
        pcm = case["files"]["setup"].get(source)
        if pcm is None:
            pcm = case["streams"]["stdin"].encode()
        case["files"]["expect"]["target"] = list(
            reference(bytes(pcm), int(channels), int(rate), int(bits), extended)
        )
    return spec


def build(compiler, folder, label, spec, *, reject=False):
    parent = folder / "run" / label
    parent.mkdir(parents=True)
    source = folder / "source" / label
    source.mkdir(parents=True)
    candidate = source / f"{label}.component.json"
    candidate.write_text(json.dumps(spec, separators=(",", ":")))
    graph = parent / "program.spg.json"
    try:
        evidence = publish_component(compiler, graph, candidate)
    except ValueError as error:
        if not reject or not isinstance(error.args[0], dict):
            raise
        diagnostics = error.args[0].get("diagnostics", [])
        if "acceptance_failed" not in {row["code"] for row in diagnostics}:
            raise
        if graph.exists() or (parent / label).exists():
            raise ValueError("refused layout published a graph or executable") from error
        return sum(row["code"] == "acceptance_failed" for row in diagnostics)
    if reject:
        raise ValueError("an incompatible layout passed the retained release checks")
    return parent / label, len(evidence["verified_requirements"])


def invoke(argv, data=None):
    result = run(argv, input=data, capture_output=True, timeout=20)
    if result.returncode or result.stderr:
        raise ValueError(result)
    return result.stdout


def pcm_peak(pcm, width):
    if width == 1:
        return max((abs(value - 128) for value in pcm), default=0)
    if width == 3:
        return max((abs(int.from_bytes(pcm[i:i + 3], "little", signed=True))
                    for i in range(0, len(pcm), 3)), default=0)
    code = {2: "<h", 4: "<i"}[width]
    return max((abs(value) for value, in iter_unpack(code, pcm)), default=0)


def compare(folder, original, generated, writers, rust, source, expected_sha):
    with source.open("rb") as input_file:
        if file_digest(input_file, "sha256").hexdigest() != expected_sha:
            raise ValueError("the source must match the approved SHA-256")
    with wave.open(str(source)) as input_wave:
        channels, width, rate, frames = input_wave.getparams()[:4]
        pcm = input_wave.readframes(frames)
    raw = folder / "samples"
    raw.write_bytes(pcm)
    expected_result = invoke([original, source])
    independent_peak = pcm_peak(pcm, width)
    if (invoke([generated, source]) != expected_result or any(
        json.loads(invoke([program, "--mode", "peak", source])) != {"peak": independent_peak}
        for program in (original, generated)
    )):
        raise ValueError("generated reader changed the layout result or disagreed with the PCM peak")
    outputs = {}
    for extended, writer_program in writers.items():
        expected_wave = reference(pcm, channels, rate, width * 8, extended)
        mode = "extensible" if extended else "pcm"
        width_bits = width * 8
        align = channels * width
        values = [str(n) for n in (0xfffe if extended else 1, channels, rate,
                                  rate * align, align, width_bits)]
        expected_fields = expected_wave[20:36]
        if (invoke([rust, "encode", *values]) != expected_fields
                or invoke([rust, "decode"], expected_fields).decode().split() != values):
            raise ValueError("the binrw comparison disagreed on the common fmt bytes")
        for source_mode, given, data in (("file", raw, None), ("pipe", "-", pcm)):
            output = folder / f"{mode}-{source_mode}.wav"
            stdout = invoke([writer_program, given, output, str(channels), str(rate), str(width * 8)], data)
            if stdout or output.read_bytes() != expected_wave:
                raise ValueError(f"{mode} output differs from the separate reference")
            with wave.open(str(output)) as decoded:
                if (decoded.getparams()[:4] != (channels, width, rate, frames)
                        or decoded.readframes(frames + 1) != pcm):
                    raise ValueError("the independent decoder disagreed with the output")
            if (invoke([generated, output]) != invoke([original, output])
                    or json.loads(invoke([generated, "--mode", "peak", output])) != {"peak": independent_peak}):
                raise ValueError("generated reader disagreed on the round trip")
            outputs[f"{mode}-{source_mode}"] = sha256(expected_wave).hexdigest()
    return dict(input_sha256=expected_sha, pcm_bytes=len(pcm), frames=frames,
                peak=independent_peak, output_sha256=outputs)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("--rust", required=True, type=Path)
    parser.add_argument("--input", nargs=2, action="append", required=True, metavar=("WAVE", "SHA256"))
    args = parser.parse_args()
    compiler = args.compiler.resolve()
    rust = args.rust.resolve()
    layout = field_layout(PCM_FIELDS)
    with TemporaryDirectory(prefix="mizume-wave-layout-") as temporary:
        folder = Path(temporary).resolve()
        original, _ = build(compiler, folder, "original-reader", component(FIXTURES[0][0]))
        generated, read_cases = build(compiler, folder, "generated-reader", reader(layout))
        normal, normal_cases = build(compiler, folder, "generated-pcm", writer(layout, False))
        extension, ext_cases = build(compiler, folder, "generated-extensible", writer(layout, True))
        # A self-consistent schema with a semantic error can still round-trip. Retained cases
        # use independent expected bytes and catch it even when both generated sides agree.
        swap = {"rate": "byte_rate", "byte_rate": "rate"}
        wrong = field_layout(tuple((swap.get(name, name), width) for name, width in PCM_FIELDS))
        refusals = dict(
            reader=build(compiler, folder, "wrong-reader", reader(wrong), reject=True),
            writer=build(compiler, folder, "wrong-writer", writer(wrong, False), reject=True),
        )
        results = {}
        for i, (source, signature) in enumerate(args.input):
            case = folder / f"input-{i}"
            case.mkdir()
            source_path = Path(source).resolve()
            if source_path.name in results:
                raise ValueError(f"duplicate input name {source_path.name!r}")
            results[source_path.name] = compare(case, original, generated,
                                                {False: normal, True: extension}, rust,
                                                source_path, signature)
        with compiler.open("rb") as program:
            identity = file_digest(program, "sha256").hexdigest()
        with rust.open("rb") as program:
            rust_identity = file_digest(program, "sha256").hexdigest()
        artifacts = {}
        for exe in (original, generated, normal, extension):
            with exe.open("rb") as program:
                artifacts[exe.name] = file_digest(program, "sha256").hexdigest()
    print(json.dumps(dict(compiler_sha256=identity, rust_comparator_sha256=rust_identity,
                          native_artifacts=artifacts, field_layout=layout, retained=dict(
        reader=read_cases, pcm=normal_cases, extensible=ext_cases), wrong_layout_failures=refusals,
        inputs=results), indent=2))


if __name__ == "__main__":
    main()
