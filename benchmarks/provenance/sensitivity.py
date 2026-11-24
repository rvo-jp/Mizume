"""Measure sensitivity to local aliases in the same parent revision."""
import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from grade import grade, parse_file
from scope import analyze, source_paths
from tree_sitter import Language, Parser
import tree_sitter_c


def replace_once(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"expected one occurrence: {before}")
    return text.replace(before, after)


def change_targets(source):
    for field in ("min", "max"):
        expr = "new_data." + field
        arg = f"__resolve_freq(policy, {expr},"
        offset = source.rindex("\n", 0, source.index(arg)) + 1
        # Keep line coordinates so the grader can align the original call sites.
        source = source[:offset] + f"\tconst unsigned int requested_{field} = {expr}; " + source[offset:]
        source = replace_once(source, arg, f"__resolve_freq(policy, requested_{field},")
    return source


def change_receiver(source):
    before = "idx = cpufreq_frequency_table_target(policy,"
    return replace_once(source, before, "struct cpufreq_policy *same = policy; " + before.replace("(policy,", "(same,"))


def clang_ir(source):
    # Project just the two historical computations; driver callbacks stay opaque.
    parsed, _ = parse_file(Parser(Language(tree_sitter_c.language())), source.encode(), "cpufreq.c")
    helper, = [f.body.text.decode() for k, f in parsed.items() if k[2] == "__resolve_freq"]
    start = source.index("WRITE_ONCE(policy->max, __resolve_freq(")
    start = source.rindex("\n", 0, start) + 1
    end = source.index(";", source.index("WRITE_ONCE(policy->min, new_data.min >", start)) + 1
    prefix = """
struct entry { unsigned int frequency; };
struct cpufreq_policy {
    struct entry *freq_table;
    unsigned int min, max, cached_resolved_idx, cached_target_freq;
};
struct request { unsigned int min, max; };
#define CPUFREQ_RELATION_L 0
#define CPUFREQ_RELATION_H 1
#define WRITE_ONCE(dst, value) (*(volatile unsigned int *)&(dst) = (value))
int cpufreq_frequency_table_target(struct cpufreq_policy *, unsigned int, unsigned int);
unsigned int __resolve_freq(struct cpufreq_policy *, unsigned int, unsigned int);
"""
    resolver = "unsigned int resolve_body(struct cpufreq_policy *policy, unsigned target_freq, unsigned relation)"
    update = "void update(struct cpufreq_policy *policy, struct request new_data)"
    unit = prefix + resolver + helper + update + "{" + source[start:end] + "}"
    ir = subprocess.run(["clang", "-O1", "-Werror", "-x", "c", "-S", "-emit-llvm", "-", "-o", "-"],
                        input=unit, capture_output=True, text=True, check=True).stdout
    for callee, count in (("__resolve_freq", 2), ("cpufreq_frequency_table_target", 1)):
        if len(re.findall(r"\bcall\b[^\n]*@" + callee + r"\(", ir)) != count:
            raise ValueError(f"expected {count} surviving calls of {callee}")
    return ir


def report(parent, corrected, commit):
    base = analyze(parent)
    grading = grade(base, parent, corrected, commit)
    if grading["missed"] or grading["extra"]:
        raise ValueError("base propagation scope differs from upstream")
    plain = sum(r["upstream"] == ["policy->min", "policy->max"] for r in grading["comparisons"])
    rows = dict(files=base["files"], function_definitions=base["functions"], scope=base["scope"],
                direct_stores=base["direct_stores"], preserved_wrappers=grading["wrappers"],
                boundary_calls=len(grading["comparisons"]), always_current=plain,
                original_bounds=sum(r["matches"] for r in grading["comparisons"]))
    with TemporaryDirectory() as tmp:
        case = Path(tmp)
        for file in source_paths(parent):
            dest = case / file.relative_to(parent)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, dest)
        path = case / "drivers/cpufreq/cpufreq.c"
        original = path.read_text()
        reference_ir = clang_ir(original)
        variants = dict(target_alias=change_targets(original), receiver_alias=change_receiver(original),
                        different_target=replace_once(original, "__resolve_freq(policy, new_data.min,",
                                                      "__resolve_freq(policy, new_data.max,"),
                        missing_cache_store=replace_once(original, "policy->cached_resolved_idx = idx;", ""))
        rows["same_clang_ir"] = {k: clang_ir(v) == reference_ir for k, v in variants.items()}
        path.write_text(variants["target_alias"])
        alias_rows = grade(analyze(case), parent, corrected, commit)["comparisons"]
        rows["target_alias_bounds"] = sum(r["matches"] for r in alias_rows)
        path.write_text(variants["receiver_alias"])
        receiver = analyze(case)
        rows["receiver_alias_scope"] = receiver["scope"]
        rows["lost_functions"] = sorted(set(base["scope"]) - set(receiver["scope"]))
    return rows


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("parent", "corrected", "commit"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    print(json.dumps(report(args.parent, args.corrected, json.loads(args.commit.read_text())), indent=2))
