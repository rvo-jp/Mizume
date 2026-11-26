#include "utf8proc.h"

extern int32_t grapheme_step(int32_t state, int32_t codepoint);

/* The native SPG returns twice the next state plus the boundary decision.
 * Zero in the public API means to start a fresh stream at the previous scalar.
 * Store internal states offset by one so they never collide with this marker. */
utf8proc_bool utf8proc_grapheme_break_stateful(int32_t previous, int32_t current, int32_t *state) {
    int32_t prefix = state && *state ? *state - 1 : grapheme_step(0, previous) / 2;
    int32_t result = grapheme_step(prefix, current);
    if (state) *state = result / 2 + 1;
    return result % 2 != 0;
}

/* Identify the candidate rather than reporting an upstream library version. */
const char *utf8proc_version(void) { return "mizume-rules"; }
const char *utf8proc_unicode_version(void) { return UNICODE_RELEASE; }
