"""Probe iterator reference categories on historical fmt clients in a private source tree."""
import re

from fmt_candidate_replay import DRIVERS
from fmt_range_history import COMMON, compiled, decode

REFERENCE_CLIENT = COMMON + r'''
#include <ranges>
struct Item {
  Item() = default;
  Item(const Item&) = delete;
};
template <> struct fmt::formatter<Item> {
  constexpr auto parse(fmt::format_parse_context& ctx) { return ctx.begin(); }
  template <class Ctx> auto format(Item&, Ctx& ctx) const {
    auto out = ctx.out(); *out++ = 'L'; return out;
  }
  template <class Ctx> auto format(const Item&, Ctx& ctx) const {
    auto out = ctx.out(); *out++ = 'C'; return out;
  }
  template <class Ctx> auto format(Item&&, Ctx& ctx) const {
    auto out = ctx.out(); *out++ = 'R'; return out;
  }
};
int main() {
  Item items[1];
  auto existing = std::ranges::subrange(items, items+1);
  show("reference", [&]{return fmt::vformat("{}",fmt::make_format_args(existing));});
}
'''
TEMPORARY = REFERENCE_CLIENT[:REFERENCE_CLIENT.index("int main()")] + r'''
int main() {
  auto values = std::views::iota(0,1) | std::views::transform([](int){return Item{};});
  show("temporary", [&]{return fmt::vformat("{}",fmt::make_format_args(values));});
}
'''


def bindings(source):
    pattern = r"^( +)out = underlying_\.format\(mapper\.map\(\*it\), ctx\);$"
    m, = re.finditer(pattern, source, re.M)
    yield "original", source
    for qualifier in ("auto", "auto&", "auto&&", "const auto&"):
        expression = m[0].replace("mapper.map(*it)", "mapper.map(item)")
        new = m[1]+qualifier+" item = *it;\n"+expression
        yield qualifier, source[:m.start()]+new+source[m.end():]
    # C++11 expression SFINAE: prefer the exact original call when viable.
    # The fallback uses the same live object, as an lvalue, for this call only.
    declarations = list(re.finditer(r"^  template <typename R, (?:class|typename) FormatContext>\n"
                                    r"  auto format\(R&& range, FormatContext& ctx\)", source[:m.start()], re.M))
    site = declarations[-1].start()
    helpers = """  template <typename F, typename M, typename I, typename C>
  static auto emit_item(int, F& f, M& map, I&& item, C& ctx)
      -> decltype(f.format(map.map(static_cast<I&&>(item)), ctx)) {
    return f.format(map.map(static_cast<I&&>(item)), ctx);
  }
  template <typename F, typename M, typename I, typename C>
  static auto emit_item(long, F& f, M& map, I&& item, C& ctx)
      -> decltype(f.format(map.map(item), ctx)) {
    return f.format(map.map(item), ctx);
  }

"""
    routed = m[1]+"out = emit_item(0, underlying_, mapper, *it, ctx);"
    yield "fallback", source[:site]+helpers+source[site:m.start()]+routed+source[m.end():]



def observations(work, driver, mode):
    result = compiled(work, driver, mode, "range-binding")
    if isinstance(result, dict):
        return result
    return {k: decode(v) for k,v in (line.split("\t") for line in result.splitlines())}


def run(work, source):
    header = work/"include/fmt/ranges.h"
    clients = {"wrapped":DRIVERS["3158"]["wrapped_slice"], "twice":DRIVERS["3158"]["split_twice"],
               "reference":REFERENCE_CLIENT, "temporary":TEMPORARY}
    results = {}
    for label, variant in bindings(source):
        header.write_text(variant)
        results[label] = {k: observations(work, text, "c++23") for k,text in clients.items()}
    header.write_text(source)
    return results
