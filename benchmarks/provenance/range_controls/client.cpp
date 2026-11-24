#include <iostream>
#include <utility>
#include <string>
#include <tuple>
#include <vector>

#ifdef UPSTREAM
#include <fmt/format.h>
#include <fmt/ranges.h>
namespace formatting = fmt;
#else
#include <format>
namespace formatting = std;
#endif

template <class T>
std::string display(const std::string& spec, const T& value) {
    return formatting::vformat(spec, formatting::make_format_args(value));
}

template <class Tuple>
std::string joined(const Tuple& values, const std::string& spec, const std::string& separator) {
#ifdef UPSTREAM
    return display(spec, fmt::join(values, separator));
#else
    std::string out;
    bool first = true;
    auto append = [&](const auto& value) {
        if (!first) out += separator;
        first = false;
        out += display(spec, value);
    };
    std::apply([&](const auto&... element) { (append(element), ...); }, values);
    return out;
#endif
}

template <class Operation>
void emit(const std::string& key, Operation operation) {
    try {
        auto output = operation();
        std::cout << key << "\t=";
        constexpr char digits[] = "0123456789abcdef";
        for (unsigned char c : output) std::cout << digits[c >> 4] << digits[c & 15];
        std::cout << '\n';
    } catch (const formatting::format_error&) {
        std::cout << key << "\t!\n";
    }
}

template <std::size_t... I>
void wide_tuple(std::index_sequence<I...>) {
    emit("arity", [&] { return joined(std::make_tuple(int(I)...), "{:02}", "|"); });
}

int main() {
    int alias = -1;
    auto borrowed = std::tie(alias, alias);
    emit("alias_before", [&] { return joined(borrowed, "{:03}", ", "); });
    alias = 8;
    emit("alias_after", [&] { return joined(borrowed, "{:03}", ", "); });
    emit("mixed_int", [] { return joined(std::make_tuple(-3,100,1L), "{:+03}", ", "); });
    emit("mixed_float", [] { return joined(std::make_tuple(3.f,3.14,3.1415L), "{:5.5f}", ", "); });
    emit("mixed_text", [] { return joined(std::make_tuple(3,std::string("x"),-1), "{}", ", "); });
    emit("numeric_on_text", [] { return joined(std::make_tuple(3,std::string("x"),-1), "{:+03}", ", "); });
    emit("empty_element", [] { return joined(std::make_tuple(std::string(""),std::string("a")), "{}", "|"); });
    wide_tuple(std::make_index_sequence<32>{});
    // Empty, singleton and a two-element separator probe, then withheld combinations.
    auto probe = [](const std::string& id, std::vector<char> chars) {
        for (const auto& spec : {"{}", "{:s}", "{:?s}"})
            emit("seq/" + id + "/" + spec, [&] { return display(spec, chars); });
        const std::string text(chars.begin(), chars.end());
        emit("string/" + id + "/raw", [&] { return display("{}", text); });
        emit("string/" + id + "/debug", [&] { return display("{:?}", text); });
    };
    probe("empty", {});
    probe("tab", {'\t'});
    probe("delimiter", {'A','B'});
    probe("mixed", {'A','B','\t','"','A','\0'});
    probe("accent", {char(0xc3),char(0xa9)});
    probe("wide", {char(0xe6),char(0x97),char(0xa5)});
    probe("combining", {'a',char(0xcc),char(0x81)});
    for (int code = 0; code < 256; ++code) {
        std::vector<char> chars{char(code)};
        std::vector<std::vector<char>> nested{{}, chars};
        for (const auto& spec : {"{}", "{:s}", "{:?s}"})
            emit("char/" + std::to_string(code) + "/" + spec, [&] { return display(spec, chars); });
        emit("nested/" + std::to_string(code), [&] { return display("{}", nested); });
    }
}
