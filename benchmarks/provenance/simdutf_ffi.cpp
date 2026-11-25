#include "simdutf.h"

#include <cstdint>
#include <vector>

std::vector<char16_t> units_le(const void *source, size_t size) {
  const auto *raw = static_cast<const uint8_t *>(source);
  std::vector<char16_t> input(size / 2);
  for (size_t index = 0; index < input.size(); ++index) {
    input[index] = char16_t(raw[2 * index] | (uint16_t(raw[2 * index + 1]) << 8));
  }
  return input;
}

extern "C" size_t coctra_simdutf_legacy(const void *source, size_t size,
                                        void *output, size_t capacity) {
  if (size % 2 != 0) {
    return 0;
  }
  const auto input = units_le(source, size);
  return simdutf::convert_utf16_to_utf8_safe(input.data(), input.size(),
                                            static_cast<char *>(output), capacity);
}

#if COCTRA_SIMDUTF_DETAILS
extern "C" int32_t coctra_simdutf_details(const void *source, size_t size,
                                          void *output, size_t capacity,
                                          void *metadata, size_t extent) {
  if (size % 2 != 0 || extent < 16) {
    return 3;
  }
  const auto input = units_le(source, size);
  const auto result = simdutf::convert_utf16_to_utf8_safe_with_details(
      input.data(), input.size(), static_cast<char *>(output), capacity);
  auto *counts = static_cast<uint8_t *>(metadata);
  for (unsigned i = 0; i < 8; ++i) {
    counts[i] = uint8_t(uint64_t(result.input_count) >> (8 * i));
    counts[i + 8] = uint8_t(uint64_t(result.output_count) >> (8 * i));
  }
  switch (result.error) {
  case simdutf::error_code::SUCCESS:
    return 0;
  case simdutf::error_code::OUTPUT_BUFFER_TOO_SMALL:
    return 1;
  case simdutf::error_code::SURROGATE:
    return 2;
  default:
    return 4;
  }
}
#endif
