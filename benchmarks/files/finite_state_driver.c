/* Give all variants the same file runtime and publication format. */
#include <stddef.h>
#include <stdint.h>

#ifndef STATE_WORDS
#define STATE_WORDS 2
#endif

struct read_budget {
    uint64_t per_read;
    uint64_t remaining;
    uint64_t *shared_remaining;
};

struct bytes;
typedef void (*fold_chunk)(void *, const unsigned char *, size_t);
typedef void (*fold_merge)(void *, const uint32_t *, size_t, const void *);
struct fold_schedule {
    uint32_t lanes, grain, summary_words, matrix_count;
    const uint32_t *columns;
    fold_chunk summarize;
    fold_merge merge;
};

void walk(void *, const unsigned char *, size_t);
void summarize(void *, const unsigned char *, size_t);
void mizume_file_fold(const char *, struct read_budget *, void *, fold_chunk, uint32_t,
                      const struct fold_schedule *);
struct bytes *mizume_bytes_new(struct bytes *, const char *, struct read_budget *);
void mizume_bytes_append_i32(struct bytes *, int32_t);
void mizume_bytes_append(struct bytes *, int32_t);
void mizume_bytes_save(const struct bytes *, const char *);
void mizume_bytes_drop(struct bytes *);

static void merge(void *raw, const uint32_t *summary, size_t count, const void *workspace) {
    (void)count;
    (void)workspace;
    uint32_t *state = raw;
    const uint32_t *selected = summary + (state[1] != 0) * STATE_WORDS;
    for (size_t index = 0; index < STATE_WORDS; ++index) {
        if (index == 1) {
            state[index] = selected[index];
        } else {
            state[index] += selected[index];
        }
    }
}

int main(int argc, char **argv) {
    if (argc != 3) {
        return 64;
    }
    const struct fold_schedule parallel = {4, 256 * 1024, 2 * STATE_WORDS, 0, NULL, summarize, merge};
    struct read_budget budget = {UINT64_MAX, UINT64_MAX, NULL};
    uint32_t state[STATE_WORDS] = {INITIAL_COUNT};
    mizume_file_fold(argv[1], &budget, state, walk, 1024 * 1024, PROVED_JOIN ? &parallel : NULL);
    struct bytes *result = mizume_bytes_new(NULL, NULL, NULL);
    for (size_t index = 0; index < STATE_WORDS; ++index) {
        if (index != 0) {
            mizume_bytes_append(result, 10);
        }
        mizume_bytes_append_i32(result, (int32_t)state[index]);
    }
    mizume_bytes_save(result, argv[2]);
    mizume_bytes_drop(result);
    return 0;
}
