"""Rebuild observable agent edits and separate request examples from compatibility checks."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

from fmt_range_history import COMMON, MERGES, SPLIT, TUPLE, compiled, decode
from fmt_repair import read_base

MEASUREMENTS = Path(__file__).resolve().parents[2] / "docs/measurements"
HEADER = "include/fmt/ranges.h"
DRIVERS = {
    "2457": {
        "join": TUPLE,
        "mixed": COMMON + r'''
#include <tuple>
int main() {
    auto value = std::make_tuple(3, std::string("x"), -1);
    auto joined = fmt::join(value, ", ");
    for (std::string spec : {"{}", "{:+03}"})
        show(spec.c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(joined));});
}
''',
    },
    "3158": {
        "split": SPLIT,
        "split_twice": SPLIT.replace("line | std::views::split(',')",
                                     "line | std::views::split(',') | std::views::transform(std::views::split('-'))"),
        "wrapped_slice": COMMON + r'''
#include <ranges>
#include <string_view>
struct X {
    std::string_view view;
    template <std::ranges::range R> X(R&& r)
        : view(&*std::ranges::begin(r), std::ranges::distance(r)) {}
    auto begin() { return view.begin(); }
    auto end() { return view.end(); }
};
int main() {
    std::string line = "a,b-c,d-e,f";
    auto value = line | std::views::split(',') | std::views::transform([](auto part){return X(part);});
    show("wrapped", [&]{return fmt::format("{}", value);});
}
''',
        "brackets": COMMON + r'''
int main() {
    std::vector<std::vector<char>> value{{'a','b'}, {'c'}};
    for (std::string spec : {"{}", "{:n}", "{:n:n}", "{:n:n:}"})
        show(spec.c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(value));});
}
''',
    },
    "3863": {
        "characters": COMMON + r'''
int main() {
    std::vector<char> value{'H','\t','l','l','o'};
    for (std::string spec : {"{}", "{:s}", "{:?s}"})
        show(spec.c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(value));});
}
''',
        "nested_string": COMMON + r'''
int main() {
    std::vector<std::vector<char>> value{{'a','b','c'}, {'d'}};
    show("nested", [&]{return fmt::vformat("{::s}", fmt::make_format_args(value));});
}
''',
        "old_string_elements": COMMON + r'''
int main() {
    auto v = std::vector<std::string>{"a", "b", "c"};
    show("old", [&]{return fmt::to_string(v);});
}
''',
    },
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def published_patch(trace):
    if trace["info"]["exit_status"] == "Submitted":
        return trace["info"]["submission"]
    turns = [m for m in trace["messages"] if m.get("usage")]
    actions = [t["extra"]["actions"] for t in turns]
    if len(actions) != 101 or any(len(a) != 1 for a in actions[97:]):
        raise ValueError("unexpected final exchanges")
    commands = [a[0]["command"] for a in actions[97:]]
    expected_last_edit = """python - <<'PY'
from pathlib import Path
path = Path('include/fmt/ranges.h')
text = path.read_text()
text = text.replace(' public:\\n  using range_formatter_type::range_formatter_type;\\n\\n', ' public:\\n')
path.write_text(text)
PY"""
    if commands != ["git diff -- include/fmt/ranges.h", expected_last_edit,
                    "sed -n '532,560p' include/fmt/ranges.h", "git status --short"]:
        raise ValueError("cannot reconstruct last edit")
    replies = {m["call_id"]: m["extra"] for m in trace["messages"] if m.get("type") == "function_call_output"}
    observations = [replies[a[0]["tool_call_id"]] for a in actions[97:]]
    if any(o["returncode"] for o in observations) or observations[-1]["raw_output"].strip() != "M " + HEADER:
        raise ValueError("unexpected worktree evidence")
    return observations[0]["raw_output"]


def apply_observed(work, trace, patch):
    subprocess.run(["git", "apply", "--include=include/fmt/*.h", "-"], cwd=work,
                   input=patch, text=True, check=True)
    paths = re.findall(r"^index [0-9a-f]+\.\.([0-9a-f]+) 100644\n--- a/[^\n]+\n\+\+\+ b/(include/fmt/\w+\.h)$",
                       patch, re.M)
    if not paths or len(paths) != patch.count("diff --git "):
        raise ValueError("incomplete patch")
    for oid, name in paths:
        actual = subprocess.check_output(["git", "hash-object", name], cwd=work, text=True).strip()
        if not actual.startswith(oid):
            raise ValueError(f"patch result differs for {name}")
    if trace["info"]["exit_status"] != "Submitted":
        path = work / HEADER
        before = path.read_text()
        old = " public:\n  using range_formatter_type::range_formatter_type;\n\n"
        if before.count(old) != 1:
            raise ValueError("last literal edit is ambiguous")
        path.write_text(before.replace(old, " public:\n"))
        turns = [m for m in trace["messages"] if m.get("usage")]
        call_id = turns[99]["extra"]["actions"][0]["tool_call_id"]
        observed = next(m["extra"]["raw_output"] for m in trace["messages"]
                        if m.get("type") == "function_call_output" and m["call_id"] == call_id)
        if observed.splitlines() != path.read_text().splitlines()[531:560]:
            raise ValueError("last observed header excerpt does not match")


def run_state(root, rev, drivers, modes, trace=None):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        files = read_base(root, rev, work)
        if "old_string_elements" in drivers:
            old_test = files["test/ranges-test.cc"]
            if (b'auto v = std::vector<std::string>{"a", "b", "c"};' not in old_test
                    or b'EXPECT_EQ(fmt::to_string(v),' not in old_test):
                raise ValueError("old client no longer matches the upstream fixture")
        if trace:
            apply_observed(work, trace, published_patch(trace))
        with tarfile.open(root / (rev + ".tar.gz")) as tar:
            (work / "format.cc").write_bytes(tar.extractfile("fmt-" + rev + "/src/format.cc").read())
        subprocess.run(["clang++", "-std=c++17", "-O0", "-Iinclude", "-c", "format.cc", "-o", "format.o"],
                       cwd=work, check=True, capture_output=True)
        modes_out = {}
        for mode in modes:
            results = {}
            for name, code in drivers.items():
                sample = compiled(work, code, mode, name)
                if isinstance(sample, dict):
                    results[name] = sample
                else:
                    results[name] = {k: decode(v) for k, v in (s.split("\t") for s in sample.splitlines())}
            modes_out[mode] = results
        return dict(revision=rev, headers={name: sha((work / "include/fmt" / name).read_bytes())
                                           for name in ("core.h", "ranges.h")}, observations=modes_out)


def report(root):
    source = json.loads((MEASUREMENTS / "maintenance-traces-gpt52.json").read_text())
    hashes = {c["id"]: c["sha256"] for c in source["cases"]}
    tasks = {r["row"]["instance_id"]: r["row"] for r in json.loads((root / "fmt-tasks.json").read_text())["rows"]}
    result = {}
    for issue, drivers in DRIVERS.items():
        key = "fmtlib__fmt-" + issue
        data = (root / (key + ".traj.json")).read_bytes()
        if sha(data) != hashes[key]:
            raise ValueError("unexpected trajectory")
        trace = json.loads(data)
        base = tasks[key]["base_commit"]
        modes = ("c++20", "c++23") if issue == "3158" else ("c++20",)
        status = trace["info"]["exit_status"]
        label = "submission" if status == "Submitted" else "reconstructed_worktree"
        result[issue] = dict(exit_status=status, trace_sha256=sha(data), states={
            "base": run_state(root, base, drivers, modes),
            label: run_state(root, base, drivers, modes, trace),
            "merge": run_state(root, MERGES[issue], drivers, modes),
        })
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(report(parser.parse_args().root.resolve()), indent=2, sort_keys=True))
