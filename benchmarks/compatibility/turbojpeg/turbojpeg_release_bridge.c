/* Adapt TurboJPEG's opaque handle and owned output to a bounded caller buffer. */
#include "turbojpeg_release_bridge.h"
#include <stdlib.h>
#include <string.h>
#include "turbojpeg.h"

struct image_encoder {
    tjhandle handle;
    int first;
};

struct image_encoder *image_encoder_open(void) {
    tjhandle handle = tj3Init(TJINIT_COMPRESS);
    if (!handle) return NULL;
    struct image_encoder *encoder = malloc(sizeof(*encoder));
    if (!encoder || tj3Set(handle, TJPARAM_QUALITY, 90)
                 || tj3Set(handle, TJPARAM_SUBSAMP, TJSAMP_444)) {
        free(encoder);
        tj3Destroy(handle);
        return NULL;
    }
    *encoder = (struct image_encoder){handle, 1};
    return encoder;
}

void image_encoder_close(struct image_encoder *encoder) {
    tj3Destroy(encoder->handle);
    free(encoder);
}

int32_t image_encoder_step(struct image_encoder *encoder, int32_t step, int32_t lossless,
                           int32_t width, int32_t height, const uint8_t *rgb, size_t length,
                           uint8_t *output, size_t capacity) {
    if (step < 0 || step > 3 || (lossless != 0 && lossless != 1) ||
        width < 1 || width > JPEG_MAX_SIDE || height < 1 || height > JPEG_MAX_SIDE ||
        (size_t)(width * height * 3) != length || !rgb || !output ||
        capacity < (size_t)(step + 1) * SLOT_BYTES) return -2;

    unsigned char *compressed = NULL;
    size_t bytes = 0;
    int result = -3;
    if (!tj3Set(encoder->handle, TJPARAM_LOSSLESS, lossless) &&
        !tj3Compress8(encoder->handle, rgb, width, width * 3, height, TJPF_RGB,
                      &compressed, &bytes) && bytes && bytes <= SLOT_BYTES - PREFIX_BYTES) {
        uint8_t *slot = output + step * SLOT_BYTES;
        slot[0] = (uint8_t)encoder->first;
        slot[1] = (uint8_t)bytes;
        slot[2] = (uint8_t)(bytes >> 8);
        memcpy(slot + PREFIX_BYTES, compressed, bytes);
        encoder->first = 0;
        result = 0;
    }
    tj3Free(compressed);
    return result;
}
