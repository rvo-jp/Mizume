#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct mz_read_span { const uint8_t *ptr; size_t size; };
struct mz_write_span { uint8_t *ptr; size_t size; };

static inline bool mz_span_fits(const void* pointer, size_t size, size_t limit) {
    const uintptr_t begin = (uintptr_t)pointer;
    return size <= limit && (size == 0 || (begin != 0 && size <= UINTPTR_MAX - begin));
}

// The caller first checks both spans with mz_span_fits.
static inline bool mz_spans_disjoint(const void* a, size_t a_size, const void* b, size_t b_size) {
    if (a_size == 0 || b_size == 0) return true;
    const uintptr_t a_start = (uintptr_t)a;
    const uintptr_t b_start = (uintptr_t)b;
    return a_start + a_size <= b_start || b_start + b_size <= a_start;
}
