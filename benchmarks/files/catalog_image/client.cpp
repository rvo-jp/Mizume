#include "catalog.h"

#include <algorithm>
#include <chrono>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#ifdef COMPARE_SQLITE
#include <memory>
#include <optional>
#include <sqlite3.h>
#endif

namespace {
using Bytes = std::string_view;
using Clock = std::chrono::steady_clock;
constexpr size_t missing = std::numeric_limits<size_t>::max();
constexpr size_t invalid = missing - 1;
constexpr size_t max_image = 8 * 1024 * 1024;
constexpr size_t max_keys = 65536;
constexpr size_t max_key = 1024;
constexpr int repeats = 16;
constexpr int trials = 7;

std::string read_file(const std::string& path) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    const auto size = file.tellg();
    if (size < 0 || size > std::streamoff(max_image)) throw std::runtime_error("invalid image size for " + path);
    std::string bytes(size_t(size), '\0');
    file.seekg(0);
    if (!file.read(bytes.data(), size) || file.peek() != EOF) {
        throw std::runtime_error("could not read fixed-size image " + path);
    }
    return bytes;
}

const uint8_t* data(Bytes bytes) {
    return reinterpret_cast<const uint8_t*>(bytes.data());
}

size_t little_u32(Bytes bytes, size_t at) {
    return size_t(data(bytes)[at]) | size_t(data(bytes)[at + 1]) << 8
           | size_t(data(bytes)[at + 2]) << 16 | size_t(data(bytes)[at + 3]) << 24;
}

size_t table_end(size_t rows) {
    return 16 + 8 * rows;
}

size_t row_count(Bytes bytes) {
    if (bytes.size() < 16 || bytes.size() > max_image || bytes.substr(0, 4) != "MZC1") return invalid;
    const size_t count = little_u32(bytes, 4);
    const size_t end = table_end(count);
    if (count > max_keys || end > bytes.size() || little_u32(bytes, 8) != end
        || little_u32(bytes, end - 8) != bytes.size()
        || little_u32(bytes, end - 4) != bytes.size()) return invalid;
    return count;
}

struct Row {
    size_t key;
    size_t name;
    size_t end;
};

Row row_at(Bytes bytes, size_t row) {
    const size_t entry = 8 + row * 8;
    return {little_u32(bytes, entry), little_u32(bytes, entry + 4), little_u32(bytes, entry + 8)};
}

bool valid_row(Bytes bytes, size_t count, Row row) {
    return row.key >= table_end(count) && row.key < row.name && row.name <= row.end
           && row.end <= bytes.size() && row.name - row.key <= max_key;
}

Bytes key_at(Bytes bytes, Row row) {
    return bytes.substr(row.key, row.name - row.key);
}

bool cpp_validate(Bytes bytes) {
    const size_t count = row_count(bytes);
    if (count == invalid) return false;
    Bytes previous;
    for (size_t i = 0; i < count; ++i) {
        const Row row = row_at(bytes, i);
        if (!valid_row(bytes, count, row)) return false;
        const Bytes key = key_at(bytes, row);
        if (i > 0 && !(previous < key)) return false;
        previous = key;
    }
    return true;
}

size_t cpp_lookup(Bytes bytes, Bytes key) {
    const size_t count = row_count(bytes);
    if (count == invalid || key.empty() || key.size() > max_key) return invalid;
    size_t begin = 0;
    size_t end = count;
    while (begin < end) {
        const size_t mid = (begin + end) / 2;
        const Row row = row_at(bytes, mid);
        if (!valid_row(bytes, count, row)) return invalid;
        const int order = key.compare(key_at(bytes, row));
        if (order == 0) return (row.name << 32) | (row.end - row.name);
        if (order < 0) end = mid;
        else begin = mid + 1;
    }
    return missing;
}

bool mizume_validate(Bytes bytes) {
    return catalog_validate(data(bytes), bytes.size()) == 1;
}

size_t mizume_lookup(Bytes bytes, Bytes key) {
    return catalog_lookup(data(bytes), bytes.size(), data(key), key.size());
}

int hex_digit(char value) {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    throw std::runtime_error("unsupported fixture digit");
}

std::string unhex(Bytes value) {
    if (value.size() % 2 != 0) throw std::runtime_error("incomplete fixture byte");
    std::string decoded;
    decoded.reserve(value.size() / 2);
    for (size_t i = 0; i < value.size(); i += 2) {
        decoded.push_back(char(16 * hex_digit(value[i]) + hex_digit(value[i + 1])));
    }
    return decoded;
}

struct Expected {
    bool present;
    std::string name;
};

Expected expected(Bytes value) {
    return value == "-" ? Expected{false, {}} : Expected{true, unhex(value)};
}

struct Case {
    std::string key;
    Expected previous;
    Expected next;
};

std::vector<Case> read_cases(const std::string& filename) {
    std::ifstream file(filename);
    if (!file) throw std::runtime_error("cannot open " + filename);
    std::vector<Case> cases;
    for (std::string row; std::getline(file, row);) {
        const size_t first = row.find('\t');
        const size_t second = row.find('\t', first + 1);
        if (first == std::string::npos || second == std::string::npos) {
            throw std::runtime_error("invalid expected row");
        }
        const Bytes view(row);
        cases.push_back({unhex(view.substr(0, first)),
                         expected(view.substr(first + 1, second - first - 1)),
                         expected(view.substr(second + 1))});
    }
    if (cases.empty()) throw std::runtime_error("empty expected results");
    return cases;
}

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

bool matches(Bytes image, size_t packed, const Expected& expected) {
    if (!expected.present) return packed == missing;
    if (packed == invalid || packed == missing) return false;
    const size_t start = packed >> 32;
    const size_t len = packed & UINT32_MAX;
    return start <= image.size() && len <= image.size() - start && image.substr(start, len) == expected.name;
}

void check(Bytes image, const Case& item, const Expected& target) {
    const size_t observed = mizume_lookup(image, item.key);
    const size_t reference = cpp_lookup(image, item.key);
    if (observed != reference || !matches(image, observed, target)) {
        throw std::runtime_error("wrong result for " + item.key);
    }
}

template <bool (*Validate)(Bytes)>
double measure_validation(Bytes previous, Bytes next) {
    const auto start = Clock::now();
    // Keep the compiler from hoisting repeated calls on unchanged inputs.
    bool (*volatile validate)(Bytes) = Validate;
    size_t valid = 0;
    for (int i = 0; i < repeats; ++i) valid += size_t(validate(previous)) + size_t(validate(next));
    const auto elapsed = Clock::now() - start;
    require(valid == 2 * repeats, "validation result changed");
    return std::chrono::duration<double, std::nano>(elapsed).count() / (2 * repeats);
}

struct Measurement {
    double ns;
    size_t checksum;
};

template <size_t (*Lookup)(Bytes, Bytes)>
Measurement measure_lookup(Bytes previous, Bytes next, const std::vector<Case>& cases, int rounds) {
    size_t (*volatile lookup)(Bytes, Bytes) = Lookup;
    size_t checksum = 0;
    const auto start = Clock::now();
    for (int i = 0; i < rounds; ++i) {
        for (const auto& item : cases) {
            checksum = (checksum ^ lookup(previous, item.key)) * size_t(1099511628211);
            checksum = (checksum ^ lookup(next, item.key)) * size_t(1099511628211);
        }
    }
    const auto elapsed = Clock::now() - start;
    return {std::chrono::duration<double, std::nano>(elapsed).count() / (2 * rounds * cases.size()), checksum};
}

void controls(Bytes image, Bytes query) {
    for (size_t i = 0; i < 16; ++i) {
        const Bytes truncated = image.substr(0, i);
        require(!mizume_validate(truncated) && !cpp_validate(truncated), "accepted short header");
        require(mizume_lookup(truncated, query) == invalid && cpp_lookup(truncated, query) == invalid,
                "looked up short header");
    }
    const Bytes truncated = image.substr(0, image.size() - 1);
    require(!mizume_validate(truncated) && !cpp_validate(truncated), "accepted missing final byte");
    require(mizume_lookup(truncated, query) == invalid && cpp_lookup(truncated, query) == invalid,
            "looked up truncated image");
    auto pivot = std::string(image);
    const size_t name_offset = 12 + 8 * (row_count(pivot) / 2);
    pivot.replace(name_offset, 4, 4, '\0');
    require(!mizume_validate(pivot) && !cpp_validate(pivot), "accepted out-of-row offset");
    require(mizume_lookup(pivot, query) == invalid && cpp_lookup(pivot, query) == invalid,
            "looked up invalid pivot");
    require(mizume_lookup(image, "") == invalid && cpp_lookup(image, "") == invalid,
            "looked up empty key");
    const std::string too_long(max_key + 1, 'a');
    require(mizume_lookup(image, too_long) == invalid && cpp_lookup(image, too_long) == invalid,
            "looked up over-limit key");
}

#ifdef COMPARE_SQLITE
#include "sqlite_comparison.h"
#endif

} // namespace

int main(int argc, char** argv) try {
    if (argc != 4) throw std::runtime_error("usage: catalog-client OLD NEW EXPECTED");
    const std::string previous = read_file(argv[1]);
    const std::string next = read_file(argv[2]);
    const auto cases = read_cases(argv[3]);
    require(mizume_validate(previous) && cpp_validate(previous), "old catalog invalid");
    require(mizume_validate(next) && cpp_validate(next), "new catalog invalid");
    controls(previous, cases.front().key);
    controls(next, cases.back().key);
    for (const auto& item : cases) {
        check(previous, item, item.previous);
        check(next, item, item.next);
    }
#ifdef COMPARE_SQLITE
    sqlite_comparison(previous, next, cases);
#else
    const auto native_warm = measure_lookup<mizume_lookup>(previous, next, cases, 2);
    const auto cpp_warm = measure_lookup<cpp_lookup>(previous, next, cases, 2);
    require(native_warm.checksum == cpp_warm.checksum, "warm results differ");
    std::cout << std::fixed << std::setprecision(3)
              << "{\"cases\":" << cases.size() << ",\"checks\":" << cases.size() * 2
              << ",\"queries_per_trial\":" << repeats * cases.size() * 2
              << ",\"samples\":[\n";
    for (int i = 0; i < trials; ++i) {
        double native_valid, cpp_valid;
        Measurement native_time, cpp_time;
        if (i % 2 == 0) {
            native_valid = measure_validation<mizume_validate>(previous, next);
            cpp_valid = measure_validation<cpp_validate>(previous, next);
            native_time = measure_lookup<mizume_lookup>(previous, next, cases, repeats);
            cpp_time = measure_lookup<cpp_lookup>(previous, next, cases, repeats);
        } else {
            cpp_valid = measure_validation<cpp_validate>(previous, next);
            native_valid = measure_validation<mizume_validate>(previous, next);
            cpp_time = measure_lookup<cpp_lookup>(previous, next, cases, repeats);
            native_time = measure_lookup<mizume_lookup>(previous, next, cases, repeats);
        }
        require(native_time.checksum == cpp_time.checksum, "repeated results differ");
        if (i != 0) std::cout << ",\n";
        std::cout << "{\"mizume_validation_ns\":" << native_valid
                  << ",\"cpp_validation_ns\":" << cpp_valid << ",\"mizume_lookup_ns\":" << native_time.ns
                  << ",\"cpp_lookup_ns\":" << cpp_time.ns << ",\"checksum\":\""
                  << native_time.checksum << "\"}";
    }
    std::cout << "\n]}\n";
#endif
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
