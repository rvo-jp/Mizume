#include "probe.h"
#include "c_header.h"

#include <arrow/c/bridge.h>
#include <arrow/io/file.h>
#include <arrow/record_batch.h>
#include <arrow/type.h>
#include <parquet/arrow/reader.h>
#include <parquet/file_reader.h>

#include <array>
#include <iostream>
#include <memory>
#include <numeric>
#include <utility>
#include <vector>

class ParquetStream : public arrow::RecordBatchReader {
 public:
    ParquetStream(std::unique_ptr<parquet::arrow::FileReader> file,
                  std::unique_ptr<arrow::RecordBatchReader> reader)
        : file_(std::move(file)), reader_(std::move(reader)) {}
    std::shared_ptr<arrow::Schema> schema() const override { return reader_->schema(); }
    arrow::Status ReadNext(std::shared_ptr<arrow::RecordBatch>* batch) override {
        return reader_->ReadNext(batch);
    }

 private:
    std::unique_ptr<parquet::arrow::FileReader> file_;
    std::unique_ptr<arrow::RecordBatchReader> reader_;
};

static arrow::Result<std::shared_ptr<ParquetStream>> open_taxi_batches(const char* filename) {
    ARROW_ASSIGN_OR_RAISE(auto input, arrow::io::ReadableFile::Open(filename));
    ARROW_ASSIGN_OR_RAISE(auto file, parquet::arrow::OpenFile(input, arrow::default_memory_pool()));
    std::shared_ptr<arrow::Schema> schema;
    ARROW_RETURN_NOT_OK(file->GetSchema(&schema));
    const int column = schema->GetFieldIndex("PULocationID");
    if (column < 0 || schema->field(column)->type()->id() != arrow::Type::INT32) {
        return arrow::Status::Invalid("expected the PULocationID int32 column");
    }
    const auto metadata = file->parquet_reader()->metadata();
    if (metadata->num_columns() != schema->num_fields()) {
        return arrow::Status::Invalid("expected a flat Parquet schema");
    }
    std::vector<int> groups(metadata->num_row_groups());
    std::iota(groups.begin(), groups.end(), 0);
    file->set_batch_size(4096);
    ARROW_ASSIGN_OR_RAISE(auto batches, file->GetRecordBatchReader(groups, {column}));
    return std::make_shared<ParquetStream>(std::move(file), std::move(batches));
}

static int execute(std::shared_ptr<ParquetStream> reader) {
    ArrowArrayStream stream{};
    std::weak_ptr<ParquetStream> lifetime = reader;
    const arrow::Status exported = arrow::ExportRecordBatchReader(std::move(reader), &stream);
    if (!exported.ok()) {
        std::cerr << exported << "\n";
        return 74;
    }
    mz_arrow_probe probe{};
    probe.stream = &stream;
    const mz_arrow_probe* context = &probe;
    std::array<uint8_t, 16> report{};
    const int status = analyze_arrow_pair(reinterpret_cast<const uint8_t*>(&context),
                                          sizeof(context), report.data(), report.size());
    const bool consumed = stream.release == nullptr && lifetime.expired();
    if (stream.release != nullptr) stream.release(&stream);
    if (!consumed) {
        std::cerr << "the consumer left the Parquet producer live\n";
        return 74;
    }
    if (status != 0) return status;
    auto word = [&report](int offset) {
        uint32_t value = 0;
        for (int position = 0; position != 4; ++position) {
            value |= uint32_t(report[offset + position]) << (8 * position);
        }
        return value;
    };
    std::cout << "{\"rows\":[" << word(0) << "," << word(8)
              << "],\"hashes\":[" << word(4) << "," << word(12) << "],\"events\":[";
    for (size_t i = 0; i < probe.event_count; ++i) {
        if (i != 0) std::cout << ",";
        std::cout << probe.events[i];
    }
    std::cout << "]}\n";
    return 0;
}

int main(int argc, char** argv) {
    if (argc != 2) return 64;
    auto reader = open_taxi_batches(argv[1]);
    if (!reader.ok()) {
        std::cerr << reader.status() << "\n";
        return 65;
    }
    return execute(std::move(*reader));
}
