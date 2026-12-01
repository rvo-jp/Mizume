#include "../arrow_borrowed_window/arrow_window.h"
#ifndef MZ_GRAPH_STREAM
#include "zones.h"
#endif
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

#ifdef MZ_GRAPH_STREAM
#include "../parquet_stream_scope/stream_host.h"
#endif

enum class Mode { Batches, Reference, Graph };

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
                                 int64_t batch_rows, Mode mode) {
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
#ifdef MZ_GRAPH_STREAM
    if (mode == Mode::Graph) return consume_graph(std::move(reader), uint64_t(expected));
#endif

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
        const int result = mode == Mode::Reference ? reference_batch(array, previous, next) :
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

static void failed_io(const char* action) {
    throw std::system_error(errno, std::generic_category(), action);
}

static void check_destination(const std::filesystem::path& output, const struct stat& source) {
    struct stat prior{};
    if (lstat(output.c_str(), &prior) < 0) {
        if (errno == ENOENT) return;
        failed_io("inspect destination");
    }
    if (!S_ISREG(prior.st_mode)) throw std::runtime_error("destination is not a regular file");
    if (prior.st_dev == source.st_dev && prior.st_ino == source.st_ino) {
        throw std::runtime_error("input and destination refer to the same file");
    }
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

static void publish(const std::filesystem::path& output, const struct stat& source, std::string_view csv) {
    check_destination(output, source);
    std::string temporary = (output.parent_path() / ".mizume-zones-XXXXXX").string();
    int file = mkstemp(temporary.data());
    if (file < 0) failed_io("create report in destination directory");
    try {
        while (!csv.empty()) {
            const ssize_t written = write(file, csv.data(), csv.size());
            if (written < 0 && errno == EINTR) continue;
            if (written < 0) failed_io("write report");
            if (written == 0) throw std::runtime_error("write report made no progress");
            csv.remove_prefix(size_t(written));
        }
        if (fsync(file) < 0) failed_io("sync report");
        const int closed = close(file);
        file = -1;
        if (closed < 0) failed_io("close report");
        check_destination(output, source);
        if (rename(temporary.c_str(), output.c_str()) < 0) failed_io("publish report");
    } catch (...) {
        if (file >= 0) (void)close(file);
        (void)unlink(temporary.c_str());
        throw;
    }
}

int main(int argc, char** argv) {
    Mode mode = Mode::Batches;
    int64_t batch_rows = MZ_MAX_BATCH;
    int position = 1;
    if (position < argc && std::string_view(argv[position]) == "--reference") {
        mode = Mode::Reference;
        ++position;
    }
#ifdef MZ_GRAPH_STREAM
    else if (position < argc && std::string_view(argv[position]) == "--graph-stream") {
        mode = Mode::Graph;
        ++position;
    }
#endif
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
        auto counts = scan(*file, batch_rows, mode);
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
