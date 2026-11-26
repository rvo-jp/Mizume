"""Calibrate standard Git merges followed by the same native public-value checks."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from benchmarks.migration.concurrent_changes import CASES, read_exports


def git(project, *args, check=True):
    # The calibration owns this temporary repo. Use reproducible commits and local tools.
    env = {**os.environ, "GIT_CONFIG_GLOBAL":os.devnull, "GIT_CONFIG_NOSYSTEM":"1",
           "GIT_AUTHOR_DATE":"2000-01-01T00:00:00Z", "GIT_COMMITTER_DATE":"2000-01-01T00:00:00Z"}
    return subprocess.run(["git", "-c", "user.name=Benchmark", "-c", "user.email=benchmark@example.invalid",
                           "-c", "core.hooksPath=/dev/null", *args], cwd=project, env=env, capture_output=True,
                          check=check, text=True, timeout=30)


def commit(project, message):
    git(project, "add", ".")
    git(project, "commit", "--quiet", "-m", message)
    return git(project, "rev-parse", "HEAD").stdout.strip()


def definition(project, arm, name, value):
    if arm == "rust":
        (project / (name+".rs")).write_text(f"pub fn value() -> i32 {{ {value} }}\n")
    else:
        (project / (name+".cpp")).write_text(f'#include <cstdint>\nextern "C" std::int32_t {name}() {{ return {value}; }}\n')


def seed(project, arm):
    for name in ("x", "y", "z"):
        definition(project, arm, name, 0)
    if arm == "rust":
        source = "".join(f'mod {n};\n#[unsafe(export_name="{n}")]\npub extern "C" fn export_{n}() -> i32 {{ {n}::value() }}\n'
                         for n in ("x", "y", "z"))
        source += '#[unsafe(no_mangle)]\npub extern "C" fn product() -> i32 { x::value().wrapping_mul(y::value()) }\n'
        (project/"lib.rs").write_text(source)
    else:
        (project/"product.cpp").write_text('#include <cstdint>\nextern "C" std::int32_t x(), y();\n'
                                          'extern "C" std::int32_t product() { return x() * y(); }\n')


def observe(project, arm, path):
    if arm == "rust":
        args = ["rustc", "--edition=2024", "--crate-type=cdylib", "-O", "lib.rs"]
    else:
        args = ["clang++", "-std=c++17", "-fwrapv", "-O2", "-dynamiclib", "x.cpp", "y.cpp", "z.cpp", "product.cpp"]
    subprocess.run([*args, "-o", path], cwd=project, check=True, capture_output=True, timeout=30)
    return read_exports(path)


def replay(root, arm):
    project = root/arm
    project.mkdir()
    git(project, "init", "--quiet")
    seed(project, arm)
    base = commit(project, "Common release")
    original = observe(project, arm, root/f"{arm}-base.dylib")
    if original != dict(x=0, y=0, z=0, product=0):
        raise ValueError("invalid initial exports")
    for case, intents in CASES.items():
        heads, branches = [], []
        for i, (name, value) in enumerate(intents):
            git(project, "checkout", "--quiet", "--detach", base)
            definition(project, arm, name, value)
            heads.append(commit(project, f"{case} branch {i}"))
            values = observe(project, arm, root/f"{arm}-{case}-{i}.dylib")
            if values != {**original, name:value}:
                raise ValueError("incorrect native branch")
            branches.append(values)
        if git(project, "merge-base", *heads).stdout.strip() != base:
            raise ValueError("branches have the wrong common ancestor")
        for first, second in ((0, 1), (1, 0)):
            git(project, "checkout", "--quiet", "--detach", heads[first])
            attempt = git(project, "merge", "--no-commit", "--no-ff", heads[second], check=False)
            conflicts = git(project, "diff", "--name-only", "--diff-filter=U").stdout.splitlines()
            candidate = None
            if case == "same_location":
                if attempt.returncode != 1 or conflicts != ["x.rs" if arm=="rust" else "x.cpp"]:
                    raise ValueError("missing same-location conflict")
                status = "text_conflict"
            else:
                if attempt.returncode or conflicts:
                    raise ValueError("unexpected Git conflict")
                candidate = observe(project, arm, root/f"{arm}-{case}-{first}-merged.dylib")
                want = {**branches[first], intents[second][0]:intents[second][1],
                        "product":6 if case=="shared_contract" else 0}
                if candidate != want:
                    raise ValueError("unexpected public behavior after Git merge")
                status = "native_contract_failed" if candidate["product"] else "accepted"
            if status == "accepted":
                final_head = commit(project, "Accept verified merge")
                parents = git(project, "rev-parse", "HEAD^1", "HEAD^2").stdout.splitlines()
                if parents != [heads[first], heads[second]]:
                    raise ValueError("a submitted branch was lost")
            else:
                git(project, "merge", "--abort")
                final_head = git(project, "rev-parse", "HEAD").stdout.strip()
                if final_head != heads[first]:
                    raise ValueError("failed merge moved the current branch")
            if git(project, "status", "--porcelain").stdout:
                raise ValueError("unfinished or dirty merge")
            final = observe(project, arm, root/f"{arm}-{case}-{first}-final.dylib")
            if final != (candidate if status=="accepted" else branches[first]):
                raise ValueError("published native values differ from the decision")
            yield {"arm":arm, "case":case, "first_branch":first, "base":base, "branches":heads, "intents":intents,
                   "branch_values":branches, "text_conflicts":conflicts, "candidate":candidate, "status":status,
                   "final_head":final_head, "final":final}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        for language in ("rust", "cpp"):
            for record in replay(Path(tmp).resolve(), language):
                print(json.dumps(record), flush=True)
