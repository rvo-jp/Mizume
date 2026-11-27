/* Judge produced bytes using a separately linked decoder and a frame parser. */
#include <dlfcn.h>
#include "turbojpeg_release_bridge.h"
#include <stdio.h>
#include <string.h>
#include "turbojpeg.h"

enum { GUARD = 8 };
typedef int32_t (*encode_series)(int32_t, int32_t, int32_t, int32_t, int32_t, int32_t, int32_t,
                                  const uint8_t *, size_t, uint8_t *, size_t);

static int mode_of(const uint8_t *bytes, size_t length) {
    if (length < 2 || bytes[0] != 0xff || bytes[1] != 0xd8) return -1;
    for (size_t at = 2; at + 4 <= length && bytes[at] == 0xff;) {
        unsigned marker = bytes[at + 1];
        if (marker >= 0xc0 && marker <= 0xc3) return marker == 0xc3;
        size_t segment = (size_t)bytes[at + 2] * 256u + bytes[at + 3];
        if (marker == 0xd9 || marker == 0xda || segment < 2) return -1;
        at += segment + 2;
    }
    return -1;
}

static int is_guarded(const uint8_t *start, const uint8_t *end) {
    for (; start < end; ++start) if (*start != 0xa5) return 0;
    return 1;
}

static int pixels_match(const uint8_t *jpeg, size_t length, const uint8_t *input,
                        int width, int height, int lossless) {
    tjhandle reader = tjInitDecompress();
    if (!reader) return 0;
    int w, h, subsampling, color;
    uint8_t decoded[16 * 16 * 3];
    int ok = !tjDecompressHeader3(reader, jpeg, (unsigned long)length, &w, &h, &subsampling, &color)
        && w == width && h == height
        && !tjDecompress2(reader, jpeg, (unsigned long)length, decoded, w, w * 3, h, TJPF_RGB, 0)
        && (!lossless || !memcmp(decoded, input, (size_t)(w * h * 3)));
    return !tjDestroy(reader) && ok;
}

int main(int argc, char **argv) {
    if (argc != 3) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    encode_series encode = (encode_series)dlsym(image, "encode_series");
    if (!encode) return 12;
    const int sizes[][2] = {{7, 5}, {11, 9}, {16, 8}};
    const int modes[][STEPS] = {{0, 0, 0, 0}, {1, 1, 1, 1}, {0, 1, 0, 0}, {1, 0, 1, 0}};
    const int counts[] = {3, 3, 4, 4};
    unsigned passed = 0, wrong_mode = 0, acquisitions = 0;
    uint8_t input[16 * 16 * 3] = {0}, guarded[GUARD + STEPS * SLOT_BYTES + GUARD];
    uint8_t *out = guarded + GUARD;
    memset(guarded, 0xa5, sizeof(guarded));
    if (encode(0, 0, 0, 0, 0, 7, 5, NULL, 0, NULL, 0) != 0 ||
        encode(5, 0, 0, 0, 0, 7, 5, NULL, 0, NULL, 0) != -9 ||
        encode(1, 0, 0, 0, 0, 7, 5, input, 7 * 5 * 3, out, 0) != -2 ||
        !is_guarded(guarded, guarded + sizeof(guarded))) return 20;
    for (size_t shape = 0; shape < sizeof(sizes) / sizeof(*sizes); ++shape) {
        int width = sizes[shape][0], height = sizes[shape][1];
        size_t length = (size_t)(width * height * 3);
        for (size_t j = 0; j < length; ++j) input[j] = (uint8_t)(j * 71 + j * j * 17);
        for (size_t series = 0; series < sizeof(counts) / sizeof(*counts); ++series) {
            const int *m = modes[series];
            int count = counts[series];
            memset(guarded, 0xa5, sizeof(guarded));
            if (encode(count, m[0], m[1], m[2], m[3], width, height,
                       input, length, out, STEPS * SLOT_BYTES)) return 13;
            if (!is_guarded(guarded, out) ||
                !is_guarded(out + count * SLOT_BYTES, guarded + sizeof(guarded))) return 14;
            for (int step = 0; step < count; ++step) {
                const uint8_t *slot = out + step * SLOT_BYTES;
                size_t bytes = (size_t)slot[2] * 256u + slot[1];
                if (slot[0] > 1 || (step == 0 && slot[0] != 1) ||
                    !bytes || bytes > SLOT_BYTES - PREFIX_BYTES ||
                    !is_guarded(slot + PREFIX_BYTES + bytes, slot + SLOT_BYTES)) return 15;
                const uint8_t *jpeg = slot + PREFIX_BYTES;
                int actual = mode_of(jpeg, bytes);
                if (actual < 0 || !pixels_match(jpeg, bytes, input, width, height, actual)) return 16;
                acquisitions += slot[0];
                if (actual == m[step]) ++passed;
                else ++wrong_mode;
            }
        }
    }
    FILE *record = fopen(argv[2], "wb");
    if (!record) return 17;
    int wrote = fprintf(record, "{\"passed\":%u,\"wrong_mode\":%u,\"encoder_acquisitions\":%u,"
                        "\"boundary_checks\":3}\n", passed, wrong_mode, acquisitions);
    int closed = fclose(record);
    if (wrote < 0 || closed || dlclose(image)) return 18;
    return wrong_mode ? 19 : 0;
}
