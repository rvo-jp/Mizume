/* Research-only bridge from an uncomplemented IEEE CRC state to zlib. */
#include <stdint.h>
#include <stddef.h>
#include <zlib.h>

uint32_t mizume_probe_crc32(const unsigned char *data, size_t length, uint32_t state) {
    if (length == 0) {
        return state;
    }
    return ~(uint32_t)crc32_z((uint32_t)~state, data, length);
}

#ifdef MIZUME_CHECK_PROVIDER
#include <stdio.h>

static uint32_t scalar(const unsigned char *data, size_t length, uint32_t state) {
    for (size_t position = 0; position < length; ++position) {
        state ^= data[position];
        for (int bit = 0; bit < 8; ++bit) {
            const uint32_t low = state & 1;
            state = (state >> 1) ^ (low ? UINT32_C(0xedb88320) : 0);
        }
    }
    return state;
}

int main(void) {
    uint32_t random = UINT32_C(0x1bcb499d);
    unsigned char data[4098];
    for (size_t i = 0; i < sizeof(data); ++i) {
        random = random * UINT32_C(1664525) + UINT32_C(1013904223);
        data[i] = (unsigned char)(random >> 24);
    }
    unsigned int checked = 0;
    for (int sample = 0; sample < 26; ++sample) {
        random = random * UINT32_C(1664525) + UINT32_C(1013904223);
        uint32_t seed = sample < 2 ? (sample ? UINT32_MAX : 0) : random;
        if (mizume_probe_crc32(NULL, 0, seed) != seed) {
            return 1;
        }
        ++checked;
        for (unsigned int octet = 0; octet < 256; ++octet) {
            const unsigned char one = (unsigned char)octet;
            if (mizume_probe_crc32(&one, 1, seed) != scalar(&one, 1, seed)) {
                return 2;
            }
            ++checked;
        }
        for (size_t offset = 0; offset < 8; ++offset) {
            for (size_t length = 0; length < 73; ++length) {
                const unsigned char *span = data + offset;
                const size_t boundary = length / 2;
                const uint32_t expected = scalar(span, length, seed);
                const uint32_t first = mizume_probe_crc32(span, boundary, seed);
                if (mizume_probe_crc32(span, length, seed) != expected
                    || mizume_probe_crc32(span + boundary, length - boundary, first) != expected) {
                    return 3;
                }
                checked += 2;
            }
        }
        if (mizume_probe_crc32(data + 1, 4097, seed) != scalar(data + 1, 4097, seed)) {
            return 4;
        }
        ++checked;
    }
    printf("{\"zlib\":\"%s\",\"checks\":%u}\n", zlibVersion(), checked);
    return 0;
}
#endif
