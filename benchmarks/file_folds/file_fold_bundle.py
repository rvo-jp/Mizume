"""Check whether several reductions can share one bounded native file traversal."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from random import Random
from statistics import median
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zlib import crc32

from benchmarks.file_folds.file_fold_schedule import BLOCK, crc_step
from benchmarks.file_folds.derive_variable_join import INITIAL, MODE_CHANGE, reference, step
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.native.native_process import measured
from benchmarks.recovery.literal_repair_replay import call


DATA_BYTES = 8 * 1024 * 1024


def seed(binary, project, *, variable=False):
    e = GraphEdits()
    crc = crc_step(e)
    state, byte = e.parameters(["state", "byte"])
    sum_byte = e.function("sum_byte", [state, byte], e.binary("add", e.read(state), e.read(byte)))
    fields = [("crc", crc, -1), ("sum", sum_byte, 0)]
    if variable:
        fingerprint, _ = step(e, delta=MODE_CHANGE, nonlinear=False)
        fields.append(("fingerprint", fingerprint, INITIAL))
    record_fields = [e.node("record_field", name=name, ty="i32") for name, _, _ in fields]
    record = e.node("record_type", name="FileReport", fields=record_fields)
    source = e.node("parameter", name="source", ty="path")
    result = e.node("hole", ty={"record": record})
    analyse = e.node("function", name="analyse", params=[source], returns={"record": record},
                     body=e.node("block", statements=[]), result=result)
    input_, output = [e.node("parameter", name=name, ty="path") for name in ("input", "output")]
    raw = e.node("call", function=analyse, args=[e.read(input_)])
    report = e.node("let", name="report", ty={"record": record}, value=raw)
    buffer = e.node("byte_buffer", name="output")
    lines = [report, buffer]
    for index, field in enumerate(record_fields):
        value = e.node("record_get", value=e.read(report), field=field)
        if index == 0:
            value = e.binary("bit_xor", value, e.integer(-1))
        else:
            lines.append(e.node("append_byte", buffer=buffer, value=e.integer(10)))
        lines.append(e.node("append_i32", buffer=buffer, value=value))
    lines.append(e.node("save_bytes", buffer=buffer, path=e.read(output)))
    entry = e.node("function", name="report", params=[input_, output], returns="i32",
                   body=e.node("block", statements=lines), result=e.integer(0))
    e.node("module", name="report", functions=[entry, analyse, *(update for _, update, _ in fields)],
           exports=[entry, analyse])
    e.requests.append(dict(op="set_entry", entry=entry))
    e.node("requirement", statement="Compute both values from an empty file", retained=True,
           targets=[entry], inputs=["input", "out"], exit_code=0,
           files=dict(setup=dict(input=""), expect=dict(out=f"0\n0\n{INITIAL}" if variable else "0\n0")))
    e.commit(binary, project)
    reducers = [dict(field=field, update=update, initial=initial)
                for field, (_, update, initial) in zip(record_fields, fields, strict=True)]
    return dict(analyse=analyse, initial_result=result, source=source, record=record,
                reducers=reducers, entry=entry, next_id=e.next_id)


def separate_read_edits(scope, buffer_bytes=BLOCK):
    edit = GraphEdits(1, scope["next_id"])
    fields = []
    for reducer in scope["reducers"]:
        state, byte = edit.parameters(["state", "byte"])
        value = edit.node("call", function=reducer["update"], args=[edit.read(state), edit.read(byte)])
        fold = edit.node("fold_file", path=edit.read(scope["source"]), initial=edit.integer(reducer["initial"]),
                         state=state, byte=byte, update=value, max_buffer_bytes=buffer_bytes)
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
        actual = tuple(int(value) & 0xffffffff for value in output.read_text().splitlines())
        assert actual == expected, (image, expected, actual)
    return measured_usage


def study(binary, root, repetitions):
    path = root / "bundle.spg.json"
    scope = seed(binary, path)
    before = path.read_bytes()
    two_reads = separate_read_edits(scope)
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


def parallel_study(binary, root, repetitions):
    buffer_bytes = 1024 * 1024
    project = root / "bundle.spg.json"
    scope = seed(binary, project, variable=True)
    draft = project.read_bytes()
    one = dict(op="implement_file_reductions", function=scope["analyse"], reducers=scope["reducers"],
               max_buffer_bytes=buffer_bytes)
    limit = dict(op="insert", node=dict(
        kind="requirement", statement="All fingerprint fields share one input read", retained=True,
        targets=[scope["entry"]], file_read_limits=[dict(max_bytes=DATA_BYTES, scope="per_invocation")],
    ))
    separate = temporary_graph(root, "separate", draft)
    rejected = publish(binary, separate, [*separate_read_edits(scope, buffer_bytes), limit])
    response, finished = call(binary, project, "apply", dict(revision=1, edits=[one, limit]))
    assert not response["isError"] and finished["revision"] == 2, finished
    source = project.read_bytes()
    git(root, "init", "--quiet")
    git(root, "add", project.name)
    git(root, "commit", "--quiet", "-m", "Approve one-pass aggregation")
    approved = git(root, "rev-parse", "HEAD").stdout.strip()
    policy = root / "release.json"
    receipts = {}
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        for name, lanes in (("serial", 1), ("parallel", 4)):
            policy.write_text(json.dumps(dict(format=1, artifact="executable", preserve_from=approved,
                                              fold_lookup_budget_bytes=1028, fold_parallel_lanes=lanes)),
                              encoding="utf-8")
            request = dict(revision=2, output=name, edits=[])
            preflight_env, preview = call(binary, project, "deliver", dict(request, dry_run=True))
            assert not preflight_env["isError"], preview
            env, result = call(binary, project, "deliver", dict(request, expected_preflight_sha256=preview["preflight_sha256"]))
            assert not env["isError"] and result["artifact"]["status"] == "published", result
            assert result["artifact"]["sha256"] == preview["artifact"]["sha256"]
            assert result["fold_parallel"].get("record_folds", 0) == int(lanes > 1), result
            receipts[name] = dict(artifact_sha256=result["artifact"]["sha256"],
                                  preflight_sha256=preview["preflight_sha256"],
                                  lookup=result["fold_lookup"], parallel=result["fold_parallel"])
    assert project.read_bytes() == source
    material = Random(7804312).randbytes(DATA_BYTES)
    cases = {"empty":b"", "known":b"123456789", "before_parallel":material[:buffer_bytes//2-1],
             "parallel_boundary":material[:buffer_bytes//2+1], "across_buffers":material[:buffer_bytes+37],
             "large":material}
    results = {}
    output = root / "observed"
    for name, data in cases.items():
        path = root / name
        path.write_bytes(data)
        expected = (crc32(data), sum(data), reference(INITIAL, data, MODE_CHANGE))
        outcomes = {name:0 for name in receipts}
        outcomes["separate"] = 65 if len(data) * 3 > DATA_BYTES else 0
        for image in receipts:
            probe(root / image, path, output, expected, 0)
        probe(rejected, path, output, expected, outcomes["separate"])
        results[name] = {"results":expected, "exit":outcomes}
    timings = {name:[] for name in receipts}
    for repeat in range(repetitions):
        order = tuple(timings) if repeat % 2 == 0 else tuple(reversed(timings))
        for name in order:
            timings[name].append(probe(root / name, root / "large", output, tuple(results["large"]["results"]), 0))
    return dict(file_bytes=DATA_BYTES, buffer_bytes=buffer_bytes, independent=results,
                source_sha256=sha256(source).hexdigest(), publication=receipts,
                medians_ms={name:median(row["wall_ns"] for row in values) / 1e6 for name, values in timings.items()},
                observations=timings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--repetitions", type=int, default=7)
    parser.add_argument("--parallel", action="store_true", help="derive different joins for fields of one record")
    args = parser.parse_args()
    if args.repetitions < 1:
        parser.error("repetitions must be positive")
    with TemporaryDirectory(prefix="mizume-fold-bundle-") as directory:
        experiment = parallel_study if args.parallel else study
        print(json.dumps(experiment(args.binary.resolve(), Path(directory).resolve(), args.repetitions), indent=2))


if __name__ == "__main__":
    main()
