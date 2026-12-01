#pragma once

#include "bridge.h"
#include "stream.h"

#include <arrow/c/bridge.h>
#include <arrow/record_batch.h>

#include <array>
#include <cstring>

inline int32_t close_arrow_reader(void* context) noexcept {
    try {
        auto* reader = static_cast<arrow::RecordBatchReader*>(context);
        return reader->Close().ok() ? 0 : -1;
    } catch (...) {
        return -1;
    }
}

inline arrow::Result<Counts> consume_graph(std::shared_ptr<arrow::RecordBatchReader> reader,
                                           uint64_t expected) {
    ArrowArrayStream stream{};
    ARROW_RETURN_NOT_OK(arrow::ExportRecordBatchReader(reader, &stream));
    mz_parquet_source source{};
    source.stream = &stream;
    source.reader = reader.get();
    source.close_reader = close_arrow_reader;
    mz_parquet_source* context = &source;
    std::array<uint8_t, MZ_SUMMARY_BYTES> summary{};
    const auto result = parquet_consume_stream(reinterpret_cast<const uint8_t*>(&context),
                                                sizeof(context), expected, summary.data(), summary.size());
    if (stream.release != nullptr) {
        stream.release(&stream);
        return arrow::Status::Invalid("graph left the Arrow stream open");
    }
    uint64_t rows;
    std::memcpy(&rows, summary.data(), sizeof(rows));
    switch (result) {
        case 0: {
            const auto bank = summary[8];
            if (bank > 1 || rows != expected) return arrow::Status::Invalid("inconsistent graph summary");
            Counts counts;
            std::memcpy(counts.data(), source.counts[bank], counts.size());
            return counts;
        }
        case MZ_SCHEMA_INVALID:
            return arrow::Status::Invalid("graph rejected stream schema");
        case MZ_READING_FAILED:
            return arrow::Status::IOError("projected read after ", rows, " rows: ", source.error);
        case MZ_ZONE_FAILED:
            return arrow::Status::Invalid("PULocationID outside 1–265 at row ", rows);
        case MZ_COUNT_OVERFLOW:
            return arrow::Status::Invalid("pickup count exceeds 64 bits");
        case MZ_ROWS_INCONSISTENT:
            return arrow::Status::Invalid("projected row count differs from metadata");
        case MZ_CLOSE_FAILED:
            return arrow::Status::IOError("graph rejected failed Arrow reader close");
        default:
            return arrow::Status::Invalid("inconsistent borrowed array or count ranges");
    }
}
