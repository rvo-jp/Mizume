"""Replay FFmpeg's public frame-duration transition and test FATE regeneration."""

from argparse import ArgumentParser
from fractions import Fraction
from hashlib import file_digest
import json
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import wave
from xml.etree import ElementTree


LEGACY = ("pkt_duration", "pkt_duration_time")
CURRENT = ("duration", "duration_time")
RELEASES = {
    "5.1.6": ("f4fa066278f7a47feab316fef905f4db0d5e9b589451949740f83972b30901bd", LEGACY),
    "6.1.2": ("3b624649725ecdc565c903ca6643d41f33bd49239922e45c9b1442c63dca4e38", LEGACY + CURRENT),
    "7.0.2": ("8646515b638a3ad303e23af6a3587734447cb8fc0a0c064ecdb8e95c4fd8b389", CURRENT),
}
FORMATS = ("compact", "csv", "default", "flat", "ini", "json", "xml", "xsd")
CONFIGURE = (
    "--disable-everything", "--disable-autodetect", "--disable-doc", "--disable-debug", "--disable-network",
    "--disable-ffplay", "--enable-indev=lavfi", "--enable-protocol=file", "--enable-demuxer=nut,ffmetadata,wav",
    "--enable-muxer=nut", "--enable-decoder=rawvideo,wrapped_avframe,pcm_s16le,pcm_f64le",
    "--enable-encoder=rawvideo,pcm_s16le", "--enable-filter=aevalsrc,testsrc,format,aformat,anull,null,atrim,trim,aresample",
)
FATE_INPUT = Path("tests/data/ffprobe-test.nut")
WAV_RATE = 48_000
WAV_SAMPLES = 5001

SHOW_ENTRIES = (
    "frame=stream_index,pts,pkt_duration,pkt_duration_time,duration,duration_time:"
    "packet=stream_index,pts,duration,duration_time"
)


def run(args, cwd, *, check=True, stdin=None):
    result = subprocess.run(args, cwd=cwd, capture_output=True, timeout=300, input=stdin)
    if check and result.returncode:
        log = result.stdout[-1500:] + result.stderr[-1500:]
        raise RuntimeError(f"{args[0]} failed in {cwd.name}: {log.decode(errors='replace')}")
    return result


def build(directory, archives, version, jobs, *, inject_fault=False):
    archive = archives / f"ffmpeg-{version}.tar.xz"
    digest, _ = RELEASES[version]
    with archive.open("rb") as f:
        if file_digest(f, "sha256").hexdigest() != digest:
            raise ValueError(f"wrong release archive for {version}")
    directory.mkdir()
    run(["tar", "-xf", archive, "--strip-components", "1"], directory)
    if inject_fault:
        path = directory / "fftools/ffprobe.c"
        source = path.read_bytes()
        original = b'print_duration_time("duration_time", pkt->duration, &st->time_base);'
        if source.count(original) != 1:
            raise ValueError("the target statement differs from the approved upstream source")
        path.write_bytes(source.replace(original, original.replace(b"pkt->duration", b"pkt->duration * 2")))
    run(["./configure", *CONFIGURE], directory)
    run(["make", f"-j{jobs}", "ffmpeg", "ffprobe"], directory)


def fate(directory, jobs, *, regenerate=False, check=True):
    args = ["make", f"-j{jobs}", "-k", "fate-ffprobe", "GEN=1" if regenerate else "GEN=no"]
    result = run(args, directory, check=check)
    tested = sorted(re.findall(rb"^TEST\s+ffprobe_(\w+)$", result.stdout, re.MULTILINE))
    if tested != [name.encode() for name in FORMATS]:
        raise ValueError(f"FATE did not run all writers and the schema check in {directory.name}: {tested}")
    return result.returncode == 0


def check_schema(directory, sample, frame_fields):
    schema = Path("doc/ffprobe.xsd")
    namespace = {"xs": "http://www.w3.org/2001/XMLSchema"}
    tree = ElementTree.parse(directory / schema)
    for section, fields in (("frame", frame_fields), ("packet", CURRENT)):
        element = tree.find(f"./xs:complexType[@name='{section}Type']", namespace)
        if element is None:
            raise ValueError(f"missing {section} section in the XML schema of {directory.name}")
        declared = {attribute.attrib["name"] for attribute in element.findall("xs:attribute", namespace)}
        if declared.intersection(LEGACY + CURRENT) != set(fields):
            raise ValueError(f"unexpected duration schema for {section} in {directory.name}")
    xml = run(["./ffprobe", "-v", "error", "-show_packets", "-show_frames", "-noprivate",
               "-of", "xml=q=1:x=1", sample], directory).stdout
    run(["xmllint", "--noout", "--schema", schema, "-"], directory, stdin=xml)


def observe(directory, sample, frame_fields, *, input_options=()):
    identity = ("stream_index", "pts")
    result = run(["./ffprobe", "-v", "error", "-show_entries", SHOW_ENTRIES, "-of", "json", *input_options, sample],
                 directory)
    rows = json.loads(result.stdout)["packets_and_frames"]
    actual = {"frame": [], "packet": []}
    for row in rows:
        section = row["type"]
        fields = frame_fields if section == "frame" else CURRENT
        if set(row) != {"type", *identity, *fields}:
            raise ValueError(f"unexpected fields for {section} in {directory.name}: {row}")
        if fields == LEGACY + CURRENT and any(row[old] != row[new] for old, new in zip(LEGACY, CURRENT)):
            raise ValueError(f"overlapping names produce different values in {directory.name}: {row}")
        ticks, seconds = fields[-2:]
        actual[section].append(dict(stream_index=row["stream_index"], pts=row["pts"],
                                    ticks=row[ticks], seconds=row[seconds]))
    if not all(actual.values()):
        raise ValueError(f"need both packet and frame observations in {directory.name}")
    return actual


def differences(before, after):
    found = {}
    for section in before:
        if len(before[section]) != len(after[section]):
            raise ValueError(f"unexpected {section} count")
        changed = [(old, new) for old, new in zip(before[section], after[section]) if old != new]
        if changed:
            old, new = changed[0]
            found[section] = dict(count=len(changed), first_expected=old, first_actual=new)
    return found


def wav_duration_errors(observations, *, start=0, end=WAV_SAMPLES, ticks_per_second=WAV_RATE):
    errors = {}
    for section, rows in observations.items():
        next_sample = start
        invalid = []
        for row in rows:
            if row["stream_index"] != 0 or row["pts"] != next_sample or row["ticks"] <= 0:
                raise ValueError(f"{section} does not cover the WAV contiguously at sample {next_sample}: {row}")
            next_sample += row["ticks"]
            seconds = Fraction(row["ticks"], ticks_per_second)
            if abs(Fraction(row["seconds"]) - seconds) > Fraction(1, 2_000_000):
                invalid.append(dict(row, expected_seconds=f"{float(seconds):.6f}"))
        if next_sample != end:
            raise ValueError(f"{section} did not cover the whole interval [{start}, {end})")
        if invalid:
            errors[section] = dict(count=len(invalid), first=invalid[0])
    return errors


def write_wav(path):
    with wave.open(str(path), "wb") as clip:
        clip.setparams((1, 2, WAV_RATE, 0, "NONE", "not compressed"))
        clip.writeframes(bytes(2 * WAV_SAMPLES))


def measure(workspace, archives, jobs):
    wav = workspace / "partial-last-frame.wav"
    write_wav(wav)
    first = next(iter(RELEASES))
    last = next(reversed(RELEASES))
    fixed_fate_input = workspace / first / FATE_INPUT
    releases = {}
    for version, (_, frame_fields) in RELEASES.items():
        tree = workspace / version
        build(tree, archives, version, jobs)
        fate(tree, jobs)
        check_schema(tree, fixed_fate_input, frame_fields)
        nut_rows = observe(tree, fixed_fate_input, frame_fields)
        if version == first:
            approved = nut_rows
        elif changes := differences(approved, nut_rows):
            raise ValueError(f"unexpected duration change in {version} on the fixed NUT: {changes}")
        wav_rows = observe(tree, wav, frame_fields)
        if errors := wav_duration_errors(wav_rows):
            raise ValueError(f"incorrect WAV duration in {version}: {errors}")
        releases[version] = dict(frame_fields=frame_fields, fate_checks=len(FORMATS),
                                 nut_observations={section: len(rows) for section, rows in nut_rows.items()},
                                 wav_ticks={section: [row["ticks"] for row in rows] for section, rows in wav_rows.items()})
    if releases[first]["wav_ticks"] == releases[last]["wav_ticks"]:
        raise ValueError("the fixture did not exercise the changed default WAV packet size")
    _, latest_fields = RELEASES[last]
    original_partition = observe(workspace / last, wav, latest_fields, input_options=("-max_size", "4096"))
    if wav_duration_errors(original_partition) or any(
        [row["ticks"] for row in rows] != releases[first]["wav_ticks"][section]
        for section, rows in original_partition.items()
    ):
        raise ValueError("the original packet size did not reproduce the original WAV partition")

    suspect = workspace / "candidate"
    build(suspect, archives, last, jobs, inject_fault=True)
    if fate(suspect, jobs, check=False):
        raise ValueError("the checked-in upstream references must reject the candidate")
    refs = [suspect / "tests/ref/fate" / f"ffprobe_{name}" for name in FORMATS]
    original = [path.read_bytes() for path in refs]
    fate(suspect, jobs, regenerate=True)
    overwritten = [path.name for path, data in zip(refs, original) if path.read_bytes() != data]
    if len(overwritten) != len(FORMATS):
        raise ValueError(f"expected all writer references to change: {overwritten}")
    fate(suspect, jobs)
    check_schema(suspect, fixed_fate_input, latest_fields)
    nut_mismatches = differences(approved, observe(suspect, fixed_fate_input, latest_fields))
    wav_mismatches = wav_duration_errors(observe(suspect, wav, latest_fields))
    if nut_mismatches.keys() != {"packet"} or wav_mismatches.keys() != {"packet"}:
        raise ValueError(f"expected only packet regressions: {nut_mismatches}, {wav_mismatches}")
    return dict(releases=releases, original_wav_partition_with_max_size=4096,
                injected_candidate=dict(old_fate_rejected=True, regenerated_fate_checks=len(FORMATS),
                                        regenerated_references=overwritten, candidate_xml_valid=True,
                                        prior_nut_observations=nut_mismatches, independent_wav_contract=wav_mismatches))


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("archives", type=Path, help="directory with the three official FFmpeg release archives")
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("--jobs must be positive")
    with TemporaryDirectory(prefix="mizume-ffprobe-duration-") as temporary:
        report = measure(Path(temporary).resolve(), args.archives.resolve(), args.jobs)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
