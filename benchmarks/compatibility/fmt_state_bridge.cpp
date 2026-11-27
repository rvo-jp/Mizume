#define FMT_HEADER_ONLY
#include <fmt/format.h>

#include <cstdint>
#include <cstring>
#include <string>

namespace {
int format_value(std::uint8_t* out, std::size_t capacity, const std::uint8_t* input,
                 std::size_t size, bool alternate) {
    double value;
    if (size != sizeof(value)) return -1;
    std::memcpy(&value, input, size);
    std::string text = alternate ? fmt::format("{:#}", value) : fmt::format("{:08}", value);
#ifdef MIZUME_INJECT_FORMAT_REGRESSION
    if (alternate && value == 1e23) text.front() = '2';
#endif
    if (text.size() > capacity) return -2;
    std::memcpy(out, text.data(), text.size());
    return static_cast<int>(text.size());
}
}

extern "C" int fmt_alternate(std::uint8_t* out, std::size_t capacity, const std::uint8_t* input,
                             std::size_t size) {
    return format_value(out, capacity, input, size, true);
}

extern "C" int fmt_padded(std::uint8_t* out, std::size_t capacity, const std::uint8_t* input,
                          std::size_t size) {
    return format_value(out, capacity, input, size, false);
}
