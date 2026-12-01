/* Compare compiled IEEE CRC lowering with the independent zlib reference. */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <zlib.h>

extern uint32_t crc_fold_check(const unsigned char *, uint64_t, uint32_t);

extern void mizume_probe_load_features(void);

static unsigned checks;

static uint32_t verify(const unsigned char *bytes, size_t length, uint32_t seed) {
    const uint32_t actual = crc_fold_check(bytes, length, seed);
    const uint32_t expected = ~(uint32_t)crc32(~seed, bytes, (uInt)length);
    assert(actual == expected);
    ++checks;
    return actual;
}

int main(void) {
    mizume_probe_load_features();
    static const size_t lengths[] = {0, 1, 2, 7, 8, 9, 15, 16, 17, 31, 63, 64, 65, 32767, 32768, 32769};
    unsigned char input[32776] = {0};
    verify(input, 8, 0);
    for (unsigned bit = 0; bit < 32; ++bit) {
        verify(input, 8, UINT32_C(1) << bit);
    }
    for (unsigned bit = 0; bit < 64; ++bit) {
        input[bit / 8] = (unsigned char)(1U << (bit % 8));
        verify(input, 8, 0);
        input[bit / 8] = 0;
    }
    uint32_t random = UINT32_C(244003);
    for (size_t index = 0; index < sizeof input; ++index) {
        random = random * UINT32_C(1664525) + UINT32_C(1013904223);
        input[index] = random >> 24;
    }
    for (size_t offset = 0; offset < 8; ++offset) {
        const unsigned char *bytes = input + offset;
        for (size_t index = 0; index < sizeof lengths / sizeof lengths[0]; ++index) {
            const size_t length = lengths[index];
            const size_t split = length / 3;
            const uint32_t seed = random ^ (uint32_t)(offset + length);
            const uint32_t expected = verify(bytes, length, seed);
            const uint32_t prefix = verify(bytes, split, seed);
            assert(verify(bytes + split, length - split, prefix) == expected);
        }
    }

    const size_t page = (size_t)sysconf(_SC_PAGESIZE);
    assert(page >= 16);
    unsigned char *mapping = mmap(NULL, 2 * page, PROT_READ | PROT_WRITE,
                                  MAP_PRIVATE | MAP_ANON, -1, 0);
    assert(mapping != MAP_FAILED);
    memset(mapping + page - 16, 0x13, 16);
    assert(mprotect(mapping + page, page, PROT_NONE) == 0);
    for (size_t length = 0; length <= 16; ++length) {
        verify(mapping + page - length, length, (uint32_t)length);
    }
    assert(munmap(mapping, page * 2) == 0);
    printf("%u\n", checks);
    return 0;
}
