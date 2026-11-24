"""Find release differences over Unicode scalars and reachable grapheme-break states."""
import argparse
from collections import Counter, deque
import ctypes
import json
from pathlib import Path
import subprocess
import tempfile

from releases import RELEASES, build_client, library, run_client


I32 = ctypes.c_int32
Buffer = ctypes.c_uint16 * 0x110000


class BoundaryStream:
    def step(self, previous, current, state):
        memory = I32(state)
        boundary = self.split(previous, current, ctypes.byref(memory))
        return boundary, memory.value

    def run(self, sequence):
        state = 0
        result = []
        for a, b in zip(sequence, sequence[1:]):
            boundary, state = self.step(a, b, state)
            result.append(int(boundary))
        return result



class Release(BoundaryStream):
    def __init__(self, repo, root, details, use_incb):
        version, ucd, commit, _ = details
        project = library(repo, root, version, commit)
        self.native = ctypes.CDLL(str(project / "libutf8proc.dylib"))
        for symbol, expected in [("utf8proc_version", version), ("utf8proc_unicode_version", ucd)]:
            func = getattr(self.native, symbol)
            func.restype = ctypes.c_char_p
            if func().decode() != expected:
                raise ValueError(f"wrong native library for {version}")
        so = project / "properties.dylib"
        subprocess.run(["clang", "-std=c17", "-O2", "-dynamiclib", "-I", project,
                        f"-DWITH_INCB={int(use_incb)}", Path(__file__).with_name("properties.c"),
                        "-o", so], check=True)
        adapter = ctypes.CDLL(str(so))
        lookup = self.native.utf8proc_get_property
        adapter.boundary_properties.argtypes = [ctypes.POINTER(ctypes.c_uint16), ctypes.c_void_p]
        adapter.boundary_properties.restype = None
        self.properties = Buffer()
        adapter.boundary_properties(self.properties, lookup)
        self.split = self.native.utf8proc_grapheme_break_stateful
        self.split.argtypes = [I32, I32, ctypes.POINTER(I32)]
        self.split.restype = ctypes.c_bool



def compare(old, new, allowed=None):
    # A joint class has identical inputs to each release's transition function.
    representatives = {}
    total = 0
    for cp in range(0x110000):
        if 0xd800 <= cp <= 0xdfff or (allowed is not None and not allowed[cp]):
            continue
        pair = (old.properties[cp], new.properties[cp])
        representatives.setdefault(pair, cp)
        total += 1
    chars = list(representatives.values())
    parents = {(cp, 0, 0): None for cp in chars}
    queue = deque(parents)
    differences = Counter()
    witnesses = {}
    while queue:
        current = queue.popleft()
        prev, before_state, after_state = current
        for cp in chars:
            before, s = old.step(prev, cp, before_state)
            after, t = new.step(prev, cp, after_state)
            if before != after:
                kind = "added_break" if after else "removed_break"
                differences[kind] += 1
                if kind not in witnesses:
                    seq = [cp]
                    ancestor = current
                    while ancestor is not None:
                        seq.append(ancestor[0])
                        ancestor = parents[ancestor]
                    seq.reverse()
                    expected, actual = old.run(seq), new.run(seq)
                    if expected[-1] != before or actual[-1] != after:
                        raise ValueError("witness replay differs from explored transition")
                    witnesses[kind] = dict(codepoints=seq, old=expected, new=actual)
            dest = (cp, s, t)
            if dest not in parents:
                parents[dest] = current
                queue.append(dest)
    return dict(scalars=total, joint_classes=len(chars),
                reachable_states=len(parents), transitions=len(parents) * len(chars),
                differing_transitions=dict(differences), shortest_witnesses=witnesses)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        versions = [Release(args.upstream.resolve(), Path(temp), details, i >= 2)
                    for i, details in enumerate(RELEASES)]
        client = build_client(Path(temp), Path(temp) / RELEASES[0][0])
        report = {}
        for i, (old, new) in enumerate(zip(versions, versions[1:])):
            result = compare(old, new)
            witnesses = list(result["shortest_witnesses"].values())
            sequences = [tuple(w["codepoints"]) for w in witnesses]
            for tag, details in (("old", RELEASES[i]), ("new", RELEASES[i+1])):
                version, ucd, _, _ = details
                answers = run_client(client, Path(temp) / version, version, ucd, sequences)
                for seq, witness in zip(sequences, witnesses):
                    if list(map(int, answers[seq])) != witness[tag]:
                        raise ValueError("published ABI disagrees with witness")
            report[f"{RELEASES[i][0]}..{RELEASES[i+1][0]}"] = result
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
