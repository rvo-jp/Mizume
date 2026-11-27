#include <array>
#include <bit>
#include <cstdint>
#include <exception>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

#include <arrow/config.h>
#include <parquet/column_reader.h>
#include <parquet/file_reader.h>
#include <parquet/metadata.h>
#include <parquet/page_index.h>
#include <parquet/statistics.h>
#include <parquet/types.h>

namespace {

void bytes(std::string_view value) {
    std::cout << std::hex << std::setfill('0');
    for (unsigned char byte : value) {
        std::cout << std::setw(2) << static_cast<unsigned>(byte);
    }
    std::cout << std::dec;
}

template <typename T>
void row(T value) {
    auto raw = std::bit_cast<std::array<char, sizeof(T)>>(value);
    std::cout << "row ";
    bytes(std::string_view(raw.data(), raw.size()));
    std::cout << '\n';
}

void bounds(std::string_view label, std::string_view lower, std::string_view upper) {
    std::cout << label << ' ';
    bytes(lower);
    std::cout << ' ';
    bytes(upper);
    std::cout << '\n';
}

template <class Reader, typename Value>
void read_rows(parquet::RowGroupReader& group, int64_t rows) {
    auto column = group.Column(0);
    auto& reader = dynamic_cast<Reader&>(*column);
    int64_t read = 0;
    while (read < rows) {
        int16_t definition = 0;
        int64_t present = 0;
        Value value{};
        auto count = reader.ReadBatch(1, &definition, nullptr, &value, &present);
        if (count != 1 || present != 1) {
            throw std::runtime_error("expected a non-null value");
        }
        row(value);
        ++read;
    }
}

void observe(const char* file, bool rows) {
    static_assert(std::endian::native == std::endian::little);
    const auto reader = parquet::ParquetFileReader::OpenFile(file);
    const auto metadata = reader->metadata();
    if (metadata->num_columns() != 1 || metadata->num_row_groups() != 1) {
        throw std::runtime_error("expected one column and one row group");
    }
    const auto group = reader->RowGroup(0);
    const auto column = group->metadata()->ColumnChunk(0);
    if (rows) {
        switch (column->type()) {
        case parquet::Type::INT96:
            read_rows<parquet::Int96Reader, parquet::Int96>(*group, group->metadata()->num_rows());
            break;
        case parquet::Type::DOUBLE:
            read_rows<parquet::DoubleReader, double>(*group, group->metadata()->num_rows());
            break;
        default:
            throw std::runtime_error("expected INT96 or DOUBLE");
        }
        return;
    }
    const auto order = metadata->schema()->Column(0)->column_order().get_order();
    const char* name = "UNKNOWN";
    switch (order) {
    case parquet::ColumnOrder::UNDEFINED:
        name = "UNDEFINED";
        break;
    case parquet::ColumnOrder::TYPE_DEFINED_ORDER:
        name = "TYPE_DEFINED_ORDER";
        break;
    default:
        break;
    }
    std::cout << "version " << arrow::GetBuildInfo().version_string << '\n';
    std::cout << "order " << name << '\n';
    const auto statistics = column->statistics();
    if (statistics && statistics->HasMinMax()) {
        bounds("group", statistics->EncodeMin(), statistics->EncodeMax());
    }
    const auto index = reader->GetPageIndexReader()->RowGroup(0);
    if (index) {
        const auto pages = index->GetColumnIndex(0);
        if (pages) {
            for (size_t i = 0; i < pages->null_pages().size(); ++i) {
                if (!pages->null_pages()[i]) {
                    bounds("page", pages->encoded_min_values().at(i),
                           pages->encoded_max_values().at(i));
                }
            }
        }
    }
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 3) {
        return 2;
    }
    const std::string_view mode(argv[1]);
    if (mode != "rows" && mode != "metadata") {
        return 2;
    }
    try {
        observe(argv[2], mode == "rows");
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
