#include "mizume_sha256.h"

#include <algorithm>
#include <array>
#include <chrono>
#include <cstdint>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <iterator>
#include <vector>

static void show(const uint8_t *result) {
    for (unsigned i = 0; i < 32; ++i) {
        std::cout << std::hex << std::setw(2) << std::setfill('0') << unsigned(result[i]);
    }
    std::cout << std::dec << '\n';
}

static int check() {
    constexpr uint8_t sentinel = 0xa7;
    const std::array<size_t, 13> sizes{0, 1, 55, 56, 63, 64, 65, 127, 128, 129, 32767, 32768, 32769};
    for (const size_t count : sizes) {
        for (const size_t offset : {size_t(0), size_t(5), size_t(21)}) {
            std::vector<uint8_t> storage(count + 96, sentinel);
            auto *input = storage.data() + 5;
            auto *output = storage.data() + offset;
            for (size_t i = 0; i < count; ++i) {
                input[i] = uint8_t((i * 87 + 53) % 256);
            }
            const auto before = storage;
            if (mizume_sha256_buffer(count ? input : nullptr, count, output, 33) != 0) {
                return 1;
            }
            if (!std::equal(storage.begin(), storage.begin() + offset, before.begin())
                || !std::equal(storage.begin() + offset + 32, storage.end(), before.begin() + offset + 32)) {
                return 2;
            }
            show(output);
        }
    }

    std::array<uint8_t, 33> short_output{};
    short_output.fill(sentinel);
    if (mizume_sha256_buffer(nullptr, 0, nullptr, 0) != 65
        || mizume_sha256_buffer(nullptr, 0, short_output.data() + 1, 31) != 65
        || !std::all_of(short_output.begin(), short_output.end(), [=](uint8_t b) { return b == sentinel; })) {
        return 3;
    }
    return 0;
}

static int file(const char *filename) {
    std::ifstream stream(filename, std::ios::binary);
    if (!stream) {
        return 4;
    }
    const std::vector<uint8_t> input{std::istreambuf_iterator<char>(stream), {}};
    std::array<uint8_t, 32> result{};
    const auto wall_start = std::chrono::steady_clock::now();
    const std::clock_t cpu_start = std::clock();
    const int status = mizume_sha256_buffer(input.data(), input.size(), result.data(), result.size());
    const std::clock_t cpu_end = std::clock();
    const auto wall_end = std::chrono::steady_clock::now();
    if (status != 0) {
        return 5;
    }
    show(result.data());
    const auto wall_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(wall_end - wall_start).count();
    std::cout << (double(cpu_end - cpu_start) / CLOCKS_PER_SEC) << " " << wall_ns << '\n';
    return 0;
}

int main(int argc, char **argv) {
    return argc == 1 ? check() : argc == 2 ? file(argv[1]) : 64;
}
