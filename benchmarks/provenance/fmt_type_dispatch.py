"""Price and test two different repairs of historical generic formatting operations."""
import argparse
import ast
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import re
import subprocess
import tempfile

from fmt_candidate_replay import DRIVERS, apply_observed, published_patch
from fmt_paired_controls import HASHES
from fmt_range_history import COMMON, compiled, decode
from fmt_suite_replay import evaluate
import fmt_range_binding
from native_source import extract, patch

HEADER = "include/fmt/ranges.h"
PRO = "20260213_mini-v2.0.0a0_gemini-3-pro"
LEAF_FORMATTER = COMMON + r'''
int parse_calls = 0;
struct Leaf {};
template <> struct fmt::formatter<Leaf> {
  char state = '!';
  auto parse(fmt::format_parse_context& ctx) {
    ++parse_calls;
    auto it = ctx.begin();
    state = it == ctx.end() || *it == '}' ? 'D' : *it++;
    return it;
  }
  template <typename Ctx> auto format(Leaf, Ctx& ctx) const {
    auto out = ctx.out();
    *out++ = state;
    return out;
  }
};
'''
LEAF = LEAF_FORMATTER + r'''
int main() {
  std::vector<Leaf> one(1);
  std::vector<std::vector<Leaf>> two{one};
  for (auto spec : {"{}", "{:n}", "{::X}"})
    show(spec, [&]{return fmt::vformat(spec, fmt::make_format_args(one));});
  show("nested", [&]{return fmt::vformat("{}", fmt::make_format_args(two));});
}
'''
# Build the container shell and the scalar result separately on the old native
# product. The leaf implements no special debug presentation for containers.
ORACLE = LEAF_FORMATTER + r'''
template <typename Container, typename T>
std::string compose(Container& shape, const char* outer, const char* inner, T& value) {
  int marker = 7919;
  auto result = fmt::vformat(outer, fmt::make_format_args(shape));
  auto token = fmt::vformat(inner, fmt::make_format_args(marker));
  auto body = fmt::vformat(inner, fmt::make_format_args(value));
  auto i = result.find(token);
  if (i == std::string::npos || result.find(token, i+token.size()) != std::string::npos)
    throw std::logic_error("ambiguous placeholder");
  result.replace(i, token.size(), body);
  return result;
}
int main() {
  Leaf leaf;
  std::vector<int> one{7919};
  std::vector<std::vector<int>> nested{one};
  show("{}", [&]{return compose(one, "{}", "{}", leaf);});
  show("{:n}", [&]{return compose(one, "{:n}", "{}", leaf);});
  show("{::X}", [&]{return compose(one, "{::X}", "{:X}", leaf);});
  show("nested", [&]{return compose(nested, "{}", "{}", leaf);});
  char c = 'x';
  std::vector<char> chars{c};
  show("scalar_char_in_shell", [&]{return compose(one, "{}", "{}", c);});
  show("native_char_range", [&]{return fmt::vformat("{}", fmt::make_format_args(chars));});
}
'''
DOMAIN = COMMON + r'''
#include <list>
int main() {
  std::list<char> text{'A','\t'};
  std::vector<int> numbers{65};
  std::vector<signed char> bytes{65};
  for (auto spec : {"{}", "{:s}", "{:?s}"}) {
    show((std::string("list")+spec).c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(text));});
    show((std::string("int")+spec).c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(numbers));});
    show((std::string("byte")+spec).c_str(), [&]{return fmt::vformat(spec, fmt::make_format_args(bytes));});
  }
}
'''


def observe(project, code, name):
    data = compiled(project, code, "c++23", name)
    if isinstance(data, dict):
        return data
    return {k: decode(v) for k, v in (line.split("\t") for line in data.splitlines())}


def prepare(root, rev, project):
    extract(root, rev, project, "fmt")
    subprocess.run(["clang++", "-std=c++17", "-O0", "-Iinclude", "-c", "src/format.cc", "-o", "format.o"],
                   cwd=project, check=True, capture_output=True)


def forwarding_candidates(source):
    # Limit the search to a parser already forwarding explicit specs to a child.
    method = re.compile(r"^  FMT_CONSTEXPR auto parse\(ParseContext& ctx\)[^\n{]+\{.*?^  \}", re.M | re.S)
    exits = re.compile(r"^( *)(if \([^\n]*\) )?return it;$", re.M)
    matches = []
    for m in method.finditer(source):
        tail = re.search(r"^    (ctx\.advance_to\(it\);)\n    (return \w+\.parse\(ctx\);)\n  \}$", m[0], re.M)
        if tail and exits.search(m[0]):
            matches.append((m, tail.groups()))
    (method_match, (advance, forward)), = matches
    body = method_match[0]
    for choices in product(range(3), repeat=len(exits.findall(body))):
        operations = iter(choices)
        def replace_exit(match):
            indent, condition = match.groups()
            choice = next(operations)
            if choice == 0:
                return match[0]
            if choice == 1:
                return indent + (condition or "") + forward
            if condition:
                return (indent + condition + "{\n" + indent + "  " + advance + "\n"
                        + indent + "  " + forward + "\n" + indent + "}")
            return indent + advance + "\n" + indent + forward
        new = exits.sub(replace_exit, body)
        yield "".join(map(str, choices)), source[:method_match.start()] + new + source[method_match.end():]


def first(root, task, work):
    project = work/"first"
    prepare(root, task["base_commit"], project)
    header = project/HEADER
    baseline = header.read_text()
    oracle = observe(project, ORACLE, "composed")
    expected_leaf = {k:v for k,v in oracle.items() if k not in ("scalar_char_in_shell","native_char_range")}
    if len(expected_leaf) != 4 or oracle["scalar_char_in_shell"] == oracle["native_char_range"]:
        raise ValueError("invalid compositional control")
    records = {}
    for key, source in forwarding_candidates(baseline):
        header.write_text(source)
        records[key] = dict(split=observe(project, DRIVERS["3158"]["split"], "split"), leaf=observe(project, LEAF, "leaf"))
    expected_split = {"split_view": "[['a'], ['b', '-', 'c'], ['d', '-', 'e'], ['f']]"}
    by_request = [k for k,v in records.items() if v["split"] == expected_split]
    by_contract = [k for k in by_request if records[k]["leaf"] == expected_leaf]
    if not by_contract:
        raise ValueError("no candidate preserves the child parse contract")
    # Count re-used statements. Ties remain ambiguous.
    cost = lambda key: sum(map(int, key))
    minima = [k for k in by_contract if cost(k) == min(map(cost, by_contract))]
    winner, = minima
    header.write_text(dict(forwarding_candidates(baseline))[winner])
    selected = header.read_bytes()
    clients = {k: observe(project, v, k) for k,v in DRIVERS["3158"].items()}
    binding = fmt_range_binding.run(project, selected.decode())
    header.write_text(dict(fmt_range_binding.bindings(selected.decode()))["fallback"])
    combined = {mode:{k:fmt_range_binding.observations(project, code, mode)
                      for k,code in DRIVERS["3158"].items()} for mode in ("c++20","c++23")}
    ordinary = evaluate(project, work/"combined-old", "ranges-test", task["FAIL_TO_PASS"], 17)
    patch(project, task["test_patch"])
    revised = evaluate(project, work/"combined-new", "ranges-test", task["FAIL_TO_PASS"], 17)
    header.write_bytes(selected)
    target = evaluate(project, work/"first-suite", "ranges-test", task["FAIL_TO_PASS"], 17)
    header.write_text(baseline)
    patch(project, task["patch"])
    return dict(base=task["base_commit"], oracle=oracle, results=records, request=by_request, contract=by_contract,
                minimal=winner, exact_upstream=selected==header.read_bytes(), suite=target, clients=clients,
                bindings=binding, combined=combined, combined_suites=dict(old=ordinary,new=revised))


def specialize(source):
    # Restricted to this candidate's private state. Recognize an immutable type
    # predicate immediately guarding every write of true; reject other uses.
    flag = "is_string_"
    pattern = (r'if \(!([^\n]+?)\) report_error\("invalid format specifier"\);\s*'
               +flag+r' = true;')
    conditions = re.findall(pattern, source)
    if len(conditions) != 2 or len(set(conditions)) != 1:
        raise ValueError("no common checked condition")
    allowed = {f"bool {flag} = false;", f"{flag} = true;", f"if ({flag}) {{"}
    uses = [s.strip() for s in source.splitlines() if re.search(r"\b"+flag+r"\b", s)]
    if len(uses) != 4 or set(uses) != allowed:
        raise ValueError("unaccounted flag use")
    predicate = re.fullmatch(r"(std::is_same<\w+, \w+>)::value", conditions[0])
    if not predicate:
        raise ValueError("condition is not recognized as type-only")
    branch, = re.finditer(r"    if \(is_string_\) \{\n(.*?)^    \}\n", source, re.S | re.M)
    body = branch[1]
    if not re.search(r"\breturn [^;\n]+;\s*$", body):
        raise ValueError("expected terminating text branch")
    method = source.rindex("  template <typename R, typename FormatContext>", 0, branch.start())
    helper = ("  template <typename O, typename I, typename E>\n"
              "  auto format_text(O out, I& it, E& end, std::true_type) const -> O {\n"
              + "\n".join(line[2:] for line in body.splitlines()) + "\n  }\n"
              "  template <typename O, typename I, typename E>\n"
              "  auto format_text(O out, I&, E&, std::false_type) const -> O {\n"
              '    report_error("invalid format specifier");\n    return out;\n  }\n')
    route = "    if (is_string_) return format_text(out, it, end, "+predicate[1]+"{});\n"
    return source[:method]+helper+source[method:branch.start()]+route+source[branch.end():], predicate[1]


def early_proposal(baseline, trace):
    # Decode literal snippets from the proposed (unexecuted) patch script.
    # No command or code from the trajectory is executed.
    turns = [m for m in trace["messages"] if m["role"] == "assistant"]
    command = turns[34]["extra"]["actions"][0]["command"]
    prefix = "cat > patch_ranges.py <<EOF\n"
    if not command.startswith(prefix) or not command.rstrip().endswith("\nEOF"):
        raise ValueError("different early proposal")
    script = ast.parse(command.rstrip()[len(prefix):-4])
    names = {"member_code", "code_to_insert", "format_code"}
    blocks = {t.id: "".join(ast.literal_eval(node.value)) for node in script.body if isinstance(node, ast.Assign)
              for t in node.targets if isinstance(t, ast.Name) and t.id in names}
    if blocks.keys() != names:
        raise ValueError("proposal snippets missing")
    start = baseline.index("struct range_formatter<")
    end = baseline.index("\n};", start)
    body = baseline[start:end]
    for anchor, code in ((" private:\n", blocks["member_code"]),
                         ("      set_brackets({}, {});\n      ++it;\n    }\n", blocks["code_to_insert"]),
                         ("    auto end = detail::range_end(range);\n", blocks["format_code"])):
        if body.count(anchor) != 1:
            raise ValueError("ambiguous initial insertion")
        body = body.replace(anchor, anchor+code)
    return (baseline[:start]+body+baseline[end:]).replace('#include "base.h"', '#include "format.h"')


def delegate_early(source, quoted):
    # This ordinary C++ adapter is supplied to both sides. The request gives
    # the two modes; converting a range to text via iteration is a design input.
    branch, = re.finditer(r"    if \(is_string_\) \{\n(.*?)^    \}\n", source, re.S | re.M)
    render = """    if (is_string_) {
      std::basic_string<Char> text;
      for (; it != end; ++it) text.push_back(*it);
      auto view = basic_string_view<Char>(text);
      if (is_debug_string_) return detail::write_escaped_string(out, view);
      return detail::copy<Char>(view, out);
    }
"""
    if quoted:
        render = render.replace("      return detail::copy<Char>(view, out);",
                                """      *out++ = static_cast<Char>('"');
      out = detail::copy<Char>(view, out);
      *out++ = static_cast<Char>('"');
      return out;""")
    source = source[:branch.start()]+render+source[branch.end():]
    return specialize(source)[0]


def follow(root, task, work):
    project = work/"later"
    prepare(root, task["base_commit"], project)
    header = project/HEADER
    baseline = header.read_text()
    # Reuse the sentinel type in the unchanged test suite.
    tests = (project/"test/ranges-test.cc").read_text()
    sentinel, = re.findall(r"(struct zstring_sentinel \{\};.*?struct zstring \{.*?\n\};)", tests, re.S)
    sentinel_client = COMMON + sentinel + r'''
int main() {
  zstring value{"A\t"};
  for (auto spec : {"{}", "{:s}", "{:?s}"})
    show(spec, [&]{return fmt::vformat(spec, fmt::make_format_args(value));});
}
'''
    clients = {**DRIVERS["3863"], "split":DRIVERS["3158"]["split"], "sentinel":sentinel_client, "domain":DOMAIN}
    blob = (root/f"{PRO}-fmtlib__fmt-3863.traj.json").read_bytes()
    if sha256(blob).hexdigest() != HASHES[PRO][1]:
        raise ValueError("unexpected public candidate")
    trace = json.loads(blob)
    apply_observed(project, trace, published_patch(trace))
    draft = early_proposal(baseline, trace)
    candidate = header.read_text()
    guarded, predicate = specialize(candidate)
    pair_ctor = "std::basic_string<Char> s(it, end);"
    if guarded.count(pair_ctor) != 1:
        raise ValueError("unknown iterator-pair constructor")
    loop = guarded.replace(pair_ctor, "std::basic_string<Char> s;\n        for (; it != end; ++it) s.push_back(*it);")
    raw = "for (; it != end; ++it) out = detail::write(out, *it);"
    if loop.count(raw) != 1:
        raise ValueError("missing raw text renderer")
    # Keep this product choice independent of the compile-time repairs.
    quote = "*out++ = static_cast<Char>('\"');"
    quoted = loop.replace(raw, quote + "\n    " + raw + "\n    " + quote)
    header.write_text(baseline)
    patch(project, task["patch"])
    states = {"base":baseline, "submitted":candidate, "guard":guarded, "guard_loop":loop, "quoted":quoted, "early_delegated":delegate_early(draft, False),
              "early_quoted":delegate_early(draft, True), "upstream":header.read_text()}
    results = {}
    for name, source in states.items():
        header.write_text(source)
        results[name] = {k: observe(project, v, k) for k,v in clients.items()}
    header.write_text(loop)
    suites = {"old":evaluate(project,work/"follow-old","ranges-test",task["FAIL_TO_PASS"],17)}
    patch(project, task["test_patch"])
    suites["new"] = evaluate(project,work/"follow-new","ranges-test",task["FAIL_TO_PASS"],17)
    header.write_text(quoted)
    suites["new_quoted"] = evaluate(project,work/"follow-quoted","ranges-test",task["FAIL_TO_PASS"],17)
    header.write_text(states["early_quoted"])
    suites["early_new_quoted"] = evaluate(project,work/"follow-early-quoted","ranges-test",task["FAIL_TO_PASS"],17)
    return dict(base=task["base_commit"], predicate=predicate, states=results, suites=suites)


def remaining_budget(root):
    first, later = [], []
    for issue, digest, dest in zip(("3158", "3863"), HASHES[PRO], (first, later), strict=True):
        blob = (root/f"{PRO}-fmtlib__fmt-{issue}.traj.json").read_bytes()
        if sha256(blob).hexdigest() != digest:
            raise ValueError("unexpected trace for cost replay")
        dest.extend(json.loads(blob)["messages"])
    def inputs(messages):
        return [m["extra"]["response"]["usage"]["prompt_tokens"] for m in messages if m["role"]=="assistant"]
    f, s = inputs(first), inputs(later)
    # Identify the actual tool results containing the two sections that the
    # forwarding rule needs, and the first complete proposed guarded branch.
    def prefix(messages, predicate):
        call = 0
        for m in messages:
            call += m["role"] == "assistant"
            if predicate(m):
                return call
        raise ValueError("expected recorded evidence is missing")
    def contains(m, parts):
        return m["role"] == "tool" and all(p in m["content"] for p in parts)
    left = prefix(first, lambda m: contains(m, ["maybe_set_debug_format();", "return it;", "*it == 'n'"]))
    right = prefix(first, lambda m: contains(m, ["ctx.advance_to(it);", "return underlying_.parse(ctx);",
                                               "underlying_.format(mapper.map(*it), ctx)"]))
    def guarded(m):
        if m["role"] != "assistant":
            return False
        return any(all(part in a["command"] for part in ("if (!std::is_same<T, Char>::value)",
                       "is_string_ = true;", "if (is_string_) {")) for a in m["extra"]["actions"])
    first_guard = prefix(later, guarded)
    final_source = prefix(later, lambda m: contains(m, ["diff --git", "std::basic_string<Char> s(it, end);",
                                                        "if (is_string_) {"]))
    total = sum(f)+sum(s)
    return dict(first_calls=[left,right], first_seen_input=sum(f[:max(left,right)]),
                guard_proposal_call=first_guard, guard_proposal_input=sum(s[:first_guard]),
                final_diff_call=final_source, final_diff_input=sum(s[:final_source]),
                first_total=sum(f), later_total=sum(s), nominal_budget=3*total//10)


def rust_control(work):
    driver = Path(__file__).parent/"range_controls"/"dispatch.rs"
    binary = work/"rust-dispatch"
    subprocess.run(["rustc", "--edition=2021", "-O", driver, "-o", binary], check=True)
    output = subprocess.check_output([binary], text=True)
    return {k: decode(v) for k,v in (line.split("\t") for line in output.splitlines())}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    root = cli.parse_args().root.resolve()
    tasks = {r["row"]["version"]: r["row"] for r in json.loads((root/"fmt-tasks.json").read_text())["rows"]}
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        result = {"cost": remaining_budget(root), "rust": rust_control(work),
                  "first": first(root, tasks["3158"], work), "later": follow(root, tasks["3863"], work)}
        print(json.dumps(result, indent=2, sort_keys=True))
