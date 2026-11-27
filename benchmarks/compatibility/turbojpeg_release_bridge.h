#ifndef MIZUME_TURBOJPEG_RELEASE_BRIDGE_H
#define MIZUME_TURBOJPEG_RELEASE_BRIDGE_H

#include <stddef.h>
#include <stdint.h>

#ifndef JPEG_MAX_SIDE
#define JPEG_MAX_SIDE 16
#endif
#ifndef JPEG_SLOT_BYTES
#define JPEG_SLOT_BYTES 4096
#endif

enum { SLOT_BYTES = JPEG_SLOT_BYTES, PREFIX_BYTES = 3, STEPS = 4 };

#ifdef __cplusplus
extern "C" {
#endif

struct image_encoder;
struct image_encoder *image_encoder_open(void);
void image_encoder_close(struct image_encoder *encoder);
int32_t image_encoder_step(struct image_encoder *encoder, int32_t step, int32_t lossless,
                           int32_t width, int32_t height, const uint8_t *rgb, size_t length,
                           uint8_t *output, size_t capacity);

#ifdef __cplusplus
}
#endif
#endif
