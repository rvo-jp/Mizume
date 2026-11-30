#include <algorithm>
#include <bit>
#include <cstddef>
#include <cstdint>

static int amplitude(const std::uint8_t* bytes) {
    const auto raw = bytes[0] + (int(bytes[1]) << 8);
#ifdef SIGNED_PCM_LOAD
    const int sample = std::bit_cast<std::int16_t>(std::uint16_t(raw));
    return sample < 0 ? -sample : sample;
#else
    return raw < 32768 ? raw : 65536 - raw;
#endif
}

extern "C" std::int32_t pcm16_stereo_peak(const std::uint8_t* data, std::size_t bytes,
                                         std::size_t frames) {
    if (frames > 4194304 || bytes != frames * 4) return -1;
    int peak = 0;
    for (std::size_t i = 0; i < frames; ++i) {
        const auto frame = data + 4*i;
        peak = std::max(peak, std::max(amplitude(frame), amplitude(frame+2)));
    }
    return peak;
}
