"""Check one Git-approved WAV contract on four native FFmpeg artifacts."""

from argparse import ArgumentParser
from decimal import Decimal
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compatibility import ffprobe_duration as ffprobe
from benchmarks.migration.api_migration import GraphEdits, ROOT
from benchmarks.migration.concurrent_git import git
from benchmarks.recovery.literal_repair_replay import call


def embedded_archive(tree, work, wav, *, rename_packet_fields=False):
    path = tree / "fftools/ffprobe.c"
    source = path.read_bytes()
    entry = b"int main(int argc, char **argv)"
    signature = entry.replace(b"main(", b"embedded_ffprobe(")
    if source.count(entry) != 1:
        raise ValueError("expected one upstream ffprobe entry point")
    embedded = source.replace(entry, signature + b";\n\n" + signature)
    if rename_packet_fields:
        for statement in (
            b'print_duration_ts("duration",        pkt->duration);',
            b'print_duration_time("duration_time", pkt->duration, &st->time_base);',
        ):
            if embedded.count(statement) != 1:
                raise ValueError("expected one packet duration field in the upstream observer")
            embedded = embedded.replace(statement, statement.replace(b'"duration', b'"pkt_duration'))
    path.write_bytes(embedded)
    try:
        (tree / "fftools/ffprobe.o").unlink(missing_ok=True)
        ffprobe.run(["make", "fftools/ffprobe.o"], tree)
    finally:
        path.write_bytes(source)
    shim = work / "shim.c"
    # Let the capture expose unexpected legacy fields on packets to the release check.
    entries = ffprobe.SHOW_ENTRIES + ",pkt_duration,pkt_duration_time"
    arguments = ["ffprobe", "-v", "error", "-show_entries", entries, "-of", "json", str(wav)]
    shim.write_text(f"""
int embedded_ffprobe(int argc, char **args);
int observe_wav(void) {{
    char *args[] = {{{', '.join(map(json.dumps, arguments))}, 0}};
    return embedded_ffprobe({len(arguments)}, args);
}}
""")
    obj = work / "shim.o"
    ffprobe.run(["clang", "-O2", "-c", shim, "-o", obj], work)
    objects = [obj, *(tree / "fftools" / f"{name}.o" for name in ("ffprobe", "cmdutils", "opt_common"))]
    libs = [tree / name / f"{name}.a"
            for name in ("libavdevice", "libavfilter", "libavformat", "libavcodec", "libswresample", "libswscale", "libavutil")]
    library = work / "ffprobe.a"
    ffprobe.run(["libtool", "-static", "-o", library, *objects, *libs], work)
    return library


def initial_graph(binary, graph, digest):
    edits = GraphEdits()
    adapter = edits.node("native_archive", name="ffprobe", sha256=digest)
    entry = edits.node("c_import", symbol="observe_wav", archive=dict(dependency=adapter),
                       signature=dict(params=[], returns="i32"))
    invocation = edits.node("unsafe_c_call", **{"import": entry}, args=[])
    function = edits.function("inspect_wav", [], invocation)
    edits.requests.append(dict(op="set_entry", entry=function))
    edits.node("requirement", statement="Inspect the approved WAV successfully", retained=True,
               targets=[function], inputs=[], exit_code=0)
    edits.commit(binary, graph)
    return adapter


def control_rows(document, contract):
    projection = contract["record_projection"]
    groups = {view: [] for view in contract["views"]}
    for record in document[projection["records"]]:
        view = record[projection["view"]]
        fields = projection["fields"][view]
        if any(record.get(name) != value for name, value in projection["equals"].items()):
            raise ValueError("the record has the wrong stream")
        projected = {}
        for role, aliases in fields.items():
            values = {Decimal(record[name]) if role == "seconds" else record[name]
                      for name in aliases if name in record}
            if len(values) != 1:
                raise ValueError(f"missing or inconsistent {role} fields for {view}")
            projected[role] = values.pop()
        groups[view].append(dict(stream_index=0, pts=projected["start"], ticks=projected["ticks"],
                                 seconds=str(projected["seconds"])))
    return groups


def verify_controls(work, archive, observer, contract, *, rename_packet_fields):
    definitions = {
        "rust": ('main.rs', 'unsafe extern "C" { fn observe_wav() -> i32; }\n'
                 'fn main() { std::process::exit(unsafe { observe_wav() }); }\n'),
        "cpp": ('main.cpp', 'extern "C" int observe_wav();\nint main() { return observe_wav(); }\n'),
    }
    results = {}
    for language, (filename, text) in definitions.items():
        source, output, report = (work / name for name in (filename, language, f"{language}.json"))
        source.write_text(text)
        if language == "rust":
            args = ["rustc", "--edition=2024", "-O", source, "-C", f"link-arg={archive}", "-C", "link-arg=-lm"]
        else:
            args = ["clang++", "-O2", source, archive, "-lm", "-pthread"]
        ffprobe.run([*args, "-o", output], work)
        ffprobe.run([observer, output, report], work)
        observations = json.loads(report.read_text())
        assert observations.keys() == contract["cases"].keys()
        document, expected = observations["wav"], contract["cases"]["wav"]
        try:
            errors = ffprobe.wav_duration_errors(control_rows(document, contract), **expected)
        except ValueError as error:
            assert rename_packet_fields and "missing or inconsistent ticks fields for packet" in str(error), error
            projection = contract["record_projection"]
            widened = dict(projection, fields=dict(projection["fields"], packet=projection["fields"]["frame"]))
            assert not ffprobe.wav_duration_errors(
                control_rows(document, dict(contract, record_projection=widened)), **expected)
            results[language] = dict(accepted=False, a_global_alias_would_accept=True)
        else:
            results[language] = dict(accepted=not errors, mismatches=sorted(errors))
    return results


def measure(root, sources, binary):
    project = root / "project"
    project.mkdir()
    graph = project / "product.spg.json"
    archives = root / "archives"
    archives.mkdir()
    wav = root / "sample.wav"
    ffprobe.write_wav(wav)
    observer = root / "partition-observer"
    observer.write_bytes((Path(__file__).parent / "ffprobe/partition_observer.py").read_bytes())
    observer.chmod(0o755)
    retained = project / "wav-contract.json"
    packet = dict(start=["pts"], ticks=["duration"], seconds=["duration_time"])
    frame = dict(packet, ticks=["duration", "pkt_duration"], seconds=["duration_time", "pkt_duration_time"])
    projection = dict(records="packets_and_frames", view="type", equals={"stream_index": 0},
                      fields=dict(frame=frame, packet=packet))
    retained.write_text(json.dumps(dict(format=1, views=["frame", "packet"], record_projection=projection,
                                        cases=dict(wav=dict(start=0, end=ffprobe.WAV_SAMPLES,
                                                            ticks_per_second=ffprobe.WAV_RATE)))))
    policy = project / "host.json"
    releases = {}
    first = next(iter(sources))
    with patch.dict(os.environ, dict(MIZUME_NATIVE_ARCHIVES=str(archives), MIZUME_RELEASE_POLICY=str(policy))):
        phases = [*sources.items(), ("packet_field_rename", sources[next(reversed(ffprobe.RELEASES))])]
        for version, tree in phases:
            work = root / version
            work.mkdir()
            rename_packet_fields = version == "packet_field_rename"
            archive = embedded_archive(tree, work, wav, rename_packet_fields=rename_packet_fields)
            with archive.open("rb") as handle:
                digest = file_digest(handle, "sha256").hexdigest()
            pinned = archives / f"{digest}.a"
            archive.rename(pinned)
            if version == first:
                adapter = initial_graph(binary, graph, digest)
                git(project, "init", "--quiet")
                git(project, "add", "--", graph.name, retained.name)
                git(project, "commit", "--quiet", "-m", "Approve coverage and time units")
                revision = git(project, "rev-parse", "HEAD").stdout.strip()
                approved = git(project, "show", f"{revision}:{retained.name}").stdout
                contract_sha = sha256(approved.encode()).hexdigest()
                retained.write_text("unapproved working-tree content")
                probe = dict(executable=str(observer), sha256=sha256(observer.read_bytes()).hexdigest(),
                             partitions_from=retained.name)
                policy.write_text(json.dumps(dict(format=1, artifact="executable",
                                                  preserve_from=revision, native_probe=probe)))
            before = graph.read_bytes()
            edits = [] if version == first else [
                dict(op="replace", id=adapter, node=dict(kind="native_archive", name="ffprobe", sha256=digest)),
            ]
            output = f"ffprobe-{version}"
            reply, observed = call(binary, graph, "deliver", dict(revision=json.loads(before)["revision"],
                                                                  edits=edits, output=output))
            expected = version in ffprobe.RELEASES
            assert (not reply["isError"]) == expected, observed
            if expected:
                assert observed["artifact"]["status"] == "published", observed
                receipt = observed["native_probe"]["partitions"]
                assert receipt == dict(checked_cases=2, contract_sha256=contract_sha)
                mizume = dict(accepted=True, checked_cases=receipt["checked_cases"])
                assert sha256((project / output).read_bytes()).hexdigest() == observed["native_probe"]["artifact_sha256"]
            else:
                rejected, = observed["diagnostics"]
                assert graph.read_bytes() == before and not (project / output).exists()
                if rename_packet_fields:
                    assert rejected["code"] == "invalid_release_probe_partitions", rejected
                    assert "(packet): missing an approved ticks field (duration)" in rejected["message"], rejected
                    mizume = dict(accepted=False, diagnostic=rejected["code"], view="packet")
                else:
                    assert rejected["code"] == "release_probe_partition_mismatch", rejected
                    damage = rejected["release_probe_partitions"]
                    assert damage["view"] == "packet" and damage["reason"] == "duration", rejected
                    mizume = dict(accepted=False, mismatch=damage)
            controls = verify_controls(work, pinned, observer, json.loads(approved), rename_packet_fields=rename_packet_fields)
            assert all(result["accepted"] == expected for result in controls.values()), controls
            releases[version] = dict(mizume=mizume, **controls)
    return dict(approval_reused=True, raw_capture=True,
                approved_field_names=sum(len(names) for fields in projection["fields"].values() for names in fields.values()),
                releases=releases)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path)
    parser.add_argument("--binary", type=Path, default=ROOT / "target/release/mizume")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    with TemporaryDirectory(prefix="mizume-ffprobe-release-") as temporary:
        root = Path(temporary).resolve()
        sources = {}
        for name in (*ffprobe.RELEASES, "fault"):
            tree = root / f"src-{name}"
            version = name if name != "fault" else next(reversed(ffprobe.RELEASES))
            ffprobe.build(tree, args.archives.resolve(), version, args.jobs, inject_fault=name == "fault")
            sources[name] = tree
        report = measure(root, sources, args.binary.resolve())
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
