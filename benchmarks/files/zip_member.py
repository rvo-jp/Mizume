"""Compare a native ZIP member tool with independent ZIP data and held-out failures."""

from argparse import ArgumentParser
from hashlib import file_digest, sha256
from io import BytesIO
import json
from pathlib import Path
import resource
import signal
import struct
from subprocess import run
from tempfile import TemporaryDirectory
import warnings
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


MEMBER = "selected.txt"
LIMIT = 2 * 1024 * 1024
PAYLOAD = b"selected,output\n" * 19


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def fixture(entries, *, method=ZIP_STORED, comment=b""):
    sink = BytesIO()
    with warnings.catch_warnings(), ZipFile(sink, "w", compression=method) as writer:
        warnings.simplefilter("ignore", category=UserWarning)
        for name, data in entries:
            writer.writestr(name, data)
        writer.comment = comment
    return sink.getvalue()


def central_start(data):
    assert data[-22:-18] == b"PK\x05\x06"
    return struct.unpack_from("<I", data, len(data) - 6)[0]


def changing(data, offset, field_format, number):
    output = bytearray(data)
    struct.pack_into(field_format, output, offset, number)
    return output


def wrong_packed_extent(data, change):
    central = central_start(data)
    packed = struct.unpack_from("<I", data, 18)[0]
    payload = data[:central] + b"\0" if change > 0 else data[:central - 1]
    output = bytearray(payload + data[central:])
    struct.pack_into("<I", output, 18, packed + change)
    struct.pack_into("<I", output, central + change + 20, packed + change)
    struct.pack_into("<I", output, len(output) - 6, central + change)
    return output


def verify(binary, writer, root, samples):
    source, output = root / "source.zip", root / "selected"
    expected = sha256(PAYLOAD).hexdigest()
    single = fixture([(MEMBER, PAYLOAD)])
    packed = fixture([(MEMBER, PAYLOAD)], method=ZIP_DEFLATED)
    pair = fixture([(MEMBER, PAYLOAD), ("unselected.txt", b"other data")])
    second = central_start(pair) + 46 + len(MEMBER)
    tests = {}

    def invoke(name=MEMBER, pin=expected, destination=output, *, status=0, diagnostic=None, prepare=None):
        before = {entry.name for entry in root.iterdir()}
        call = run([binary, source, destination, name, pin], capture_output=True, timeout=20, preexec_fn=prepare)
        assert call.returncode == status and not call.stdout, call
        if diagnostic:
            assert json.loads(call.stderr) == {"error": diagnostic}, call
        elif status == 0:
            assert not call.stderr, call
        expected_names = before | ({destination.name} if status == 0 else set())
        assert {entry.name for entry in root.iterdir()} == expected_names, call

    for label, data, content, name in (
        ("selected_store", single, PAYLOAD, MEMBER),
        ("selected_deflate", packed, PAYLOAD, MEMBER),
        ("empty_deflate", fixture([(MEMBER, b"")], method=ZIP_DEFLATED), b"", MEMBER),
        ("unrelated_body", changing(pair, central_start(pair) - 1, "B", 0x77), PAYLOAD, MEMBER),
        ("exact_member_limit", fixture([(MEMBER, b"x"*LIMIT)], method=ZIP_DEFLATED), b"x"*LIMIT, MEMBER),
    ):
        source.write_bytes(data)
        invoke(name, sha256(content).hexdigest())
        assert output.read_bytes() == content
        tests[label] = True

    plain, round_trip = root / "plain", root / "created.zip"
    for text in (b"", b"Boston\n"):
        plain.write_bytes(text)
        run([writer, plain, round_trip, "停留所.txt"], check=True, capture_output=True, timeout=20)
        with ZipFile(round_trip) as archive:
            member = archive.getinfo("停留所.txt")
            assert member.flag_bits == 0x0808
            assert archive.read(member) == text
        source.write_bytes(round_trip.read_bytes())
        invoke("停留所.txt", sha256(text).hexdigest())
        assert output.read_bytes() == text
    tests["zip_store_descriptor_utf8_and_empty"] = True
    corrupt_descriptor = bytearray(round_trip.read_bytes())
    assert corrupt_descriptor[central_start(corrupt_descriptor)-16:central_start(corrupt_descriptor)-12] == b"PK\x07\x08"
    corrupt_descriptor[central_start(corrupt_descriptor)-4] ^= 1

    wrong_crc = changing(changing(single, 14, "<I", 0), central_start(single)+16, "<I", 0)
    cases = [
        ("duplicate_name", fixture([(MEMBER, PAYLOAD), (MEMBER, PAYLOAD)]), 65, None),
        ("absent_name", fixture([("other.txt", PAYLOAD)]), 67, None),
        ("mismatched_local_name", changing(single, 30, "B", ord("x")), 65, None),
        ("mismatched_local_encoding", changing(single, 8, "<H", ZIP_DEFLATED), 65, None),
        ("descriptor_mismatch", corrupt_descriptor, 65, None),
        ("bad_crc", wrong_crc, 65, "crc_mismatch"),
        ("long_deflate", wrong_packed_extent(packed, 1), 65, None),
        ("short_deflate", wrong_packed_extent(packed, -1), 65, None),
        ("following_member_overlap", changing(pair, second+42, "<I", 30+len(MEMBER)+2), 65, None),
        ("overlapping_local_offsets", changing(pair, second+42, "<I", 0), 65, None),
        ("archive_comment", fixture([(MEMBER, PAYLOAD)], comment=b"outside profile"), 65, None),
        ("multi_disk", changing(single, len(single)-18, "<H", 1), 65, None),
        ("directory_count", changing(changing(single, len(single)-14, "<H", 2), len(single)-12, "<H", 2), 65, None),
        ("expanded_limit_plus_one", fixture([(MEMBER, b"x"*(LIMIT+1))], method=ZIP_DEFLATED), 65, None),
    ]
    output.write_bytes(b"old bytes")
    inode = output.stat().st_ino
    for label, data, status, diagnostic in cases:
        source.write_bytes(data)
        try:
            if label == "descriptor_mismatch":
                invoke("停留所.txt", sha256(text).hexdigest(), status=status, diagnostic=diagnostic)
            else:
                invoke(status=status, diagnostic=diagnostic)
        except AssertionError as error:
            raise AssertionError(label) from error
        assert output.stat().st_ino == inode and output.read_bytes() == b"old bytes"
        tests[label] = True
    source.write_bytes(single)
    invoke(pin="0"*64, status=65, diagnostic="sha256_mismatch")
    assert output.stat().st_ino == inode and output.read_bytes() == b"old bytes"
    tests["sha256_mismatch"] = True
    invoke(pin="not-a-hash", status=64)
    assert output.stat().st_ino == inode and output.read_bytes() == b"old bytes"
    tests["invalid_sha256"] = True

    invoke(destination=source, status=65, diagnostic="output_input_alias")
    assert source.read_bytes() == single
    link = root / "link"
    link.symlink_to(output)
    invoke(destination=link, status=65, diagnostic="output_not_regular")
    assert link.is_symlink() and output.read_bytes() == b"old bytes"
    tests["protected_destination"] = True

    def small_output_limit():
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        resource.setrlimit(resource.RLIMIT_FSIZE, (8, 8))

    invoke(status=74, prepare=small_output_limit)
    assert output.stat().st_ino == inode and output.read_bytes() == b"old bytes"
    tests["write_failure"] = True

    inputs = {}
    for archive_name, pin in samples:
        archive_path = Path(archive_name).resolve()
        result = run([binary, archive_path, output, "stops.txt", pin], capture_output=True, timeout=20)
        assert result.returncode == 0 and not result.stdout and not result.stderr, result
        with ZipFile(archive_path) as reference:
            matches = [entry for entry in reference.infolist() if entry.filename == "stops.txt"]
            entry, = matches
            data = reference.read(entry)
            assert sha256(data).hexdigest() == pin
        assert output.read_bytes() == data
        inputs[archive_path.name] = dict(member_bytes=len(data), member_sha256=digest(output),
                                         archive_bytes=archive_path.stat().st_size)
    return tests, inputs


def main():
    parser = ArgumentParser(description=__doc__)
    absolute = lambda value: Path(value).resolve()
    parser.add_argument("binary", type=absolute)
    parser.add_argument("zip_store", type=absolute)
    parser.add_argument("--mbta", nargs=2, action="append", default=[])
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-zip-independent-") as name:
        tests, inputs = verify(args.binary, args.zip_store, Path(name), args.mbta)
        print(json.dumps(dict(executable_sha256=digest(args.binary), conditions=tests, actual_archives=inputs), indent=2))


if __name__ == "__main__":
    main()
