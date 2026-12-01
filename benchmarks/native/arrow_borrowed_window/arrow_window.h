#pragma once

#include <arrow/array.h>
#include <bit>
#include <limits>
#include <stdexcept>

static_assert(std::endian::native == std::endian::little);

struct Window {
    const uint8_t* values = nullptr;
    size_t value_bytes = 0;
    const uint8_t* validity = nullptr;
    size_t bitmap_bytes = 0;
    size_t rows = 0;
    size_t origin = 0;

    template<typename Summary>
    size_t calculate(Summary summary) const {
        return summary(values, value_bytes, validity, bitmap_bytes, rows, origin);
    }
};

template<typename Field>
inline Window get_window(const arrow::NumericArray<Field>& array, int64_t max_rows) {
    constexpr size_t cell_bytes = sizeof(typename Field::c_type);
    if (array.length() == 0) return {};
    const auto& data = *array.data();
    if (array.length() < 0 || array.length() > max_rows || data.offset < 0 ||
        data.offset > std::numeric_limits<int64_t>::max() - array.length()) {
        throw std::runtime_error("invalid row range");
    }
    if (data.buffers.size() != 2 || data.buffers[1] == nullptr ||
        !data.buffers[1]->is_cpu() || data.buffers[1]->data() == nullptr || data.buffers[1]->size() < 0 ||
        size_t(data.offset + array.length()) > size_t(data.buffers[1]->size()) / cell_bytes) {
        throw std::runtime_error("missing primitive storage");
    }
    Window span;
    span.rows = size_t(array.length());
    span.values = data.buffers[1]->data() + size_t(data.offset) * cell_bytes;
    span.value_bytes = span.rows * cell_bytes;
    if (data.buffers[0] != nullptr) {
        if (!data.buffers[0]->is_cpu() || data.buffers[0]->data() == nullptr ||
            data.buffers[0]->size() < 0) throw std::runtime_error("missing CPU validity storage");
        const size_t byte_offset = size_t(data.offset) / 8;
        span.origin = size_t(data.offset) % 8;
        span.bitmap_bytes = (span.rows + span.origin + 7) / 8;
        if (byte_offset + span.bitmap_bytes > size_t(data.buffers[0]->size())) {
            throw std::runtime_error("missing validity storage");
        }
        span.validity = data.buffers[0]->data() + byte_offset;
    } else if (data.null_count.load() > 0) {
        throw std::runtime_error("missing declared NULL validity storage");
    }
    return span;
}
