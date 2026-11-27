"""Check whether several reductions can share one bounded native file traversal."""

import argparse
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from zlib import crc32

from benchmarks.files.file_fold_schedule import BLOCK, crc_step
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.native.native_process import measured
from benchmarks.recovery.literal_repair_replay import call


DATA_BYTES = 8 * 1024 * 1024


def seed(binary, project):
    e = GraphEdits()
    crc = crc_step(e)
    state, byte = e.parameters(["state", "byte"])
    sum_byte = e.function("sum_byte", [state, byte], e.binary("add", e.read(state), e.read(byte)))
    record_fields = [e.node("record_field", name=name, ty="i32") for name in ("crc", "sum")]
    record = e.node("record_type", name="FileReport", fields=record_fields)
    source = e.node("parameter", name="source", ty="path")
    result = e.node("hole", ty={"record": record})
    analyse = e.node("function", name="analyse", params=[source], returns={"record": record},
                     body=e.node("block", statements=[]), result=result)
    input_, output = [e.node("parameter", name=name, ty="path") for name in ("input", "output")]
    raw = e.node("call", function=analyse, args=[e.read(input_)])
    report = e.node("let", name="report", ty={"record": record}, value=raw)
    result_crc = e.node("record_get", value=e.read(report), field=record_fields[0])
    result_crc = e.binary("bit_xor", result_crc, e.integer(-1))
    result_sum = e.node("record_get", value=e.read(report), field=record_fields[1])
    buffer = e.node("byte_buffer", name="output")
    lines = [report, buffer, e.node("append_i32", buffer=buffer, value=result_crc),
             e.node("append_byte", buffer=buffer, value=e.integer(10)),
             e.node("append_i32", buffer=buffer, value=result_sum),
             e.node("save_bytes", buffer=buffer, path=e.read(output))]
    entry = e.node("function", name="report", params=[input_, output], returns="i32",
                   body=e.node("block", statements=lines), result=e.integer(0))
    e.node("module", name="report", functions=[entry, analyse, crc, sum_byte], exports=[entry, analyse])
    e.requests.append(dict(op="set_entry", entry=entry))
    e.node("requirement", statement="Compute both values from an empty file", retained=True,
           targets=[entry], inputs=["input", "out"], exit_code=0,
           files=dict(setup=dict(input=""), expect=dict(out="0\n0")))
    e.commit(binary, project)
    reducers = [dict(field=field, update=step, initial=value)
                for field, step, value in zip(record_fields, [crc, sum_byte], [-1, 0], strict=True)]
    return dict(analyse=analyse, initial_result=result, source=source, record=record,
                reducers=reducers, entry=entry, next_id=e.next_id)


def two_read_edits(scope):
    edit = GraphEdits(1, scope["next_id"])
    fields = []
    for reducer in scope["reducers"]:
        state, byte = edit.parameters(["state", "byte"])
        value = edit.node("call", function=reducer["update"], args=[edit.read(state), edit.read(byte)])
        fold = edit.node("fold_file", path=edit.read(scope["source"]), initial=edit.integer(reducer["initial"]),
                         state=state, byte=byte, update=value, max_buffer_bytes=BLOCK)
        fields.append(dict(field=reducer["field"], value=fold))
    return [*edit.requests[1:], dict(op="replace", id=scope["initial_result"],
                                   node=dict(kind="record_value", record=scope["record"], fields=fields))]


def temporary_graph(root, copy_name, saved):
    folder = root / copy_name
    folder.mkdir()
    path = folder / "bundle.spg.json"
    path.write_bytes(saved)
    return path


def publish(binary, project, edits):
    response, receipt = call(binary, project, "deliver", dict(revision=1, output="bundle", edits=edits))
    assert not response["isError"] and receipt["artifact"]["status"] == "published", receipt
    assert len(receipt["verified_requirements"]) == 1, receipt
    return project.with_name("bundle")


def probe(image, data, output, expected, status):
    output.write_text("unchanged", encoding="utf-8")
    exit_code, measured_usage = measured([image, data, output])
    assert exit_code == status, (image.parent.name, exit_code, status)
    if status:
        assert output.read_text() == "unchanged"
    else:
        crc, byte_sum = map(int, output.read_text().splitlines())
        assert (crc & 0xffffffff, byte_sum) == expected
    return measured_usage


def study(binary, root, repetitions):
    path = root / "bundle.spg.json"
    scope = seed(binary, path)
    before = path.read_bytes()
    two_reads = two_read_edits(scope)
    proposed = dict(op="implement_file_reductions", function=scope["analyse"], reducers=scope["reducers"],
                    max_buffer_bytes=BLOCK)
    single_stream_budget = dict(op="insert", node=dict(
        kind="requirement", statement="Consume at most the bytes of one complete input", retained=True,
        targets=[scope["entry"]], file_read_limits=[dict(max_bytes=DATA_BYTES, scope="per_invocation")],
    ))
    profiles = {
        "two": two_reads,
        "one": [proposed],
        "two_with_limit": [*two_reads, single_stream_budget],
        "one_with_limit": [proposed, single_stream_budget],
    }
    images = {name: publish(binary, temporary_graph(root, name, before), edits)
              for name, edits in profiles.items()}
    assert path.read_bytes() == before
    material = bytes(range(256)) * (DATA_BYTES // 256)
    output = root / "out"
    samples = {"empty": b"", "example": b"123456789", "big": material}
    graded = {}
    for filename, content in samples.items():
        data = root / filename
        data.write_bytes(content)
        result = crc32(content), sum(content)
        graded[filename] = {}
        for name, image in images.items():
            status = 65 if filename == "big" and name == "two_with_limit" else 0
            probe(image, data, output, result, status)
            graded[filename][name] = status
    expected = crc32(material), sum(material)
    timings = {name: [] for name in ("two", "one")}
    for i in range(repetitions):
        order = tuple(timings) if i % 2 == 0 else tuple(reversed(timings))
        for name in order:
            timings[name].append(probe(images[name], root / "big", output, expected, 0))
    summary = {name: dict(wall_ns=median(value["wall_ns"] for value in rows),
                          peak_rss_bytes=median(value["max_rss_bytes"] for value in rows))
               for name, rows in timings.items()}
    return dict(file_bytes=DATA_BYTES, outcomes=graded,
                edits={name:len(edits) for name, edits in profiles.items()},
                crc32=expected[0], sum_bytes=expected[1], repetitions=repetitions,
                native_medians=summary, native_observations=timings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fold-bundle-") as directory:
        print(json.dumps(study(args.binary.resolve(), Path(directory).resolve(), args.repetitions), indent=2))


if __name__ == "__main__":
    main()
