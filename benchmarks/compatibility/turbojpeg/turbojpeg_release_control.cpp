#include <memory>
#include "turbojpeg_release_bridge.h"

extern "C" int32_t encode_series(int32_t count, int32_t first, int32_t second, int32_t third, int32_t fourth,
                                int32_t width, int32_t height, const uint8_t *rgb, size_t length,
                                uint8_t *output, size_t capacity) {
    if (count < 0 || count > STEPS) return -9;
    const int32_t modes[] = {first, second, third, fourth};
    for (int32_t cursor = 0; cursor < count;) {
        int32_t end = cursor + 1;
        while (end < count &&
                (ENCODER_POLICY == 0 || modes[end] == modes[end - 1] ||
                 (ENCODER_POLICY == 1 && modes[end] == 1))) ++end;

        std::unique_ptr<image_encoder, decltype(&image_encoder_close)> encoder(
            image_encoder_open(), image_encoder_close);
        if (!encoder) return -1;
        while (cursor < end) {
            int32_t status = image_encoder_step(encoder.get(), cursor, modes[cursor], width, height,
                                                rgb, length, output, capacity);
            if (status) return status;
            ++cursor;
        }
    }
    return 0;
}
