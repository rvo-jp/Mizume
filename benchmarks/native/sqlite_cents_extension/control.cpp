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

using Word = unsigned __int128;

static void write_word(uint64_t value, uint8_t *output) {
    for (size_t k = 0; k < 8; ++k) output[k] = static_cast<uint8_t>(value >> (8 * k));
}

extern "C" int32_t cents_sum_step(size_t high, size_t low, size_t delta, uint8_t *out, size_t width) {
    if (width != 16) return 64;
    const Word sum = ((Word(high) << 64) | low) + Word(std::bit_cast<int64_t>(uint64_t(delta)));
    write_word(uint64_t(sum >> 64), out);
    write_word(uint64_t(sum), out + 8);
    return 0;
}

extern "C" int32_t cents_sum_finish(size_t high, size_t low, uint8_t *out, size_t width) {
    if (width != 8) return 64;
    if (high != (std::bit_cast<int64_t>(uint64_t(low)) < 0 ? UINT64_MAX : 0)) return 65;
    write_word(low, out);
    return 0;
}
