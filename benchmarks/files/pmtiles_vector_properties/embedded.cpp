#include "ranges.h"
#include "attributes.h"

#include <array>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>

static std::vector<uint8_t> read_file(const char *name, std::size_t maximum) {
    std::ifstream input(name, std::ios::binary);
    std::vector<uint8_t> bytes(maximum + 1);
    input.read(reinterpret_cast<char *>(bytes.data()), bytes.size());
    if (!input.eof() || input.bad() || input.gcount() > static_cast<std::streamsize>(maximum)) {
        throw std::runtime_error("invalid fixture extent");
    }
    bytes.resize(static_cast<std::size_t>(input.gcount()));
    return bytes;
}

static uint64_t little_word(const uint8_t *bytes) {
    uint64_t value = 0;
    for (unsigned byte = 0; byte < 8; ++byte) {
        value |= uint64_t{bytes[byte]} << (8 * byte);
    }
    return value;
}

int main(int argc, char **argv) {
    if (argc != 7) {
        return 64;
    }
    try {
        auto directory = read_file(argv[1], 512 * 1024);
        std::array<uint8_t, 16> range{};
        const auto tile = tile_index(12, 1239, 1514);
        const auto status = pmtiles_directory_step(directory.data(), directory.size(),
            tile, std::stoull(argv[3]), std::stoull(argv[4]), range.data(), range.size());
        if (status != 0) {
            return status;
        }
        auto layer = std::string_view(argv[5]), key = std::string_view(argv[6]);
        auto expanded = read_file(argv[2], 2 * 1024 * 1024);
        std::vector<uint8_t> report(4 * 1024 * 1024);
        std::size_t length = report.size();
        const auto bytes = [](std::string_view text) {
            return reinterpret_cast<const uint8_t *>(text.data());
        };
        const int decoded = mizume_mvt_properties(expanded.data(), expanded.size(),
            bytes(layer), layer.size(), bytes(key), key.size(), bytes("any"), 3, report.data(), &length);
        if (decoded != 0) {
            return decoded;
        }
        std::cout << tile << '\t' << little_word(range.data()) << '\t'
                  << little_word(range.data() + 8) << '\n';
        std::cout.write(reinterpret_cast<char *>(report.data()), static_cast<std::streamsize>(length));
        return std::cout ? 0 : 74;
    } catch (const std::exception &) {
        return 65;
    }
}
