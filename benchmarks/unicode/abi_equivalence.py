"""Check the compiled rules against each pinned upstream throughout reachable streams."""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import tempfile

from coctra_machine import build
from machine import compile_rules
from releases import RELEASES, build_client, corpus, run_client
from specification import Specification, assignment_mask
from state_diff import BoundaryStream, I32, Release, compare


def build_bridge(binary, candidate, spec, oldest, layout="branches"):
    path, _, _ = build(binary, candidate, spec, compile_rules(spec), layout)
    so = candidate / "libutf8proc.dylib"
    subprocess.run(["clang", "-std=c17", "-O2", "-dynamiclib", "-I", oldest,
                    f'-DUNICODE_RELEASE="{spec.version}"', Path(__file__).with_name("bridge.c"), path,
                    "-Wl,-rpath,@loader_path", "-Wl,-install_name,@rpath/libutf8proc.dylib",
                    "-o", so], check=True)
    return path, so


def evaluate(binary, assets, repo, root, unassigned_other, layout):
    client = None
    for i, details in enumerate(RELEASES):
        version, ucd, _, digest = details
        upstream = Release(repo, root, details, i >= 2)
        oldest = root / RELEASES[0][0]
        if client is None:
            client = build_client(root, oldest)
        candidate = root / ("coctra-" + ucd)
        candidate.mkdir()
        spec = Specification(assets, ucd, unassigned_other=unassigned_other)
        path, so = build_bridge(binary, candidate, spec, oldest, layout)
        native = ctypes.CDLL(str(so))
        rules = NativeRules(native, spec.classes)
        native.utf8proc_version.restype = ctypes.c_char_p
        if native.utf8proc_version() != b"coctra-rules":
            raise ValueError("candidate bridge did not load")
        classify = ctypes.CDLL(str(path)).grapheme_class
        classify.argtypes, classify.restype = [I32], I32
        if any(classify(cp) != group for cp, group in enumerate(spec.classes)
               if not 0xd800 <= cp <= 0xdfff):
            raise ValueError("classification of the generated library differs")
        assigned = assignment_mask(assets, ucd)
        report = compare(upstream, rules)
        assigned_report = compare(upstream, rules, allowed=assigned)
        tests, freq = corpus(assets / f"GraphemeBreakTest-{ucd}.txt", digest)
        samples = sorted(tests.keys() | {tuple(w["codepoints"])
                                        for w in report["shortest_witnesses"].values()})
        answers = run_client(client, candidate, "coctra-rules", ucd, samples)
        for witness in report["shortest_witnesses"].values():
            seq = tuple(witness["codepoints"])
            if answers[seq] != "".join(map(str, witness["new"])):
                raise ValueError("unchanged client did not reproduce the difference")
        reps = {}
        for cp in range(0x110000):
            if not 0xd800 <= cp <= 0xdfff:
                reps.setdefault((upstream.properties[cp], spec.classes[cp]), cp)
        null_differences = [[a, b] for a in reps.values() for b in reps.values()
                            if upstream.split(a, b, None) != rules.split(a, b, None)]
        yield dict(utf8proc=version, unicode=ucd, official_lines=sum(freq.values()),
                   old_client_failures=sum(freq[s] for s in tests if answers[s] != tests[s]),
                   null_state_pairs=len(reps)**2, null_state_differences=null_differences,
                   stream=report, assigned_only=assigned_report)


class NativeRules(BoundaryStream):
    def __init__(self, library, properties):
        self.properties = properties
        self.split = library.utf8proc_grapheme_break_stateful
        self.split.argtypes = [I32, I32, ctypes.POINTER(I32)]
        self.split.restype = ctypes.c_bool


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("ucd", type=Path)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("--unassigned-other", action="store_true",
                        help="compare the explicit upstream-compatibility contract")
    parser.add_argument("--layout", choices=("branches", "tables"), default="branches")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        for record in evaluate(args.binary.resolve(), args.ucd, args.upstream.resolve(), Path(temp),
                               args.unassigned_other, args.layout):
            print(json.dumps(record), flush=True)
