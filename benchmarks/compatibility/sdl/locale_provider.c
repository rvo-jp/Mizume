#include <SDL3/SDL_locale.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "locale_fixture.h"

const struct locale_case cases[] = {
    {"single", 1, 0, {{"en", "US"}}},
    {"missing_country", 1, 0, {{"fr", NULL}}},
    {"several", 3, 0, {{"en", "GB"}, {"ja", "JP"}, {"de", NULL}}},
    {"empty", 0, 0, {{0}}},
    {"provider_error", -1, 0, {{0}}},
    {"allocation_error", 1, 1, {{"es", "MX"}}},
};
const size_t case_count = sizeof(cases) / sizeof(cases[0]);

#ifdef PROVIDER_CONST
typedef const SDL_Locale *Item;
#else
typedef SDL_Locale *Item;
#endif

struct provider_block {
#ifndef PROVIDER_INLINE
    Item pointers[4];
#endif
    SDL_Locale records[4];
    char strings[96];
};

static const struct locale_case *example;
static struct provider_block *source_allocation;
static void *result_allocation;
static size_t result_size;
static int copy_attempts;
static int provider_releases;
static int unrecognized_releases;

#ifndef PROVIDER_OWNED
static struct provider_block borrowed;
#endif

void probe_start(const struct locale_case *test) {
    example = test;
    copy_attempts = 0;
    provider_releases = 0;
    unrecognized_releases = 0;
}

void *probe_calloc(size_t count, size_t size) {
    ++copy_attempts;
    if (result_allocation || example->fail_output || (size && count > SIZE_MAX / size)) return NULL;
    result_allocation = calloc(count, size);
    result_size = count * size;
    return result_allocation;
}

void probe_free(void *pointer) {
    if (pointer == source_allocation && pointer) {
        free(source_allocation);
        source_allocation = NULL;
        ++provider_releases;
    } else if (pointer == result_allocation && pointer) {
        free(result_allocation);
        result_allocation = NULL;
        result_size = 0;
    } else if (pointer) {
        ++unrecognized_releases;
    }
}

size_t probe_extent(const void *pointer) {
    if (!pointer) return 0;
    if (pointer == result_allocation) return result_size;
#ifdef PROVIDER_INLINE
    if (pointer == source_allocation) return sizeof(*source_allocation);
#endif
    return 0;
}

void probe_finish(void) {
    probe_free(result_allocation);
    probe_free(source_allocation);
}

void probe_end_borrow(void) {
#ifndef PROVIDER_OWNED
    memset(borrowed.strings, 0, sizeof(borrowed.strings));
#endif
}

int probe_copy_attempts(void) { return copy_attempts; }
int probe_provider_releases(void) { return provider_releases; }
int probe_unrecognized_releases(void) { return unrecognized_releases; }

size_t probe_strlcpy(char *destination, const char *source, size_t size) {
    size_t length = strlen(source);
    if (size) {
        size_t copied = length < size ? length : size - 1;
        memcpy(destination, source, copied);
        destination[copied] = 0;
    }
    return length;
}

static const char *fixture_copy(const char *source, char **tail) {
    if (!source) return NULL;
    size_t length = strlen(source) + 1;
    char *cursor = *tail;
    memcpy(cursor, source, length);
    *tail += length;
    return cursor;
}

static struct provider_block *supply(void) {
    if (example->count < 0) return NULL;
#ifdef PROVIDER_OWNED
    struct provider_block *data = calloc(1, sizeof(*data));
    source_allocation = data;
    if (!data) return NULL;
#else
    struct provider_block *data = &borrowed;
    *data = (struct provider_block){0};
#endif
    char *tail = data->strings;
    for (int row = 0; row < example->count; ++row) {
        struct locale_sample input = example->values[row];
        data->records[row].language = fixture_copy(input.language, &tail);
        data->records[row].country = fixture_copy(input.country, &tail);
#ifndef PROVIDER_INLINE
        data->pointers[row] = data->records + row;
#endif
    }
    return data;
}

#ifdef PROVIDER_INLINE
SDL_Locale *SDL_GetPreferredLocales(void) {
    struct provider_block *data = supply();
    return data ? data->records : NULL;
}
#else
#ifdef PROVIDER_CONST
const SDL_Locale *const *
#else
SDL_Locale **
#endif
SDL_GetPreferredLocales(int *count) {
    struct provider_block *data = supply();
    if (data && count) *count = example->count;
    return data ? data->pointers : NULL;
}
#endif
