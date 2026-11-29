"""Calibrate Rust controls for the 200-branch structured sum extension."""
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory

COUNT = 200
OLD = "enum Outcome { Present(u64), Skipped(u64) }\n"
EXTENDED = "enum Outcome { Present(u64), Skipped(u64), Deferred(u64) }\n"
UNRELATED = """
enum Other { Present(u64), Skipped(u64) }
fn other(value: Other) -> u64 {
    match value { Other::Present(n) | Other::Skipped(n) => n }
}
"""
SHARED = """
enum Category { Present(u64), Skipped(u64) }
impl Outcome {
    fn category(self) -> Category {
        match self {
            Self::Present(n) => Category::Present(n),
            Self::Skipped(n) => Category::Skipped(n),
        }
    }
}
"""


def clients(subject, category):
    return "".join(
        f"""fn value_{i}(input: Outcome) -> u64 {{
    match {subject} {{
        {category}::Present(_) => {i},
        {category}::Skipped(n) => n + {i},
    }}
}}
"""
        for i in range(COUNT)
    )


def observations(extended):
    rows = [(i, "Skipped", 53) for i in range(COUNT)]
    if extended:
        rows.extend((i, "Deferred", 197) for i in (0, 1, 99, 199))
    checks = "".join(
        f"    assert_eq!(value_{i}(Outcome::{variant}({value})), {i + value});\n"
        for i, variant, value in rows
    )
    return ("fn main() {\n" + checks + "    assert_eq!(other(Other::Skipped(12)), 12);\n"
            "    assert_eq!(other(Other::Present(13)), 13);\n}\n")


def compile_and_observe(root, source, *, missing_arms=False):
    input_file, executable = root / "control.rs", root / "control"
    input_file.write_text(source)
    result = run(
        ["rustc", "--edition=2024", "--error-format=json", "-A", "dead_code", input_file, "-o", executable],
        check=False, capture_output=True, text=True, timeout=30,
    )
    if missing_arms:
        if result.returncode == 0:
            raise ValueError("Rust accepted the missing branches")
        diagnostics = [json.loads(line).get("code") for line in result.stderr.splitlines()]
        return sum(item is not None and item["code"] == "E0004" for item in diagnostics)
    result.check_returncode()
    run([executable], check=True, timeout=5)


def main():
    with TemporaryDirectory(prefix="mizume-rust-sum-extension-") as temporary:
        root = Path(temporary)
        direct = clients("input", "Outcome")
        compile_and_observe(root, OLD + UNRELATED + direct + observations(False))
        rejected = compile_and_observe(
            root, EXTENDED + UNRELATED + direct + observations(False), missing_arms=True,
        )
        updated, edits = re.subn(
            r"Outcome::Skipped\((n)\)(?= =>)", r"Outcome::Skipped(\1) | Outcome::Deferred(\1)", direct,
        )
        if edits != COUNT or rejected != COUNT:
            raise ValueError((edits, rejected))
        compile_and_observe(root, EXTENDED + UNRELATED + updated + observations(True))

        shared = clients("input.category()", "Category")
        compile_and_observe(root, OLD + UNRELATED + SHARED + shared + observations(False))
        normalized = SHARED.replace(
            "Self::Skipped(n) => Category::Skipped(n)",
            "Self::Skipped(n) | Self::Deferred(n) => Category::Skipped(n)",
        )
        compile_and_observe(root, EXTENDED + UNRELATED + normalized + shared + observations(True))
        print(json.dumps(dict(
            direct_client_edits=edits, missing_arm_diagnostics=rejected, shared_client_edits=0,
            old_observations=COUNT, new_observations=4, unrelated_enum_observations=2,
        )))


if __name__ == "__main__":
    main()
