#include <iostream>
#include <parquet/file_reader.h>

int main(int argc, char** argv) {
    if (argc != 2) return 64;
    try {
        parquet::ReaderProperties properties;
        properties.set_footer_read_size(8);
        auto reader = parquet::ParquetFileReader::OpenFile(argv[1], false, properties);
        const auto metadata = reader->metadata();
        for (int index = 0; index < metadata->num_row_groups(); ++index) {
            auto group = metadata->RowGroup(index);
            std::cout << index << ',' << group->num_rows() << ',' << group->total_byte_size()
                      << ',' << group->total_compressed_size() << '\n';
        }
        reader->Close();
        return std::cout ? 0 : 74;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 65;
    }
}
