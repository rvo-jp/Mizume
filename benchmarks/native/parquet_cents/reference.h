#pragma once

#include "cents_layout.h"
#include "../arrow_borrowed_window/arrow_window.h"

#include <array>
#include <bit>
#include <cstdint>
#include <cstring>
#include <limits>

using Totals = std::array<uint8_t, MZ_CENT_STATE_BYTES>;
using UInt128 = unsigned __int128;

struct Zone {
    uint64_t trips;
    uint64_t observed;
    uint64_t lo;
    uint64_t hi;
};

static_assert((MZ_MAX_ZONE+1) * sizeof(Zone) == MZ_CENT_STATE_BYTES);

inline Zone get_zone(const Totals& totals, size_t place) {
    Zone result{};
    std::memcpy(&result, totals.data() + place*sizeof(result), sizeof(result));
    return result;
}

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

inline bool present(const Window& window, size_t row) {
    if (window.validity == nullptr) return true;
    const size_t bit = window.origin + row;
    return ((window.validity[bit / 8] >> (bit % 8)) & 1) != 0;
}

template<typename Cell>
inline Cell raw_cell(const Window& window, size_t row) {
    Cell cell;
    std::memcpy(&cell,window.values + row*sizeof(Cell),sizeof(Cell));
    return cell;
}

inline int reference_batch(const Window& zones, const Window& amounts,
                           const Totals& current, Totals& next) {
    std::array<Zone, MZ_MAX_ZONE+1> pending{};
    std::memcpy(pending.data(),current.data(),current.size());
    for (size_t row=0; row<zones.rows; ++row) {
        int32_t zone = 0;
        if (present(zones,row)) {
            zone = raw_cell<int32_t>(zones,row);
            if (zone < 1 || zone > MZ_MAX_ZONE) return 2*int(row+1)+1;
        }
        auto& counter = pending[size_t(zone)];
        if (counter.trips == UINT64_MAX) return -2;
        ++counter.trips;
        if (!present(amounts,row)) continue;
        int64_t cents;
        if (!integer_cents(raw_cell<double>(amounts,row),cents)) return 2*int(row+1);
        if (counter.observed == UINT64_MAX) return -2;
        ++counter.observed;
        const UInt128 word = ((UInt128(counter.hi) << 64) | counter.lo) + UInt128(cents);
        counter.lo = uint64_t(word);
        counter.hi = uint64_t(word >> 64);
    }
    std::memcpy(next.data(),pending.data(),next.size());
    return 0;
}
