#include "control.h"
#include "cells.h"
#include "window.h"

#include <arrow/array.h>
#include <arrow/builder.h>
#include <arrow/io/file.h>
#include <arrow/record_batch.h>
#include <parquet/arrow/reader.h>
#include <parquet/file_reader.h>

#include <algorithm>
#include <array>
#include <bit>
#include <chrono>
#include <iostream>
#include <limits>
#include <numeric>
#include <stdexcept>
#include <string_view>
#include <vector>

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

static Window get_window(const arrow::Int32Array& array) {
    if (array.length() == 0) return {};
    const auto& data = *array.data();
    if (array.length() < 0 || array.length() > 65536 || data.offset < 0 ||
        data.offset > std::numeric_limits<int64_t>::max() - array.length()) {
        throw std::runtime_error("invalid row range");
    }
    if (data.buffers.size() != 2 || data.buffers[1] == nullptr ||
        data.offset + array.length() > data.buffers[1]->size() / 4) {
        throw std::runtime_error("missing int32 storage");
    }
    Window span;
    span.rows = size_t(array.length());
    span.values = data.buffers[1]->data() + size_t(data.offset) * 4;
    span.value_bytes = span.rows * 4;
    if (data.buffers[0] != nullptr) {
        const size_t byte_offset = size_t(data.offset) / 8;
        span.origin = size_t(data.offset) % 8;
        span.bitmap_bytes = (span.rows + span.origin + 7) / 8;
        if (byte_offset + span.bitmap_bytes > size_t(data.buffers[0]->size())) {
            throw std::runtime_error("missing validity storage");
        }
        span.validity = data.buffers[0]->data() + byte_offset;
    }
    return span;
}

static size_t reference(const arrow::Int32Array& array) {
    uint32_t hash = 2166136261u;
    for (int64_t i = 0; i < array.length(); ++i) {
        const bool valid = array.IsValid(i);
        hash = (hash ^ uint32_t(valid)) * 16777619u;
        hash = (hash ^ (valid ? uint32_t(array.Value(i)) : 0)) * 16777619u;
    }
    return (size_t(array.length()) << 32) | hash;
}

using Consumer = decltype(&arrow_window_summary);
constexpr std::array<Consumer, 4> consumers{
    arrow_window_summary, arrow_window_c, arrow_window_summary_cells, arrow_window_cells
};
constexpr std::array<std::string_view, 4> names{"mizume", "direct_c", "per_cell_mizume", "per_cell_c"};

static void compare(const arrow::Int32Array& array) {
    const Window view = get_window(array);
    const size_t expected = reference(array);
    for (Consumer candidate : consumers) {
        if (view.calculate(candidate) != expected) {
            throw std::runtime_error("summary does not match the Arrow array");
        }
    }
}

static arrow::Result<std::shared_ptr<arrow::Int32Array>> make_cases(int64_t rows, bool nulls) {
    arrow::Int32Builder values;
    ARROW_RETURN_NOT_OK(values.Reserve(rows + 11));
    uint32_t state = 0x751327d;
    for (int64_t i = 0; i < rows + 11; ++i) {
        state = state * 1664525u + 1013904223u;
        if (nulls && (state >> 28) % 3 == 0) ARROW_RETURN_NOT_OK(values.AppendNull());
        else ARROW_RETURN_NOT_OK(values.Append(std::bit_cast<int32_t>(state)));
    }
    ARROW_ASSIGN_OR_RAISE(auto column, values.Finish());
    return std::static_pointer_cast<arrow::Int32Array>(column->Slice(11, rows));
}

static arrow::Result<std::shared_ptr<arrow::Int32Array>> open_first(const char* filename, int64_t rows) {
    ARROW_ASSIGN_OR_RAISE(auto input, arrow::io::ReadableFile::Open(filename));
    ARROW_ASSIGN_OR_RAISE(auto file, parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
    std::shared_ptr<arrow::Schema> schema;
    ARROW_RETURN_NOT_OK(file->GetSchema(&schema));
    const int column = schema->GetFieldIndex("PULocationID");
    if (column < 0 || schema->field(column)->type()->id() != arrow::Type::INT32 ||
        file->parquet_reader()->metadata()->num_columns() != schema->num_fields()) {
        return arrow::Status::Invalid("expected a flat schema with PULocationID of int32");
    }
    file->set_batch_size(rows);
    ARROW_ASSIGN_OR_RAISE(auto stream, file->GetRecordBatchReader({0}, {column}));
    std::shared_ptr<arrow::RecordBatch> batch;
    ARROW_RETURN_NOT_OK(stream->ReadNext(&batch));
    if (batch == nullptr || batch->num_rows() != rows) {
        return arrow::Status::Invalid("short first batch");
    }
    return std::static_pointer_cast<arrow::Int32Array>(batch->column(0));
}

static void measure(std::string_view profile, const arrow::Int32Array& array) {
    compare(array);
    const Window view = get_window(array);
    const size_t expected = reference(array);
    constexpr std::size_t trials = 24;
    // Each repetition consumes about 1 Mi rows from the same resident buffers.
    const auto repetitions = size_t(1048576) / view.rows;
    std::array<std::array<double, trials>, consumers.size()> samples{};
    std::array<size_t, consumers.size()> order{0, 1, 2, 3};
    size_t trial = 0;
    do {
        for (const size_t arm : order) {
            const auto start = std::chrono::steady_clock::now();
            size_t check = 0;
            for (size_t step = 0; step < repetitions; ++step) check += view.calculate(consumers[arm]);
            const auto finish = std::chrono::steady_clock::now();
            if (check != expected * repetitions) throw std::runtime_error("timed result changed");
            samples[arm][trial] = std::chrono::duration<double, std::nano>(finish - start).count() /
                double(repetitions * view.rows);
        }
        ++trial;
    } while (std::next_permutation(order.begin(), order.end()));
    if (trial != trials) throw std::runtime_error("unexpected number of orders");
    std::cout << "{\"profile\":\"" << profile << "\",\"rows\":" << view.rows
              << ",\"bitmap_bytes\":" << view.bitmap_bytes << ",\"bit_origin\":" << view.origin
              << ",\"nulls\":" << array.null_count() << ",\"digest\":" << (expected & 0xffffffffu)
              << ",\"repetitions\":" << repetitions << ",\"ns_per_row\":{";
    for (size_t arm = 0; arm < consumers.size(); ++arm) {
        if (arm != 0) std::cout << ',';
        std::cout << '"' << names[arm] << "\":[";
        for (size_t trial = 0; trial < trials; ++trial) {
            if (trial != 0) std::cout << ',';
            std::cout << samples[arm][trial];
        }
        std::cout << ']';
    }
    std::cout << "}}\n";
}

int main(int argc, char** argv) {
    if (argc != 2) return 64;
    try {
        compare(*make_cases(0, true).ValueOrDie());
        compare(*make_cases(259, false).ValueOrDie());
        for (int64_t rows : {4096, 65536}) {
            auto file = open_first(argv[1], rows).ValueOrDie();
            auto nulls = make_cases(rows, true).ValueOrDie();
            measure("nyc_tlc", *file);
            measure("offset_and_nulls", *nulls);
        }
    } catch (const std::exception& problem) {
        std::cerr << problem.what() << '\n';
        return 65;
    }
    return 0;
}
