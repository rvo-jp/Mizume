#pragma once

#include <bit>
#include <cstdint>
#include <limits>

inline bool integer_cents(double amount, int64_t& cents) {
    static_assert(sizeof(double)==8 && std::numeric_limits<double>::is_iec559);
    const uint64_t bits = std::bit_cast<uint64_t>(amount);
    const bool negative = (bits >> 63) != 0;
    const int exponent = int((bits >> 52) & 0x7ff);
    if (exponent == 0x7ff) return false;
    if (exponent <= 1014) {
        cents = 0;
        return true;
    }
    const uint64_t mantissa = (bits & ((uint64_t(1) << 52)-1)) | (uint64_t(1) << 52);
    const uint64_t absolute_limit = uint64_t(1) << 63;
    const uint64_t limit = negative ? absolute_limit : absolute_limit - 1;
    const int binary_scale = exponent - 1073;
    const uint64_t exact = mantissa * 25;
    uint64_t result;
    if (binary_scale >= 0) {
        if (binary_scale >= 64 || exact > (limit >> binary_scale)) return false;
        result = exact << binary_scale;
    } else {
        const int shift = -binary_scale;
        result = exact >> shift;
        const uint64_t remainder = exact & ((uint64_t(1) << shift)-1);
        const uint64_t halfway = uint64_t(1) << (shift-1);
        if (remainder > halfway || (remainder == halfway && (result & 1))) ++result;
    }
    const uint64_t raw = negative ? uint64_t(0) - result : result;
    cents = std::bit_cast<int64_t>(raw);
    return true;
}
