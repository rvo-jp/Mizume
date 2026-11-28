#ifndef MIZUME_TURBOJPEG_RELEASE_CHECKS_H
#define MIZUME_TURBOJPEG_RELEASE_CHECKS_H

#include "turbojpeg_release_bridge.h"
#include "turbojpeg.h"
#include <string.h>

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
    uint8_t decoded[JPEG_MAX_SIDE * JPEG_MAX_SIDE * 3];
    int ok = !tjDecompressHeader3(reader, jpeg, (unsigned long)length, &w, &h, &subsampling, &color)
        && w == width && h == height
        && !tjDecompress2(reader, jpeg, (unsigned long)length, decoded, w, w * 3, h, TJPF_RGB, 0)
        && (!lossless || !memcmp(decoded, input, (size_t)(w * h * 3)));
    return !tjDestroy(reader) && ok;
}

#endif
