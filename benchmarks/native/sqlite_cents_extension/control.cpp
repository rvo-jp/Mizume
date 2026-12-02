#include "cents.h"
#include "../parquet_cents/round_reference.h"

extern "C" int32_t decode_cents(uint32_t high, uint32_t low, uint8_t *output, size_t width) {
    if (width != 8) return 64;
    const uint64_t bits = (static_cast<uint64_t>(high) << 32) | low;
    int64_t cents;
    if (!integer_cents(std::bit_cast<double>(bits), cents)) return 65;
    const uint64_t word = std::bit_cast<uint64_t>(cents);
    for (size_t k = 0; k < width; ++k) output[k] = static_cast<uint8_t>(word >> (8 * k));
    return 0;
}
