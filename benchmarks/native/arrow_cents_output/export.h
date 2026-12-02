#ifndef MIZUME_ARROW_CENTS_EXPORT_H
#define MIZUME_ARROW_CENTS_EXPORT_H
#include <stddef.h>
#include <stdint.h>
#include <nanoarrow/nanoarrow.h>

#ifdef __cplusplus
extern "C" {
#endif

/* The caller provides zero-initialized, separate Arrow base structures.
 * Success transfers owned data. Failure leaves both structures released.
 * Release the array and schema independently before unloading this library. */
int mizume_cents_arrow_batch(const uint8_t *state, size_t state_bytes,
                            struct ArrowSchema *schema, struct ArrowArray *array);

#ifdef __cplusplus
}
#endif
#endif
