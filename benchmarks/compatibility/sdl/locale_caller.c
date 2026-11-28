#define SDL_GetPreferredLocales legacy_locales
#include "SDL_locale.h"
#undef SDL_GetPreferredLocales
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "locale_fixture.h"

static int valid_string(const char *value, const char *expected, uintptr_t start, uintptr_t end) {
    if (!expected) return value == NULL;
    uintptr_t address = (uintptr_t)value;
    size_t length = strlen(expected) + 1;
    return value && address >= start && address < end && length <= end - address &&
           memcmp(value, expected, length) == 0;
}

static int valid_array(SDL_Locale *result, const struct locale_case *test) {
#ifdef PROVIDER_INLINE
    int failed = test->count < 0;
#else
    int failed = test->count < 0 || test->fail_output;
#endif
    if (failed) return result == NULL;
    size_t rows = (size_t)test->count + 1;
    size_t byte_count = probe_extent(result);
    if (byte_count < rows * sizeof(*result)) return 0;
    uintptr_t base = (uintptr_t)result;
    uintptr_t begin_strings = base + rows * sizeof(*result);
    uintptr_t end = base + byte_count;
    for (int row = 0; row < test->count; ++row) {
        struct locale_sample expected = test->values[row];
        if (!valid_string(result[row].language, expected.language, begin_strings, end) ||
            !valid_string(result[row].country, expected.country, begin_strings, end)) return 0;
    }
    return result[test->count].language == NULL && result[test->count].country == NULL;
}

int main(void) {
    puts("{");
    for (size_t i = 0; i < case_count; ++i) {
        const struct locale_case *test = cases + i;
        probe_start(test);
        SDL_Locale *result = legacy_locales();
        probe_end_borrow();
        int accepted = valid_array(result, test);
        int release_before = probe_provider_releases();
        probe_free(result);
        int release_after = probe_provider_releases();
        int expected_copies = 0;
        int expected_releases_before = 0;
        int expected_releases_after = 0;
#ifndef PROVIDER_INLINE
        expected_copies = test->count >= 0;
#endif
#ifdef PROVIDER_OWNED
        expected_releases_after = test->count >= 0;
#ifndef PROVIDER_INLINE
        expected_releases_before = expected_releases_after;
#endif
#endif
        accepted = accepted && probe_copy_attempts() == expected_copies &&
                   release_before == expected_releases_before && release_after == expected_releases_after &&
                   probe_unrecognized_releases() == 0;
        printf("  \"%s\": {\"accepted\": %s, \"copy_attempts\": %d, \"release_before\": %d, \"release_after\": %d}%s\n",
               test->name, accepted ? "true" : "false", probe_copy_attempts(),
               release_before, release_after, i + 1 == case_count ? "" : ",");
        probe_finish();
    }
    puts("}");
    return 0;
}
