#include <simdutf.h>

#include <cstdio>
#include <filesystem>
#include <string>
#include <vector>

namespace {
constexpr size_t window = 4 * 1024 * 1024;
constexpr size_t limit = 128 * 1024 * 1024;

size_t whole_prefix(const char *bytes, size_t length) {
  for (size_t examined = 1; examined <= 3 && examined <= length; ++examined) {
    const auto byte = static_cast<unsigned char>(bytes[length - examined]);
    if (byte >= 0x80 && byte <= 0xbf) {
      continue;
    }
    const size_t width = byte >= 0xf0 && byte <= 0xf4 ? 4 :
                         byte >= 0xe0 && byte <= 0xef ? 3 :
                         byte >= 0xc2 && byte <= 0xdf ? 2 : 1;
    return width > examined ? length - examined : length;
  }
  return length;
}

int inspect(const char *name, std::string &report) {
  std::error_code issue;
  if (!std::filesystem::is_regular_file(name, issue) || issue) {
    return 74;
  }
  const auto size = std::filesystem::file_size(name, issue);
  if (issue) {
    return 74;
  }
  if (size > limit) {
    return 65;
  }
  std::vector<char> bytes(window);
  auto *file = std::fopen(name, "rb");
  if (!file) {
    return 74;
  }
  size_t pending = 0, consumed = 0, received = 0, points = 0, units = 0;
  int status = 0;
  while (true) {
    const size_t added = std::fread(bytes.data() + pending, 1, window - pending, file);
    const size_t used = pending + added;
    received += added;
    if (std::ferror(file) || received > limit) {
      status = received > limit ? 65 : 74;
      break;
    }
    const bool end = std::feof(file);
    const size_t length = end ? used : whole_prefix(bytes.data(), used);
    const auto valid = simdutf::validate_utf8_with_errors(bytes.data(), length);
    if (valid.error != simdutf::error_code::SUCCESS) {
      report = "-1\n-1\n" + std::to_string(consumed + valid.count) + "\n";
      break;
    }
    points += simdutf::count_utf8(bytes.data(), length);
    units += simdutf::utf16_length_from_utf8(bytes.data(), length);
    consumed += length;
    if (end) {
      report = std::to_string(points) + "\n" + std::to_string(units) + "\n-1\n";
      break;
    }
    pending = used - length;
    for (size_t index = 0; index < pending; ++index) {
      bytes[index] = bytes[length + index];
    }
  }
  std::fclose(file);
  return status;
}
} // namespace

int main(int argc, char **argv) {
  if (argc != 3) {
    return 64;
  }
  std::string report;
  const int status = inspect(argv[1], report);
  if (status) {
    return status;
  }
  auto *output = std::fopen(argv[2], "wb");
  if (!output) {
    return 74;
  }
  const auto written = std::fwrite(report.data(), 1, report.size(), output);
  const int failure = std::fclose(output);
  return failure || written != report.size() ? 74 : 0;
}
