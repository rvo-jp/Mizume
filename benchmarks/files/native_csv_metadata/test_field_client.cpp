#include "mizume_csv.h"
#include <algorithm>
#include <array>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <string_view>

namespace {
constexpr std::uint8_t marker = 0xa5;

std::uint32_t read_u32(const std::uint8_t *p) {
    return std::uint32_t{p[0]} | (std::uint32_t{p[1]} << 8) |
           (std::uint32_t{p[2]} << 16) | (std::uint32_t{p[3]} << 24);
}

struct Columns {
    std::size_t total;
    std::string_view first;
    std::string_view second;
};

Columns decode(std::string_view row, const std::uint8_t *p) {
    const std::size_t first = read_u32(p + 4), first_end = read_u32(p + 8);
    const std::size_t second = read_u32(p + 12), second_end = read_u32(p + 16);
    assert(first <= first_end && first_end <= row.size());
    assert(second <= second_end && second_end <= row.size());
    return {read_u32(p), row.substr(first, first_end - first),
            row.substr(second, second_end - second)};
}

int call(std::string_view row, std::size_t first, std::size_t second,
         std::uint8_t *metadata, std::size_t capacity, std::int32_t header = 0) {
    return mizume_csv_columns(reinterpret_cast<const std::uint8_t *>(row.data()),
                              row.size(), header, first, second, metadata, capacity);
}
}  // namespace

int main() {
    std::array<std::uint8_t, 24> metadata;
    const auto untouched = [&] {
        return std::all_of(metadata.begin(), metadata.end(),
                           [](auto byte) { return byte == marker; });
    };
    const std::string_view header = "\xEF\xBB\xBF\"stop_id\",stop_name\r";
    metadata.fill(marker);
    assert(call(header, 1, 2, metadata.data(), metadata.size(), 1) == 0);
    const auto field = decode(header, metadata.data());
    assert(field.total == 2 && field.first == "\"stop_id\"" && field.second == "stop_name");
    assert(field.first.data() == header.data() + 3);
    assert(std::all_of(metadata.begin() + 20, metadata.end(),
                       [](auto byte) { return byte == marker; }));

    metadata.fill(marker);
    assert(call("a,b", 1, 2, metadata.data() + 1, 19) == 3);
    assert(untouched());
    assert(call("a,\"b", 1, 2, metadata.data(), metadata.size()) == 1);
    assert(untouched());
    assert(call("a,b", 1, 3, metadata.data(), metadata.size()) == 2);
    assert(untouched());
    assert(call("a,b", 1, 2, metadata.data(), metadata.size(), 3) == 4);
    assert(untouched());

    const std::string_view empty = ",two,";
    assert(call(empty, 3, 1, metadata.data(), metadata.size()) == 0);
    const auto empty_fields = decode(empty, metadata.data());
    assert(empty_fields.total == 3 && empty_fields.first.empty() && empty_fields.second.empty());
}
