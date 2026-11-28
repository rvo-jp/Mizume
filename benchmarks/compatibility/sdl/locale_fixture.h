#ifndef MIZUME_LOCALE_FIXTURE_H
#define MIZUME_LOCALE_FIXTURE_H

#include <stddef.h>

struct locale_sample {
    const char *language;
    const char *country;
};

struct locale_case {
    const char *name;
    int count;
    int fail_output;
    struct locale_sample values[3];
};

#ifdef __cplusplus
extern "C" {
#endif

extern const struct locale_case cases[];
extern const size_t case_count;

void probe_start(const struct locale_case *test);
size_t probe_extent(const void *pointer);
void probe_end_borrow(void);
void probe_finish(void);
void *probe_calloc(size_t count, size_t size);
void probe_free(void *pointer);
size_t probe_strlcpy(char *destination, const char *source, size_t size);
int probe_copy_attempts(void);
int probe_provider_releases(void);
int probe_unrecognized_releases(void);

#ifdef __cplusplus
}
#endif

#endif
