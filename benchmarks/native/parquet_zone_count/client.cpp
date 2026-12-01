#include "file_report.h"
#include "../arrow_borrowed_window/arrow_window.h"
#include "zones.h"
#include "zones_layout.h"

#include <arrow/io/file.h>
#include <arrow/record_batch.h>
#include <parquet/arrow/reader.h>
#include <parquet/arrow/schema.h>
#include <parquet/file_reader.h>

#include <array>
#include <cerrno>
#include <charconv>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <numeric>
#include <string_view>
#include <system_error>
#include <vector>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

using Counts = std::array<uint8_t, MZ_COUNTER_BYTES>;

static uint64_t get_count(const Counts& counts, size_t zone) {
    uint64_t count;
    std::memcpy(&count, counts.data() + 8 * zone, 8);
    return count;
}

// Same initial state, format, row policy and error behavior as the SPG transition.
static int reference_batch(const arrow::Int32Array& array, const Counts& current, Counts& next) {
    std::array<uint64_t, MZ_MAX_ZONE + 1> pending{};
    std::memcpy(pending.data(), current.data(), current.size());
    for (int64_t row = 0; row < array.length(); ++row) {
        int32_t zone = 0;
        if (array.IsValid(row)) {
            zone = array.Value(row);
            if (zone < 1 || zone > MZ_MAX_ZONE) return int(row + 1);
        }
        auto& counter = pending[size_t(zone)];
        if (counter == UINT64_MAX) return -2;
        ++counter;
    }
    std::memcpy(next.data(), pending.data(), next.size());
    return 0;
}

static arrow::Result<Counts> scan(const std::shared_ptr<arrow::io::ReadableFile>& source,
                                 int64_t batch_rows, bool control) {
    parquet::ReaderProperties options;
    options.set_page_checksum_verification(true);
    parquet::arrow::FileReaderBuilder builder;
    ARROW_RETURN_NOT_OK(builder.Open(source, options));
    ARROW_ASSIGN_OR_RAISE(auto file, builder.Build());
    const auto& fields = file->manifest().schema_fields;
    int column = -1;
    for (const auto& field : fields) {
        if (field.field->name() == "PULocationID") {
            if (column >= 0 || !field.is_leaf() || field.field->type()->id() != arrow::Type::INT32) {
                return arrow::Status::Invalid("expected one top-level int32 PULocationID");
            }
            column = field.column_index;
        }
    }
    if (column < 0) return arrow::Status::Invalid("expected a PULocationID column");
    const auto metadata = file->parquet_reader()->metadata();
    const auto expected = metadata->num_rows();
    if (expected < 0) return arrow::Status::Invalid("negative metadata row count");
    file->set_batch_size(batch_rows);
    std::vector<int> groups(metadata->num_row_groups());
    std::iota(groups.begin(), groups.end(), 0);
    ARROW_ASSIGN_OR_RAISE(auto reader, file->GetRecordBatchReader(groups, {column}));

    std::array<Counts, 2> counts{};
    size_t bank = 0;
    int64_t completed = 0;
    while (true) {
        std::shared_ptr<arrow::RecordBatch> batch;
        const auto status = reader->ReadNext(&batch);
        if (!status.ok()) return status.WithMessage("projected read after ", completed, " rows: ", status.message());
        if (!batch) break;
        if (batch->num_columns() != 1 || batch->column(0)->type_id() != arrow::Type::INT32) {
            return arrow::Status::Invalid("wrong projected type");
        }
        const auto& array = static_cast<const arrow::Int32Array&>(*batch->column(0));
        if (array.length() < 0 || array.length() > expected - completed || array.length() > batch_rows ||
            array.length() != batch->num_rows()) {
            return arrow::Status::Invalid("inconsistent projected row count");
        }
        const Window view = get_window(array, MZ_MAX_BATCH);
        auto& next = counts[1 - bank];
        const auto& previous = counts[bank];
        const int result = control ? reference_batch(array, previous, next) :
            parquet_count_zone_batch(view.values, view.value_bytes, view.validity, view.bitmap_bytes,
                                     view.rows, view.origin, previous.data(), previous.size(),
                                     next.data(), next.size());
        if (result > 0) return arrow::Status::Invalid("PULocationID outside 1–265 at row ", completed + result);
        if (result == -2) return arrow::Status::Invalid("pickup count exceeds 64 bits");
        if (result != 0) return arrow::Status::Invalid("inconsistent borrowed array or count ranges");
        completed += array.length();
        bank = 1 - bank;
    }
    if (completed != expected) return arrow::Status::Invalid("projected row count differs from metadata");
    ARROW_RETURN_NOT_OK(reader->Close());
    return counts[bank];
}

static std::string format(const Counts& counts) {
    std::string csv = "location_id,trips\n";
    for (size_t zone = 1; zone <= MZ_MAX_ZONE; ++zone) {
        const uint64_t count = get_count(counts, zone);
        if (count != 0) csv += std::to_string(zone) + ',' + std::to_string(count) + '\n';
    }
    const uint64_t nulls = get_count(counts, 0);
    if (nulls != 0) csv += "NULL," + std::to_string(nulls) + '\n';
    return csv;
}

int main(int argc, char** argv) {
    bool control = false;
    int64_t batch_rows = MZ_MAX_BATCH;
    int position = 1;
    if (position < argc && std::string_view(argv[position]) == "--reference") {
        control = true;
        ++position;
    }
    if (position + 1 < argc && std::string_view(argv[position]) == "--batch-size") {
        const std::string_view size(argv[position + 1]);
        const auto result = std::from_chars(size.begin(), size.end(), batch_rows);
        if (result.ec != std::errc{} || result.ptr != size.end() || batch_rows < 1 || batch_rows > MZ_MAX_BATCH) {
            std::cerr << "batch size must be 1–" << MZ_MAX_BATCH << '\n';
            return 64;
        }
        position += 2;
    }
    if (argc - position != 2) {
        std::cerr << "usage: parquet-zone-count [--reference] [--batch-size N] INPUT OUTPUT\n";
        return 64;
    }
    const int input = open(argv[position], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (input < 0) {
        std::cerr << "cannot open input\n";
        return 65;
    }
    struct stat info{};
    if (fstat(input, &info) < 0 || !S_ISREG(info.st_mode)) {
        (void)close(input);
        std::cerr << "input must be a regular file\n";
        return 65;
    }
    auto file = arrow::io::ReadableFile::Open(input);
    if (!file.ok()) {
        std::cerr << file.status() << '\n';
        return 65;
    }
    Counts result;
    try {
        auto counts = scan(*file, batch_rows, control);
        if (!counts.ok()) {
            std::cerr << counts.status() << '\n';
            return 65;
        }
        const auto closed = (*file)->Close();
        if (!closed.ok()) {
            std::cerr << closed << '\n';
            return 65;
        }
        result = *counts;
    } catch (const std::exception& err) {
        std::cerr << err.what() << '\n';
        return 65;
    }
    try {
        publish(argv[position + 1], info, format(result));
    } catch (const std::exception& err) {
        std::cerr << err.what() << '\n';
        return 74;
    }
    return 0;
}
