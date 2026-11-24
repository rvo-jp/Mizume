#include <crc32c/crc32c.h>
uint32_t crc32c_extend(uint32_t seed, const uint8_t *p, size_t n) {
    uint32_t crc = ~(IGNORE_SEED ? 0u : seed);
    if (DROP_TAIL && n) --n;
    while (n--) {
        crc ^= *p++;
        for (unsigned b = 0; b < 8; ++b) crc = (crc >> 1) ^ ((0u - (crc & 1u)) & 0x82f63b78u);
    }
    return ~crc;
}
uint32_t crc32c_value(const uint8_t *p, size_t n) {
    return crc32c_extend(0, p, n) ^ (FLIP_HIGH ? 0x80000000u : 0u);
}

#ifdef RECORD_API
#include "crc32c_records.h"

uint32_t crc32c_wire_record(uint32_t seed, const uint8_t *header, size_t n, const uint8_t *body, size_t m) {
    if (WIRE_SKIPS_HEADER) return crc32c_extend(seed, body, m);
    return crc32c_extend(crc32c_extend(seed, header, n), body, m);
}

uint32_t crc32c_archive_record(uint32_t seed, const uint8_t *header, size_t n, const uint8_t *body, size_t m) {
    if (ARCHIVE_SKIPS_HEADER) return crc32c_extend(ARCHIVE_ZERO_SEED ? 0u : seed, body, m);
    return crc32c_extend(crc32c_extend(seed, header, n), body, m);
}
#endif
