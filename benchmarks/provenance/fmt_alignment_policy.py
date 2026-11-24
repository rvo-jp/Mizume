"""Follow the accepted native width control through a change in default alignment."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from fmt_field_buffer import METHODS

REV = "e76a9520"


def run(repo, work):
    driver = Path(__file__).with_name("fmt_field_buffer.cc")
    states = {}
    outputs = {}
    for label, ref in (("parent", REV+"^1"), ("merged", REV)):
        commit = subprocess.check_output(["git", "-C", repo, "rev-parse", ref], text=True).strip()
        source = work/label
        source.mkdir()
        # Materialize only tracked headers from the pinned repository.
        paths = subprocess.check_output(["git", "-C", repo, "ls-tree", "-r", "--name-only", commit, "include"],
                                        text=True).splitlines()
        for path in paths:
            target = source/path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(subprocess.check_output(["git", "-C", repo, "show", f"{commit}:{path}"]))
        binary = source/"check"
        subprocess.run(["clang++", "-std=c++17", "-O2", "-DFMT_HEADER_ONLY", "-I", source/"include",
                        driver, "-o", binary], check=True)
        def lines(method, action):
            raw = subprocess.check_output([binary, str(method), action]).splitlines()
            if len(raw) != 840 or not all(s.startswith(b"|") for s in raw):
                raise ValueError("incomplete native output")
            return raw

        direct = lines(0, "default")
        outputs[label] = direct
        explicit = lines(0, "right")
        states[label] = dict(commit=commit, native_sha256=sha256(b"\n".join(direct)).hexdigest(),
                             explicit_right_vs_default=sum(a != b for a,b in zip(explicit, direct, strict=True)),
                             methods={})
        for i, name in enumerate(METHODS[1:], 1):
            delegated = lines(i, "preserve")
            frozen = lines(i, "freeze")
            always_right = lines(i, "default")
            states[label]["methods"][name] = dict(
                frozen_matches=sum(a==b for a,b in zip(frozen,direct,strict=True)),
                delegate_matches=sum(a==b for a,b in zip(delegated,direct,strict=True)),
                always_right_matches=sum(a==b for a,b in zip(always_right,direct,strict=True)))
    changed = [i for i,(a,b) in enumerate(zip(outputs["parent"],outputs["merged"],strict=True)) if a!=b]
    return dict(states=states, cases=len(outputs["parent"]), changed=len(changed),
                changed_value_indices=sorted({i%14 for i in changed}),
                witness=[outputs[state][changed[0]].decode() for state in ("parent","merged")] if changed else [])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path)
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(cli.parse_args().repo.resolve(), Path(tmp)), indent=2, sort_keys=True))
