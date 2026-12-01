#include "control.h"

#include <stdbool.h>
#include <string.h>

#define SEED UINT32_C(2166136261)
#define PRIME UINT32_C(16777619)

static bool valid_shape(size_t values, size_t bitmap, size_t rows, size_t origin) {
    return rows <= 65536 && origin < 8 && values == rows * 4 &&
        (bitmap == 0 ? origin == 0 : rows != 0 && bitmap == (origin + rows + 7) / 8);
}

static uint32_t value_at(const uint8_t *values, size_t index) {
    uint32_t word;
    memcpy(&word, values + 4 * index, sizeof(word));
    return word;
}

static bool present(const uint8_t *validity, size_t origin, size_t index) {
    const size_t bit = origin + index;
    return validity == NULL || ((validity[bit / 8] >> (bit % 8)) & 1u) != 0;
}

__attribute__((noinline)) size_t mz_arrow_cell(
    const uint8_t *values, size_t value_bytes, const uint8_t *validity, size_t validity_bytes,
    size_t origin, size_t index) {
    if (index >= value_bytes / 4 || origin >= 8) return 0;
    if (validity_bytes == 0) validity = NULL;
    else if ((origin + index) / 8 >= validity_bytes) return 0;
    return present(validity, origin, index) ? ((size_t)1 << 32) | value_at(values, index) : 0;
}

size_t arrow_window_c(const uint8_t *values, size_t value_bytes,
                      const uint8_t *validity, size_t validity_bytes, size_t rows, size_t origin) {
    if (!valid_shape(value_bytes, validity_bytes, rows, origin)) return SIZE_MAX;
    if (validity_bytes == 0) validity = NULL;
    uint32_t digest = SEED;
    for (size_t i = 0; i < rows; ++i) {
        const bool found = present(validity, origin, i);
        const uint32_t word = found ? value_at(values, i) : 0;
        digest = ((digest ^ (uint32_t)found) * PRIME ^ word) * PRIME;
    }
    return (rows << 32) | digest;
}

size_t arrow_window_cells(const uint8_t *values, size_t value_bytes,
                          const uint8_t *validity, size_t validity_bytes, size_t rows, size_t origin) {
    if (!valid_shape(value_bytes, validity_bytes, rows, origin)) return SIZE_MAX;
    uint32_t digest = SEED;
    for (size_t i = 0; i < rows; ++i) {
        const size_t word = mz_arrow_cell(values, value_bytes, validity, validity_bytes, origin, i);
        digest = ((digest ^ (uint32_t)(word >> 32)) * PRIME ^ (uint32_t)word) * PRIME;
    }
    return (rows << 32) | digest;
}
