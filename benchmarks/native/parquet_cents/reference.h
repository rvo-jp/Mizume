#pragma once

#include "cents_layout.h"
#include "round_reference.h"
#include "../arrow_borrowed_window/arrow_window.h"

#include <array>
#include <cstdint>
#include <cstring>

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
