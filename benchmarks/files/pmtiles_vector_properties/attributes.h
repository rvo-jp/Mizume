#ifndef MIZUME_MVT_PROPERTIES_H
#define MIZUME_MVT_PROPERTIES_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif
/* output_length starts as capacity and is zero on failure. The output may be partially written. */
int32_t mizume_mvt_properties(const uint8_t *data, size_t length,
    const uint8_t *layer, size_t layer_length, const uint8_t *key, size_t key_length,
    const uint8_t *kind, size_t kind_length, uint8_t *output, size_t *output_length);
#ifdef __cplusplus
}
#endif

#endif
