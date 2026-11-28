"""Derive revision scopes from old formatting outputs and replay public releases."""

from argparse import ArgumentParser
import ctypes
from hashlib import sha256
import json
import math
from pathlib import Path
from random import Random
import struct
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from benchmarks.compatibility.fmt import fmt_state_revisions as fmt
from benchmarks.compatibility.zlib.zlib_count_contract import command
from benchmarks.native.native_format import SHARED_COMPILER_OPTIONS, library_name


SQLITE = {
    "3.50.4": ("3500400", "1d3049dd0f830a025a53105fc79fd2ab9431aea99e137809d064d8ee8356b032"),
    "3.51.2": ("3510200", "6e2a845a493026bdbad0618b2b5a0cf48584faab47384480ed9f592d912f23ec"),
}
SQLITE_FORMATS = ("%#.2f", "%+#.2f", "%.2f")
FMT_FORMATS = {"report_number": "{:#}", "report_column": "{:08}"}


def input_bits(values):
    return {struct.unpack("=Q", struct.pack("=d", value))[0] for value in values}


def fmt_samples():
    bits = input_bits((0.0, -0.0, math.inf, -math.inf, math.nan, 1e23, 1e-12))
    bits.update(input_bits(range(-8192, 8193)))
    for exponent in range(-1074, 1024):
        power = math.ldexp(1.0, exponent)
        neighbors = (math.nextafter(power, 0.0), power, math.nextafter(power, math.inf))
        bits.update(input_bits(value for neighbor in neighbors for value in (neighbor, -neighbor)))
    rng = Random(426061)
    bits.update(rng.getrandbits(64) for _ in range(32768))
    return sorted(bits)


def sqlite_samples():
    bits = input_bits(value / 100_000 for value in range(-20_000, 20_001))
    boundary = -0.005
    bits.update(input_bits((boundary, math.nextafter(boundary, -math.inf), math.nextafter(boundary, math.inf),
                            math.inf, -math.inf, 1e20)))
    return sorted(bits)


def sample_receipt(samples):
    digest = sha256(b"".join(value.to_bytes(8, "big") for value in samples)).hexdigest()
    return dict(count=len(samples), ieee754_bits_sha256=digest)


def fmt_outputs(library, symbols, samples):
    output = ctypes.create_string_buffer(64)
    results = {}
    for symbol, format_string in symbols.items():
        render = getattr(library, symbol)
        render.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t)
        render.restype = ctypes.c_int
        strings = []
        for bits in samples:
            argument = struct.pack("=Q", bits)
            size = render(output, len(output), argument, len(argument))
            if not 0 <= size <= len(output):
                raise ValueError(f"{symbol} produced invalid length {size}")
            strings.append(output.raw[:size].decode("ascii"))
        results[format_string] = strings
    return results


def build_sqlite(source, version, directory):
    package, expected = SQLITE[version]
    archive = source / f"sqlite-amalgamation-{package}.zip"
    if sha256(archive.read_bytes()).hexdigest() != expected:
        raise ValueError(f"unexpected SQLite archive hash for {version}")
    directory.mkdir()
    c_source = directory / "sqlite3.c"
    with ZipFile(archive) as zipped:
        c_source.write_bytes(zipped.read(f"sqlite-amalgamation-{package}/sqlite3.c"))
    image = directory / library_name("format")
    command(["clang", "-O2", "-DSQLITE_THREADSAFE=0", "-DSQLITE_OMIT_LOAD_EXTENSION",
             *SHARED_COMPILER_OPTIONS, c_source, "-o", image], directory)
    library = ctypes.CDLL(str(image))
    library.sqlite3_libversion.argtypes = ()
    library.sqlite3_libversion.restype = ctypes.c_char_p
    if library.sqlite3_libversion() != version.encode():
        raise ValueError(f"native library does not match SQLite {version}")
    return library


def sqlite_outputs(library, samples):
    render = library.sqlite3_mprintf
    render.argtypes = (ctypes.c_char_p,)
    render.restype = ctypes.c_void_p
    release = library.sqlite3_free
    release.argtypes = (ctypes.c_void_p,)
    release.restype = None
    results = {}
    for format_string in SQLITE_FORMATS:
        encoded = format_string.encode("ascii")
        strings = []
        for bits in samples:
            value, = struct.unpack("=d", struct.pack("=Q", bits))
            pointer = render(encoded, ctypes.c_double(value))
            if pointer is None:
                raise ValueError("SQLite did not allocate a formatted result")
            try:
                strings.append(ctypes.string_at(pointer).decode("ascii"))
            finally:
                release(pointer)
        results[format_string] = strings
    return results


def space_pad_nonfinite(text):
    token = text.lstrip("0")
    if token in {"inf", "-inf", "nan", "-nan"}:
        return token.rjust(len(text))
    return text


def remove_alternate_zero(text):
    return text[:-1] if text.endswith(".0") else text


def suppress_negative_zero(text):
    return "0.00" if text == "-0.00" else text


def check_revision(samples, old, candidate, transform):
    expected, regressions, changed = 0, 0, 0
    witness = None
    for bits, prior, observed in zip(samples, old, candidate, strict=True):
        desired = transform(prior)
        expected += prior != desired
        changed += prior != observed
        if desired != observed:
            regressions += 1
            if witness is None:
                witness = dict(bits=f"{bits:016x}", baseline=prior, expected=desired, actual=observed)
    result = dict(expected_changes=expected, observed_changes=changed, mismatches=regressions)
    if witness is not None:
        result["first_mismatch"] = witness
    return result


def compare(samples, baseline, candidate, *, rules=()):
    declared = dict(rules)
    if baseline.keys() != candidate.keys() or declared.keys() - baseline.keys():
        raise ValueError("format names differ from the revision scope")
    return {name: check_revision(samples, old, candidate[name], declared.get(name, lambda text: text))
            for name, old in baseline.items()}


def fmt_trial(root, sources):
    archives = fmt.prepare(root, sources)
    samples = fmt_samples()
    outputs = {}
    source = root / "adapter.cpp"
    source.write_text(fmt.control_source("cpp"))
    for version, archive in archives.items():
        image = root / library_name(version)
        command(["clang++", "-O2", "-fvisibility=hidden", *SHARED_COMPILER_OPTIONS,
                 source, archive, "-o", image], root)
        outputs[version] = fmt_outputs(ctypes.CDLL(str(image)), FMT_FORMATS, samples)
    trials = {}
    for name, previous, version, rules in (
        ("nonfinite_padding", fmt.OLD, fmt.PADDING, (("{:08}", space_pad_nonfinite),)),
        ("carry_forward", fmt.PADDING, fmt.INTERMEDIATE, ()),
        ("alternate_integral", fmt.INTERMEDIATE, fmt.ALTERNATE, (("{:#}", remove_alternate_zero),)),
        ("unrelated_fault", fmt.INTERMEDIATE, fmt.FAULT, (("{:#}", remove_alternate_zero),)),
    ):
        trials[name] = compare(samples, outputs[previous], outputs[version], rules=rules)
    assert all(group["mismatches"] == 0 for name, cases in trials.items() if name != "unrelated_fault"
               for group in cases.values())
    fault = trials["unrelated_fault"]["{:#}"]
    assert fault["mismatches"] == 1 and fault["first_mismatch"]["expected"] == "1.e+23"
    assert trials["alternate_integral"]["{:#}"]["expected_changes"] > 10_000
    return dict(inputs=sample_receipt(samples), revisions=trials)


def sqlite_trial(root, sources):
    samples = sqlite_samples()
    old, new = (sqlite_outputs(build_sqlite(sources, version, root / version), samples) for version in SQLITE)
    observed = compare(samples, old, new, rules=(("%#.2f", suppress_negative_zero),))
    assert all(row["mismatches"] == 0 for row in observed.values())
    assert observed["%#.2f"]["expected_changes"] > 0
    return dict(inputs=sample_receipt(samples), revisions=observed)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--fmt", type=Path, required=True)
    parser.add_argument("--sqlite", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="mizume-format-revisions-") as directory:
        root = Path(directory)
        print(json.dumps(dict(fmt=fmt_trial(root, args.fmt.resolve()),
                              sqlite=sqlite_trial(root, args.sqlite.resolve())),
                         indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
