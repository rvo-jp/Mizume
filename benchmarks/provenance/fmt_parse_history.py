"""Follow an observable child-formatter protocol through real range and tuple revisions."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile

from fmt_range_history import COMMON, compiled, decode
import fmt_range_binding
from fmt_suite_replay import evaluate
from fmt_type_dispatch import LEAF, LEAF_FORMATTER, forwarding_candidates, observe

START = "66d71a1b"
RANGE_FIX = "1741e90d"
TUPLE_FIX = "76f52083"
MAP_FIX = "16cec4f5"

# Observe two different points: completion of parse without producing a value,
# and the state seen by format. A parent could also construct a child late.
CLIENT = LEAF_FORMATTER + r'''
#include <map>
#include <ranges>
#include <tuple>

template <typename T> void inspect(const char* name, T& value) {
  parse_calls = 0;
  auto parent = fmt::formatter<T>();
  auto ctx = fmt::format_parse_context("");
  parent.parse(ctx);
  show((std::string(name)+"/parse").c_str(), [&]{return std::to_string(parse_calls);});
  show(name, [&]{return fmt::vformat("{}", fmt::make_format_args(value));});
}

int main() {
  Leaf atom;
  std::tuple<Leaf,Leaf> tuple;
  std::vector<Leaf> vec(2);
  std::vector<std::vector<Leaf>> nested{vec};
  std::map<int,Leaf> map{{1,{}}};
  inspect("leaf",atom);
  inspect("vector",vec);
  inspect("nested",nested);
  inspect("tuple",tuple);
  inspect("map",map);
  std::string input = "a,b-c,d-e,f";
  auto parts = input | std::views::split(',');
  show("issue", [&]{return fmt::vformat("{}", fmt::make_format_args(parts));});
}
'''


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args], text=True).strip()


def prepare(repo, rev, work, tests=False):
    paths = [] if tests else ["include", "src/format.cc"]
    archive = subprocess.check_output(["git", "-C", repo, "archive", rev, *paths])
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for member in tar:
            if member.isfile():
                path = work/member.name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(tar.extractfile(member).read())
    subprocess.run(["clang++", "-std=c++17", "-O0", "-Iinclude", "-c", "src/format.cc", "-o", "format.o"],
                   cwd=work, capture_output=True, check=True)


def sample(repo, rev):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        prepare(repo, rev, work)
        text = compiled(work, CLIENT, "c++23", "protocol")
        if isinstance(text, dict):
            raise ValueError((rev, text))
        return dict(commit=rev, observations={k:decode(v) for k,v in (x.split("\t") for x in text.splitlines())})


def binding_history(repo, commit):
    upstream_client = COMMON + r'''
#include <ranges>
#include <list>
int main() {
  std::list<int> l{1,2,3};
  auto value = std::views::iota(0,3) | std::views::transform([&l](int i) {
    return std::views::take(std::ranges::subrange(l),i);
  }) | std::views::transform(std::views::reverse);
  show("nested_ranges",[&]{return fmt::vformat("{}",fmt::make_format_args(value));});
}
'''
    refs = [git(repo, "rev-parse", ref) for ref in (commit+"^1", commit)]
    inputs = {"upstream_example":upstream_client, "lvalue":fmt_range_binding.REFERENCE_CLIENT,
              "prvalue":fmt_range_binding.TEMPORARY}
    states = {}
    for label, rev in zip(("parent","upstream"),refs,strict=True):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prepare(repo, rev, work)
            header = work/"include/fmt/ranges.h"
            states[label] = {k:observe(work,v,k) for k,v in inputs.items()}
            if label == "parent":
                header.write_text(dict(fmt_range_binding.bindings(header.read_text()))["fallback"])
                states["fallback"] = {k:observe(work,v,k) for k,v in inputs.items()}
    return dict(parent=refs[0], commit=refs[1], states=states)


def run(repo):
    commits = git(repo, "rev-list", "--reverse", "--first-parent", START+".."+RANGE_FIX, "--", "include/fmt/ranges.h").splitlines()
    refs = [START+"^1", START, *commits, TUPLE_FIX+"^1", TUPLE_FIX, MAP_FIX+"^1", MAP_FIX]
    revisions = list(dict.fromkeys(git(repo, "rev-parse", ref) for ref in refs))
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda rev: sample(repo, rev), revisions))
    accepted = next(row["observations"] for row in rows if row["commit"] == git(repo, "rev-parse", START))
    first_bad = next(row for row in rows[2:] if row["observations"]["vector"] != accepted["vector"])
    with tempfile.TemporaryDirectory() as tmp:
        project = Path(tmp)/"fmt"
        prepare(repo, first_bad["commit"], project, tests=True)
        header = project/"include/fmt/ranges.h"
        choices = dict(forwarding_candidates(header.read_text()))
        evidence = {}
        with tempfile.TemporaryDirectory() as old:
            prepare(repo, START, Path(old))
            expected = observe(Path(old), LEAF, "contract")
        for name, source in choices.items():
            header.write_text(source)
            evidence[name] = observe(project, LEAF, "contract")
        winner, = [name for name,out in evidence.items() if out == expected]
        header.write_text(choices[winner])
        suite = evaluate(project, Path(tmp)/"test", "ranges-test", ["ranges_test.format_vector"], 17)
        return dict(revisions=rows, bindings=[binding_history(repo, rev) for rev in ("e7875ae0","fc723fd6")],
                    recurrence=dict(commit=first_bad["commit"], expected=expected,
                    alternatives=evidence, selected=winner, selected_source_sha256=sha256(header.read_bytes()).hexdigest(),
                    suite=suite))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("repo", type=Path)
    print(json.dumps(run(cli.parse_args().repo.resolve()), indent=2, sort_keys=True))
