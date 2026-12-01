#include "bridge.h"
#include "stream.h"

#include <arrow/builder.h>
#include <arrow/c/bridge.h>
#include <arrow/record_batch.h>

#include <array>
#include <cstring>
#include <iostream>
#include <memory>
#include <optional>
#include <vector>

class Reader : public arrow::RecordBatchReader {
 public:
    std::shared_ptr<arrow::Schema> type =
        arrow::schema({arrow::field("PULocationID", arrow::int32())});
    std::vector<std::shared_ptr<arrow::RecordBatch>> batches;
    int fail_at = -1;
    bool fail_close = false;
    int reads = 0;
    int closes = 0;

    std::shared_ptr<arrow::Schema> schema() const override { return type; }

    arrow::Status ReadNext(std::shared_ptr<arrow::RecordBatch>* batch) override {
        const int index = reads++;
        if (index == fail_at) return arrow::Status::IOError("fixture decoder failure");
        *batch = size_t(index) < batches.size() ? batches[size_t(index)] : nullptr;
        return arrow::Status::OK();
    }

    arrow::Status Close() override {
        ++closes;
        return fail_close ? arrow::Status::IOError("fixture close failure") : arrow::Status::OK();
    }
};

static void ensure(bool condition, const char* problem) {
    if (!condition) throw std::runtime_error(problem);
}

static int32_t close_reader(void* reader) {
    return static_cast<Reader*>(reader)->Close().ok() ? 0 : -1;
}

static std::shared_ptr<Reader> setup() {
    auto reader = std::make_shared<Reader>();
    const auto push = [&](std::initializer_list<std::optional<int32_t>> values, int64_t offset) {
        arrow::Int32Builder builder;
        for (const auto& value : values) {
            const auto appended = value ? builder.Append(*value) : builder.AppendNull();
            ensure(appended.ok(), "build fixture");
        }
        const auto array = builder.Finish().ValueOrDie()->Slice(offset);
        reader->batches.push_back(arrow::RecordBatch::Make(reader->type, array->length(), {array}));
    };
    push({265, 8, 1, std::nullopt, 264}, 2);
    push({}, 0);
    push({1, 5}, 0);
    return reader;
}

static uint64_t count(const mz_parquet_source& source, size_t bank, size_t zone) {
    uint64_t result;
    std::memcpy(&result, source.counts[bank] + 8 * zone, 8);
    return result;
}

struct Expected {
    int code;
    int reads;
    int closes;
    int bank;
    uint64_t rows;
    size_t reported_bytes = MZ_SUMMARY_BYTES;
};

static void observe(const std::shared_ptr<Reader>& reader, uint64_t declared, Expected expected) {
    ArrowArrayStream stream{};
    ensure(arrow::ExportRecordBatchReader(reader, &stream).ok(), "export fixture");
    mz_parquet_source source{};
    source.stream = &stream;
    source.reader = reader.get();
    source.close_reader = close_reader;
    mz_parquet_source* context = &source;
    std::array<uint8_t, MZ_SUMMARY_BYTES> summary{};
    summary.fill(129);
    const auto result = parquet_consume_stream(reinterpret_cast<const uint8_t*>(&context), sizeof(context),
                                                declared, summary.data(), expected.reported_bytes);
    const bool consumed = stream.release == nullptr;
    if (!consumed) stream.release(&stream);
    ensure(result == expected.code, "unexpected graph status");
    ensure(reader->reads == expected.reads && reader->closes == expected.closes, "resource called incorrectly");
    ensure(consumed == (expected.closes == 1), "stream ownership not closed exactly on transfer");
    if (expected.reported_bytes != MZ_SUMMARY_BYTES) {
        for (const auto value : summary) ensure(value == 129, "rejection wrote short report");
        return;
    }
    uint64_t rows;
    std::memcpy(&rows, summary.data(), 8);
    ensure(rows == expected.rows && summary[8] == expected.bank, "incorrect progress or bank");
    if (expected.code == 0) {
        ensure(count(source, summary[8], 0) == 1 && count(source, summary[8], 1) == 2 &&
               count(source, summary[8], 5) == 1 && count(source, summary[8], 264) == 1 &&
               count(source, summary[8], 265) == 0, "fixture summary mismatch");
    }
    if (expected.code == MZ_READING_FAILED) {
        ensure(std::string_view(source.error).find("fixture decoder failure") != std::string_view::npos,
               "could not retain the provider's diagnostic before release");
    }
}

int main() {
    try {
        observe(setup(), 5, {0, 4, 1, 1, 5});
        observe(setup(), 4, {MZ_ROWS_INCONSISTENT, 3, 1, 0, 3});
        observe(setup(), 6, {MZ_ROWS_INCONSISTENT, 4, 1, 1, 5});
        auto read = setup();
        read->fail_at = 2;
        observe(read, 5, {MZ_READING_FAILED, 3, 1, 0, 3});
        auto close = setup();
        close->fail_close = true;
        observe(close, 5, {MZ_CLOSE_FAILED, 4, 1, 1, 5});
        auto bad_schema = setup();
        bad_schema->type = arrow::schema({arrow::field("PULocationID", arrow::int64())});
        observe(bad_schema, 5, {MZ_SCHEMA_INVALID, 0, 1, 0, 0});
        observe(setup(), 5, {MZ_OUTPUT_INVALID, 0, 0, 0, 0, 8});
        std::cout << "{\"stream_checks\":7}\n";
    } catch (const std::exception& problem) {
        std::cerr << problem.what() << '\n';
        return 65;
    }
    return 0;
}
