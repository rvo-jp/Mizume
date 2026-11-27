#include <cstdint>
#include <memory>
#include "turbojpeg.h"

extern "C" tjhandle trial_decoder(int mode);
extern "C" void trial_destroy(tjhandle handle);

extern "C" std::int32_t image_dimension(const std::uint8_t *data, std::size_t length, std::int32_t axis) {
    std::unique_ptr<void, decltype(&trial_destroy)> handle(trial_decoder(TJINIT_DECOMPRESS), trial_destroy);
    if (!handle || tj3DecompressHeader(handle.get(), data, length) != 0) return -1;
    if (axis == 0) return tj3Get(handle.get(), TJPARAM_JPEGWIDTH);
    if (axis == 1) return tj3Get(handle.get(), TJPARAM_JPEGHEIGHT);
    return -1;
}
