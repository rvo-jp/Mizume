#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

struct digest_state {
    uint32_t words[8];
    uint64_t bytes;
    int32_t phase;
};

void mizume_sha_probe(const struct digest_state *, const void *, uint64_t, int32_t,
                      int32_t, struct digest_state *);

#ifdef MIZUME_LINUX_FEATURE_TEST
void mizume_probe_load_features(void);
#endif

static uint64_t random_state = 0x332a6b42c9f85101ULL;
static uint64_t next(void) {
    random_state ^= random_state << 13;
    random_state ^= random_state >> 7;
    random_state ^= random_state << 17;
    return random_state;
}

static void examine(const unsigned char *bytes, uint64_t length, int padding) {
    struct digest_state prior, reference, machine;
    for (int i = 0; i < 8; ++i) {
        prior.words[i] = (uint32_t)next();
    }
    prior.bytes = next();
    prior.phase = (int32_t)next();
    mizume_sha_probe(&prior, bytes, length, padding, 0, &reference);
    mizume_sha_probe(&prior, bytes, length, padding, 1, &machine);
    if (reference.bytes != prior.bytes || machine.bytes != prior.bytes
        || reference.phase != prior.phase || machine.phase != prior.phase
        || memcmp(reference.words, machine.words, sizeof machine.words)) {
        fprintf(stderr, "different SHA state at length %llu and padding %d\n",
                (unsigned long long)length, padding);
        exit(1);
    }
}

int main(void) {
#ifdef MIZUME_LINUX_FEATURE_TEST
    mizume_probe_load_features();
#endif
    unsigned char data[112];
    size_t cases = 0;
    for (size_t run = 0; run < 4096; ++run) {
        for (size_t i = 0; i < sizeof data; ++i) {
            data[i] = (unsigned char)next();
        }
        examine(data + run % 32, 64, 0);
        ++cases;
    }
    const long page = sysconf(_SC_PAGESIZE);
    if (page < 128) {
        return 2;
    }
    unsigned char *pages = mmap(NULL, (size_t)page * 2, PROT_READ | PROT_WRITE,
                                MAP_PRIVATE | MAP_ANON, -1, 0);
    if (pages == MAP_FAILED || mprotect(pages + page, (size_t)page, PROT_NONE)) {
        return 2;
    }
    for (size_t off = 1; off <= 65; ++off) {
        pages[page - off] = (unsigned char)next();
    }
    for (size_t length = 0; length <= 65; ++length) {
        for (int padding = 0; padding <= 2; ++padding) {
            examine(pages + page - length, length, padding);
            ++cases;
        }
    }
    if (munmap(pages, (size_t)page * 2)) {
        return 2;
    }
    printf("%zu\n", cases);
}

