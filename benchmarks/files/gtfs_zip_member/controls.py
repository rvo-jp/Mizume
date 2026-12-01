"""Challenge archive EOF and independent byte limits on native outputs."""

from argparse import ArgumentParser
from io import BytesIO
import json
import os
from pathlib import Path
from struct import unpack_from
from subprocess import run
from tempfile import TemporaryDirectory
from unittest.mock import patch
from warnings import catch_warnings, simplefilter
from zipfile import ZIP_STORED, ZipFile, ZipInfo

from benchmarks.files.components import publish_component
from benchmarks.support import ROOT, call
from .replay import MEMBER, archive, deliver, digest, invoke, replacement

HEADER = b"trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"


def damaged_crc(data):
    with ZipFile(BytesIO(data)) as reference:
        (entry,) = reference.infolist()
        assert entry.filename == MEMBER and entry.compress_type == ZIP_STORED
    start = entry.header_offset
    name, extra = unpack_from("<2H", data, start + 26)
    content = start + 30 + name + extra
    result = bytearray(data)
    index = content + entry.file_size - 4
    assert result[index] == ord("S")
    result[index] = ord("T")
    return bytes(result)


def duplicated(table):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as writer, catch_warnings():
        simplefilter("ignore", UserWarning)
        for _ in range(2):
            writer.writestr(ZipInfo(MEMBER), table)
    return buffer.getvalue()


def variant(compiler, snapshot, case, edit):
    folder = snapshot.parent
    graph = folder / f"{case}.spg.json"
    graph.write_bytes(snapshot.read_bytes())
    document = json.loads(graph.read_bytes())
    (pair_id, pair), = ((key, val) for key, val in document["nodes"].items()
                        if val["kind"] == "fold_line_pair")
    changes = edit(document, pair_id, pair)
    reply, result = call(compiler, graph, "apply", dict(revision=document["revision"], edits=changes))
    assert not reply["isError"], result
    reply, result = call(compiler, graph, "build", dict(output=case))
    assert not reply["isError"], result
    return folder / case


def packed_limit(field, value):
    def edit(_, key, pair):
        pair["left"]["zip_member"][field] = value
        return [replacement(key, pair)]
    return edit


def early(document, _, pair):
    nodes = document["nodes"]
    stop = nodes[str(pair["until"])]
    assert stop["kind"] == "choice_is"
    projection = nodes[str(stop["value"])]
    assert projection["kind"] == "record_get" and nodes[str(projection["value"])]["kind"] == "read"
    return [
        replacement(pair["until"], dict(kind="bool", value=True)),
        dict(op="remove", id=stop["value"]), dict(op="remove", id=projection["value"]),
    ]


def mixed(_, key, pair):
    del pair["right"]["zip_member"]
    return [replacement(key, pair)]


def raw_limit(document, _, __):
    (policy_id, policy), = ((key, n) for key, n in document["nodes"].items()
                            if n.get("statement") == "Both modes bound each input and use only the designated paths.")
    policy["file_read_limits"][0]["max_bytes"] = 4096
    return [dict(op="set_requirement_retained", id=int(policy_id), retained=False),
            replacement(policy_id, policy)]


def diagnostics_missing_approval(compiler, graph):
    original = graph.read_bytes()
    revision = json.loads(original)["revision"]
    with patch.dict(os.environ, {"MIZUME_APPROVED_ZIP_LINE_ARCHIVE": "0" * 64}):
        reply, response = call(compiler, graph, "build", dict(output="unapproved"))
    assert reply["isError"] and response["diagnostics"][0]["code"] == "zip_line_decoder_unapproved", response
    assert not (graph.parent / "unapproved").exists() and graph.read_bytes() == original
    policy = graph.parent / "release-policy.json"
    policy.write_text(json.dumps(dict(format=1, max_fold_buffer_bytes=32768, artifact="executable")))
    with patch.dict(os.environ, {"MIZUME_RELEASE_POLICY": str(policy)}):
        reply, response = call(compiler, graph, "deliver",
            dict(revision=revision, output="preflight", edits=[], dry_run=True, retain_preflight=True))
    assert reply["isError"] and response["diagnostics"][0]["code"] == "preflight_retention_unavailable", response
    return True


def expected(binary, left, right, accepted):
    prior = left.read_bytes(), right.read_bytes()
    result = invoke(binary, left, right)
    assert result.returncode == (0 if accepted else 65), result
    if accepted:
        assert result.stdout and not result.stderr, result
    else:
        assert not result.stdout and result.stderr, result
    assert (left.read_bytes(), right.read_bytes()) == prior
    return result


def checked_replacement(compiler, work, pin):
    folder = work / "merge"
    folder.mkdir()
    graph = folder / "merge.spg.json"
    component = ROOT / "apps/merge-lines/merge.component.json"
    publish_component(compiler, graph, component)
    start = json.loads(graph.read_bytes())
    archive_id = start["next_id"]

    def input_edits(document, fold_id, fold):
        fold["left"].pop("stdin_max_bytes")
        fold["left"]["zip_member"] = dict(
            archive=archive_id, name=MEMBER, max_archive_bytes=1 << 20,
            max_packed_read_bytes=1 << 20, max_expanded_bytes=1 << 20,
        )
        return [dict(op="insert", node=dict(kind="native_archive", name="strict ZIP", sha256=pin)),
                replacement(fold_id, fold)]

    merged = variant(compiler, graph, "decoded-merge", input_edits)

    def shared_limit(document, fold_id, fold):
        return [*input_edits(document, fold_id, fold), dict(op="insert", node=dict(
            kind="requirement", statement="Share one physical read budget",
            targets=[document["entry"]], retained=True,
            file_read_limits=[dict(max_bytes=160000, scope="per_invocation")],
        ))]

    capped = variant(compiler, graph, "capped-merge", shared_limit)
    input_left, input_right, output = (folder / name for name in ("before.zip", "after.txt", "result.txt"))
    decoded = b"".join(f"T{i:05d},,,S,1\n".encode() for i in range(5000))
    right = (b"Z...,S,1\n" * 5000)
    packed = archive(decoded, compression=ZIP_STORED)
    input_right.write_bytes(right)

    def merge(program, packed_input, status, expected_output):
        input_left.write_bytes(packed_input)
        output.write_bytes(b"previous")
        result = run([program, input_left, input_right, output], capture_output=True, timeout=15, check=False)
        assert result.returncode == status and output.read_bytes() == expected_output, result
        if status != 0:
            assert not result.stdout, result
        assert not list(folder.glob(".mizume-output.*"))

    merge(merged, packed, 0, decoded + right)
    merge(merged, damaged_crc(packed), 65, b"previous")
    merge(capped, archive(b""), 0, right)
    input_right.write_bytes(b"")
    merge(capped, packed, 0, decoded)
    input_right.write_bytes(right)
    merge(capped, packed, 65, b"previous")
    return {"late_crc_did_not_replace_output": True, "joint_physical_read_cap_refused": True}


def exercise(compiler, work, pin):
    binary, graph, _ = deliver(compiler, work / "product", pin)
    early_binary = variant(compiler, graph, "early", early)
    mixed_binary = variant(compiler, graph, "mixed", mixed)
    plain = HEADER + b"A,,,S,1\n"
    long_data = HEADER + b"".join(
        f"T{i:05d},,,S,1\n".encode() for i in range(20000))
    long_valid = archive(long_data, compression=ZIP_STORED)
    late_crc = damaged_crc(long_valid)
    valid = archive(plain)
    before, after = work / "before.zip", work / "after.zip"
    after.write_bytes(valid)
    fixtures = {"missing_member": archive(plain, "stops.txt"), "duplicate_member": duplicated(plain),
                "truncated_archive": valid[:-13], "late_crc": late_crc}
    for raw_zip in fixtures.values():
        before.write_bytes(raw_zip)
        expected(binary, before, after, False)
        expected(binary, after, before, False)
    before.write_bytes(long_valid)
    expected(early_binary, before, after, True)
    expected(early_binary, after, before, True)
    before.write_bytes(late_crc)
    expected(early_binary, before, after, False)
    expected(early_binary, after, before, False)
    after.write_bytes(plain)
    expected(mixed_binary, before, after, False)
    before.write_bytes(long_valid)
    expected(mixed_binary, before, after, True)

    # Use a known regular archive with one expanded file. Separate build-time graph variants
    # exercise individual limits without turning deliberately reduced quotas into release fixtures.
    before.write_bytes(long_valid)
    after.write_bytes(valid)
    limits = {"archive_length": ("max_archive_bytes", len(long_valid)),
              "expanded": ("max_expanded_bytes", len(long_data))}
    for name, (field, cutoff) in limits.items():
        exact = variant(compiler, graph, f"{name}-exact", packed_limit(field, cutoff))
        low = variant(compiler, graph, f"{name}-low", packed_limit(field, cutoff - 1))
        expected(exact, before, after, True)
        expected(low, before, after, False)
    tiny_packed = variant(compiler, graph, "packed-low", packed_limit("max_packed_read_bytes", 8))
    expected(tiny_packed, before, after, False)
    tiny_path = variant(compiler, graph, "path-low", raw_limit)
    expected(tiny_path, before, after, False)
    return dict(archive_failures_each_side=list(fixtures), late_crc_after_controlled_stop=True,
                mixed_zip_and_raw=True, exact_and_short_limits=list(limits), packed_read_cap=True,
                path_read_cap=True, output=checked_replacement(compiler, work, pin),
                unapproved_and_retained_preflight_refused=
                    diagnostics_missing_approval(compiler, graph))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("compiler", type=Path)
    parser.add_argument("archives", type=Path)
    parser.add_argument("pin")
    args = parser.parse_args()
    assert digest(args.archives / (args.pin + ".a")) == args.pin
    with TemporaryDirectory(prefix="mizume-gtfs-zip-controls-") as work:
        with patch.dict(os.environ, {
            "MIZUME_NATIVE_ARCHIVES": str(args.archives.resolve()),
            "MIZUME_APPROVED_ZIP_LINE_ARCHIVE": args.pin,
        }):
            record = exercise(args.compiler, Path(work).resolve(), args.pin)
    print(json.dumps(record, indent=2))


if __name__ == "__main__":
    main()
