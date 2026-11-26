"""Run the published billing dependency examples in temporary project copies (Python 3.10+)."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

VARIANTS = ("ordinary", "substitute_old", "substitute_new")


def run_variant(project, arm, variant):
    fixtures = project / "tests/dependency" / variant
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve() / "project"
        shutil.copytree(project, work, ignore=shutil.ignore_patterns(".git", ".cache", "target"))
        suffix = ".rs" if arm == "rust" else ".cpp"
        if variant != "ordinary":
            boundary = ("legacy" if variant == "substitute_old" else "adjustable") + suffix
            shutil.copyfile(fixtures / boundary, work / boundary)
        client = work / "tests" / ("public_examples" + suffix)
        shutil.copyfile(fixtures / client.name, client)
        if arm == "rust":
            command = ["cargo", "test", "--offline", "--test", "public_examples", "--", "--nocapture", "--test-threads=1"]
        else:
            libs = sorted(p for p in work.rglob("*") if p.suffix in (".cc", ".cpp", ".cxx")
                          and p.relative_to(work).parts[0] != "tests")
            command = [str(Path(tmp).resolve() / "dependency-example")]
            subprocess.run(["clang++", "-std=c++20", "-O2", "-fwrapv", "-I", work, *libs, client, "-o", *command],
                           cwd=work, check=True, timeout=60)
        return subprocess.run(command, cwd=work, capture_output=True, text=True, timeout=60)


if __name__ == "__main__":
    root = Path.cwd().resolve()
    arm = "rust" if (root / "Cargo.toml").is_file() else "cpp"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--variant", choices=VARIANTS)
    args = parser.parse_args()
    if args.variant:
        result = run_variant(root, arm, args.variant)
        print(result.stdout)
        print(result.stderr)
        raise SystemExit(result.returncode)
    ok = True
    for variant in VARIANTS:
        result = run_variant(root, arm, variant)
        print(variant, result.stdout, result.stderr, sep="\n")
        ok &= result.returncode == 0
    raise SystemExit(0 if ok else 1)
