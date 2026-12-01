#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// The host keeps the two physical spans live and immutable for every call.
size_t mz_arrow_cell(const uint8_t *, size_t, const uint8_t *, size_t, size_t, size_t);
size_t arrow_window_c(const uint8_t *, size_t, const uint8_t *, size_t, size_t, size_t);
size_t arrow_window_cells(const uint8_t *, size_t, const uint8_t *, size_t, size_t, size_t);

#ifdef __cplusplus
}
#endif
