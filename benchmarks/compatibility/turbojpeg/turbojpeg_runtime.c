/* Time the public encoder after independently checking the same workload. */
#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "turbojpeg_release_checks.h"

enum { ROUNDS = 18, WARMUP = 32, MAX_CANDIDATES = 9 };

struct workload {
    const char *name;
    int width, height, iterations;
    int modes[STEPS];
};

static const struct workload workloads[] = {
    {"tiny_steady", 7, 5, 650, {0, 0, 0, 0}},
    {"tiny_switch", 7, 5, 650, {0, 1, 0, 1}},
    {"large_steady", 96, 96, 80, {0, 0, 0, 0}},
    {"large_switch", 96, 96, 80, {0, 1, 0, 1}},
};

static int encode(encode_series entry, const struct workload *work, const uint8_t *input, uint8_t *output) {
    const int *m = work->modes;
    size_t length = (size_t)work->width * work->height * 3;
    return entry(STEPS, m[0], m[1], m[2], m[3], work->width, work->height,
                 input, length, output, STEPS * SLOT_BYTES);
}

static int inspect(const struct workload *work, const uint8_t *input, const uint8_t *output,
                   uint64_t *fingerprint, unsigned *acquisitions) {
    uint64_t hash = UINT64_C(14695981039346656037);
    unsigned used = 0;
    for (int step = 0; step < STEPS; ++step) {
        const uint8_t *slot = output + step * SLOT_BYTES;
        size_t length = (size_t)slot[2] * 256u + slot[1];
        if (slot[0] > 1 || (step == 0 && slot[0] != 1) ||
            !length || length > SLOT_BYTES - PREFIX_BYTES ||
            !is_guarded(slot + PREFIX_BYTES + length, slot + SLOT_BYTES)) return 0;
        const uint8_t *jpeg = slot + PREFIX_BYTES;
        int actual = mode_of(jpeg, length);
        if (actual != work->modes[step] ||
            !pixels_match(jpeg, length, input, work->width, work->height, actual)) return 0;
        used += slot[0];
        for (size_t index = 0; index < length; ++index)
            hash = (hash ^ jpeg[index]) * UINT64_C(1099511628211);
        hash = (hash ^ length) * UINT64_C(1099511628211);
    }
    *fingerprint = hash;
    *acquisitions = used;
    return 1;
}

static int checked(encode_series entry, const struct workload *work,
                   const uint8_t *input, uint8_t *guarded,
                   uint64_t *fingerprint, unsigned *acquisitions) {
    size_t total = GUARD + STEPS * SLOT_BYTES + GUARD;
    memset(guarded, 0xa5, total);
    uint8_t *out = guarded + GUARD;
    return !encode(entry, work, input, out) &&
        is_guarded(guarded, out) &&
        is_guarded(out + STEPS * SLOT_BYTES, guarded + total) &&
        inspect(work, input, out, fingerprint, acquisitions);
}

static int timed(encode_series entry, const struct workload *work, const uint8_t *input,
                 uint8_t *output, uint64_t *elapsed) {
    struct timespec begin, end;
    if (clock_gettime(CLOCK_MONOTONIC, &begin)) return 0;
    for (int iteration = 0; iteration < work->iterations; ++iteration)
        if (encode(entry, work, input, output)) return 0;
    if (clock_gettime(CLOCK_MONOTONIC, &end)) return 0;
    int64_t nanoseconds = (int64_t)(end.tv_sec - begin.tv_sec) * INT64_C(1000000000)
                          + end.tv_nsec - begin.tv_nsec;
    if (nanoseconds <= 0) return 0;
    *elapsed = (uint64_t)nanoseconds;
    return 1;
}

int main(int argc, char **argv) {
    int count = argc - 1;
    if (count < 1 || count > MAX_CANDIDATES) return 10;
    void *images[MAX_CANDIDATES];
    encode_series entries[MAX_CANDIDATES];
    for (int i = 0; i < count; ++i) {
        images[i] = dlopen(argv[i + 1], RTLD_NOW | RTLD_LOCAL);
        if (!images[i]) {
            fprintf(stderr, "%s\n", dlerror());
            return 11;
        }
        entries[i] = (encode_series)dlsym(images[i], "encode_series");
        if (!entries[i]) return 12;
    }
    uint8_t *guarded = malloc(GUARD + STEPS * SLOT_BYTES + GUARD);
    uint8_t *input = malloc(JPEG_MAX_SIDE * JPEG_MAX_SIDE * 3);
    uint8_t *reference = malloc(STEPS * SLOT_BYTES);
    if (!guarded || !input || !reference) return 13;
    for (size_t index = 0; index < JPEG_MAX_SIDE * JPEG_MAX_SIDE * 3; ++index)
        input[index] = (uint8_t)(index * 71 + index * index * 17);

    for (size_t w = 0; w < sizeof(workloads) / sizeof(*workloads); ++w) {
        const struct workload *work = workloads + w;
        uint64_t fingerprint[MAX_CANDIDATES];
        unsigned acquisitions[MAX_CANDIDATES];
        for (int i = 0; i < count; ++i) {
            if (!checked(entries[i], work, input, guarded, &fingerprint[i], &acquisitions[i])) return 14;
            if (i == 0) memcpy(reference, guarded + GUARD, STEPS * SLOT_BYTES);
            for (int step = 0; step < STEPS; ++step) {
                size_t offset = (size_t)step * SLOT_BYTES + 1;
                if (memcmp(reference + offset, guarded + GUARD + offset, SLOT_BYTES - 1)) return 15;
            }
            if (fingerprint[i] != fingerprint[0]) return 15;
            printf("check %s %d %u %016" PRIx64 " %d\n",
                   work->name, i, acquisitions[i], fingerprint[i], work->iterations);
            for (int pass = 0; pass < WARMUP; ++pass)
                if (encode(entries[i], work, input, guarded + GUARD)) return 16;
        }
        for (int round = 0; round < ROUNDS; ++round) {
            for (int slot = 0; slot < count; ++slot) {
                int candidate = (round + slot) % count;
                uint64_t elapsed;
                if (!timed(entries[candidate], work, input, guarded + GUARD, &elapsed)) return 17;
                printf("sample %s %d %d %" PRIu64 "\n", work->name, candidate, round, elapsed);
            }
        }
        for (int i = 0; i < count; ++i) {
            uint64_t final_fingerprint;
            unsigned final_acquisitions;
            if (!checked(entries[i], work, input, guarded, &final_fingerprint, &final_acquisitions) ||
                final_fingerprint != fingerprint[i] || final_acquisitions != acquisitions[i])
                return 18;
        }
    }
    free(reference);
    free(input);
    free(guarded);
    for (int i = 0; i < count; ++i)
        if (dlclose(images[i])) return 19;
    return 0;
}
