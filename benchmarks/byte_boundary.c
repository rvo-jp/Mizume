// Caller-owned bytes and a per-call owned copy, both using the same upstream implementation.
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "xxhash.h"

typedef XXH32_hash_t (*Hash)(const void *, size_t, XXH32_hash_t);
typedef XXH32_hash_t (*Boundary)(Hash, const void *, size_t, XXH32_hash_t);

static XXH32_hash_t borrowed(Hash hash, const void *bytes, size_t length, XXH32_hash_t seed) {
    return hash(bytes, length, seed);
}

static XXH32_hash_t copied(Hash hash, const void *bytes, size_t length, XXH32_hash_t seed) {
    if (!length) return hash(bytes, length, seed);
    void *copy = malloc(length);
    if (!copy) exit(2);
    memcpy(copy, bytes, length);
    XXH32_hash_t result = hash(copy, length, seed);
    free(copy);
    return result;
}

static const void *original;
static size_t original_length;
static int expect_copy;

static XXH32_hash_t check_bytes(const void *bytes, size_t length, XXH32_hash_t seed) {
    if (length != original_length || (length && memcmp(bytes, original, length))) exit(3);
    if ((bytes != original) != expect_copy) exit(4);
    return seed;
}

static uint64_t now_ns(void) {
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC, &time)) exit(5);
    return (uint64_t)time.tv_sec * UINT64_C(1000000000) + (uint64_t)time.tv_nsec;
}

int main(int argc, char **argv) {
    if (argc != 4) return 1;
    size_t length = strtoul(argv[2], NULL, 10);
    size_t repeats = strtoul(argv[3], NULL, 10);
    if (length > 1048576 || repeats == 0 || repeats > 262144) return 1;
    unsigned char *bytes = malloc(length ? length : 1);
    if (!bytes) return 2;
    for (size_t i = 0; i < length; i++) bytes[i] = (unsigned char)(i * 131 + i / 251);

    Boundary boundary = NULL;
    if (!strcmp(argv[1], "borrow")) boundary = borrowed;
    else if (!strcmp(argv[1], "copy")) boundary = copied;
    else if (strcmp(argv[1], "reference")) return 1;

    original = bytes;
    original_length = length;
    expect_copy = boundary == copied && length > 0;
    if (boundary && boundary(check_bytes, bytes, length, 17) != 17) return 3;
    XXH32_hash_t value = 17;
    uint64_t start = now_ns();
    if (boundary) {
        for (size_t i = 0; i < repeats; i++) value = boundary(XXH32, bytes, length, value);
    } else {
        for (size_t i = 0; i < repeats; i++) value = XXH32(bytes, length, value);
    }
    uint64_t duration = now_ns() - start;
    free(bytes);
    printf("%" PRIu32 " %" PRIu64 "\n", (uint32_t)value, duration);
}
