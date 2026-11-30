#include <cstddef>
#include <cstdint>


static int calibrate(const std::uint8_t* array, std::size_t index) {
    const auto sample = array[index * 2] | (int(array[index * 2 + 1]) << 8);
    return sample - 1000;
}

extern "C" std::int32_t s2_ndvi_mask(
    const std::uint8_t* red, std::size_t red_bytes,
    const std::uint8_t* nir, std::size_t nir_bytes,
    const std::uint8_t* scl, std::size_t scl_bytes,
    std::uint8_t* output, std::size_t cells) {
    if (cells == 0 || cells > 1048576 || red_bytes != 2 * cells || nir_bytes != 2 * cells
        || scl_bytes != cells) return 65;
    for (std::size_t i = 0; i < cells; i++) {
        const auto a = calibrate(red, i);
        const auto b = calibrate(nir, i);
        const auto quality = scl[i];
        const auto denominator = a + b;
#ifdef AFFINE_NDVI
        const bool valid = (quality >= 4 && quality <= 6) & (a >= 0) & (b >= 0) & (denominator > 0);
        output[i] = valid ? 7*b >= 13*a : 255;
#else
        if (quality < 4 || quality > 6 || a < 0 || b < 0 || denominator == 0)
            output[i] = 255;
        else
            output[i] = 10 * (b - a) >= 3 * denominator;
#endif
    }
    return 0;
}
