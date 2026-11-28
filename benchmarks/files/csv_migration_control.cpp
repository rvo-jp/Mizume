#include "csv.hpp"
#include <iostream>
#include <string_view>

int main(int argc, char **argv) {
    if (argc != 3 && argc != 4)
        return 64;
    std::ios_base::sync_with_stdio(false);
    csv::CSVFormat format;
    format.delimiter(argv[1][0]).no_header().variable_columns(csv::VariableColumnPolicy::KEEP);
    auto reader = argc == 4 ? csv::CSVReader(argv[3], format) : csv::CSVReader(std::cin, format);
    if (std::string_view(argv[2]) == "write") {
        csv::DelimWriter<std::ostream, ';', '"'> writer(std::cout, false);
        writer.set_auto_flush(false);
        for (auto &record : reader)
            writer << record;
        writer.flush();
    } else {
        for (auto &record : reader) {
            size_t fields = 0;
            for (auto field : record) {
                const auto value = field.get_sv();
                std::cout.write(value.data(), value.size());
                std::cout.put(static_cast<char>(++fields == record.size() ? 255 : 254));
            }
        }
    }
    std::cout.flush();
    return std::cout ? 0 : 74;
}
