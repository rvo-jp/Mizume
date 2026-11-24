"""Run a fixed old native client against pinned utf8proc and Unicode releases (macOS)."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


RELEASES = (
    ("2.7.0", "14.0.0", "8ca6144c85c165987cb1c5d8395c7314e13d4cd7",
     "ddc7d4d1f3838573b94fc5d83ff7217e63c47b22ae1cd40c5fe1a54efc15589b"),
    ("2.8.0", "15.0.0", "1cb28a66ca79a0845e99433fd1056257456cef8b",
     "0d2080d0def294a4b7660801cc03ddfe5866ff300c789c2cc1b50fd7802b2d97"),
    ("2.9.0", "15.1.0", "34db3f7954e9298e89f42641ac78e0450f80a70d",
     "ed9c5e92fd0911ccbeeb63c97cb19c519ea272ff1112ce843abd991582dd848f"),
    ("2.10.0", "16.0.0", "a1b99daa2a3393884220264c927a48ba1251a9c6",
     "ee2b9354d270ac061b29f09662cafea06341d77e704b8cc6bd72aaeeda363cb5"),
)


def corpus(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"corpus digest differs: {path}")
    cases = {}
    frequencies = Counter()
    for line in data.decode().splitlines():
        tokens = line.partition("#")[0].split()
        if not tokens:
            continue
        marks = tokens[::2]
        points = tuple(int(x, 16) for x in tokens[1::2])
        if (len(marks) != len(points) + 1 or not points or marks[0] != "÷"
                or marks[-1] != "÷" or set(marks) - {"×", "÷"}):
            raise ValueError(f"bad boundary sequence in {path}")
        expected = "".join("1" if x == "÷" else "0" for x in marks[1:-1])
        if cases.setdefault(points, expected) != expected:
            raise ValueError("inconsistent expectations for the same sequence")
        frequencies[points] += 1
    if not cases:
        raise ValueError("empty test corpus")
    return cases, frequencies


def library(repo, root, version, commit):
    project = root / version
    project.mkdir()
    for name in ("utf8proc.c", "utf8proc.h", "utf8proc_data.c"):
        data = subprocess.check_output(["git", "-C", repo, "show", f"{commit}:{name}"])
        (project / name).write_bytes(data)
    subprocess.run(["clang", "-O2", "-std=c99", "-dynamiclib", project / "utf8proc.c",
                    "-Wl,-install_name,@rpath/libutf8proc.dylib", "-o", project / "libutf8proc.dylib"],
                   check=True)
    return project


def build_client(root, oldest):
    client = root / "client"
    subprocess.run(["clang", "-std=c17", "-Werror", "-I", oldest, Path(__file__).with_name("client.c"),
                    oldest / "libutf8proc.dylib", "-o", client], check=True)
    return client


def run_client(client, project, version, ucd, sequences, extra_env=None, args=()):
    payload = "".join(f"{len(seq)} " + " ".join(map(str, seq)) + "\n" for seq in sequences)
    env = {**os.environ, "DYLD_LIBRARY_PATH": str(project), **(extra_env or {})}
    lines = subprocess.check_output([client, *args], env=env, input=payload, text=True).splitlines()
    if lines[0] != f"{version} {ucd}":
        raise ValueError(f"wrong loaded library: {lines[0]}")
    answers = dict(zip(sequences, lines[1:], strict=True))
    if any(len(ans) != len(seq)-1 or set(ans) - {"0", "1"} for seq, ans in answers.items()):
        raise ValueError("incomplete native decision stream")
    return answers


def compare(repo, inputs, root):
    all_cases = {}
    builds = {}
    for version, ucd, commit, digest in RELEASES:
        pinned = subprocess.check_output(["git", "-C", repo, "rev-parse", f"v{version}^{{commit}}"],
                                         text=True).strip()
        if pinned != commit:
            raise ValueError(f"mismatched tag v{version}")
        all_cases[ucd] = corpus(inputs / f"GraphemeBreakTest-{ucd}.txt", digest)
        builds[version] = library(repo, root, version, commit)
    client = build_client(root, builds[RELEASES[0][0]])
    sequences = sorted(set().union(*(tests for tests, _ in all_cases.values())))
    grade = {}
    for version, ucd, _, _ in RELEASES:
        answers = run_client(client, builds[version], version, ucd, sequences)
        grade[version] = {}
        for test_version, (tests, freq) in all_cases.items():
            failures = [seq for seq, expected in tests.items() if answers[seq] != expected]
            grade[version][test_version] = dict(
                unique=len(tests), lines=sum(freq.values()), failed_unique=len(failures),
                failed_lines=sum(freq[key] for key in failures),
                tested_boundaries=sum(len(tests[key]) * freq[key] for key in tests),
                wrong_boundaries=sum(freq[key] * sum(a != b for a, b in zip(answers[key], tests[key]))
                                     for key in failures),
                witness=({"codepoints": failures[0], "expected": tests[failures[0]],
                          "actual": answers[failures[0]]} if failures else None))
    changes = {}
    for (_, old, _, _), (_, new, _, _) in zip(RELEASES, RELEASES[1:]):
        a, b = all_cases[old][0], all_cases[new][0]
        shared = a.keys() & b.keys()
        changes[f"{old}..{new}"] = dict(added=len(b.keys()-a.keys()), removed=len(a.keys()-b.keys()),
                                       common=len(shared), changed=sum(a[k] != b[k] for k in shared))
    return dict(matrix=grade, corpus_changes=changes, unique_union=len(sequences))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path)
    parser.add_argument("ucd", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        print(json.dumps(compare(args.upstream.resolve(), args.ucd, Path(temp)), indent=2))


if __name__ == "__main__":
    main()
