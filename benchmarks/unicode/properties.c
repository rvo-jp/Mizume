#include "utf8proc.h"
#include <stdint.h>

/* Compile this view of the public property structure with the matching header. */
void boundary_properties(uint16_t *out,
    const utf8proc_property_t *(*lookup)(utf8proc_int32_t)) {
    for (int32_t cp = 0; cp < 0x110000; cp++) {
        const utf8proc_property_t *p = lookup(cp);
        uint16_t key = p->boundclass;
#if WITH_INCB
        key |= (uint16_t)p->indic_conjunct_break << 8;
#endif
        out[cp] = key;
    }
}
