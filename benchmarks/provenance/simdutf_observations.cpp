#include "simdutf.h"

#include <algorithm>
#include <array>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <string>
#include <string_view>
#include <vector>

using simdutf::base64_options;
using simdutf::last_chunk_handling_options;

struct Mode {
  const char *name;
  base64_options alphabet;
  last_chunk_handling_options tail;
};

void write_hex(const std::vector<char> &bytes, size_t count) {
  if (count > bytes.size()) {
    std::exit(2);
  }
  for (size_t index = 0; index < count; ++index) {
    std::cout << std::hex << std::setw(2) << std::setfill('0')
              << static_cast<unsigned>(static_cast<unsigned char>(bytes[index]));
  }
  std::cout << std::dec;
}

template <typename Character>
void observe_base64(const char *test, const std::basic_string<Character> &input, Mode mode) {
  std::vector<char> output(input.size() + 64);
  const auto old = simdutf::base64_to_binary(input.data(), input.size(), output.data(),
                                           mode.alphabet, mode.tail);
  std::cout << "base64\t" << test << '\t' << sizeof(Character) << '\t' << mode.name << '\t'
            << unsigned(old.error) << '\t' << old.count << '\t';
  if (old.error == simdutf::error_code::SUCCESS) {
    write_hex(output, old.count);
  }
#if SIMDUTF_TEST_BASE64_DETAILS
  std::fill(output.begin(), output.end(), 0);
  const auto detailed = simdutf::base64_to_binary_details(
      input.data(), input.size(), output.data(), mode.alphabet, mode.tail);
  const auto projected = static_cast<simdutf::result>(detailed);
  std::cout << '\t' << unsigned(detailed.error) << '\t' << detailed.input_count
            << '\t' << detailed.output_count << '\t' << detailed.padding_error
            << '\t' << unsigned(projected.error) << '\t' << projected.count << '\t';
  write_hex(output, detailed.output_count);
#endif
  std::cout << '\n';
}

void observe_utf16(const char *test, const std::u16string &input, size_t capacity,
                   [[maybe_unused]] bool change_consumption) {
  std::vector<char> output(capacity + 16);
  const auto size = simdutf::convert_utf16_to_utf8_safe(
      input.data(), input.size(), output.data(), capacity);
  std::cout << "utf16\t" << test << '\t' << capacity << '\t' << size << '\t';
  write_hex(output, size);
#if SIMDUTF_TEST_UTF16_DETAILS
  std::fill(output.begin(), output.end(), 0);
  auto detailed = simdutf::convert_utf16_to_utf8_safe_with_details(
      input.data(), input.size(), output.data(), capacity);
  const auto projected = detailed.error == simdutf::error_code::SUCCESS ||
                                 detailed.error == simdutf::error_code::OUTPUT_BUFFER_TOO_SMALL
                             ? detailed.output_count
                             : 0;
  const char *reason = "other";
  if (detailed.error == simdutf::error_code::SUCCESS) {
    reason = "complete";
  } else if (detailed.error == simdutf::error_code::OUTPUT_BUFFER_TOO_SMALL) {
    reason = "capacity";
  } else if (detailed.error == simdutf::error_code::SURROGATE) {
    reason = "surrogate";
    if (change_consumption) {
      ++detailed.input_count;
    }
  }
  std::cout << '\t' << reason << '\t' << detailed.input_count << '\t'
            << detailed.output_count << '\t' << projected << '\t';
  write_hex(output, detailed.output_count);
#endif
  std::cout << '\n';
}

int main(int argc, char **argv) {
  const std::string_view selection = argc == 2 ? argv[1] : "";
  const bool fixtures_only = selection == "--utf16-fixtures";
  const bool change_consumption = selection == "--utf16-consumption-fault" && SIMDUTF_TEST_UTF16_DETAILS;
  if (argc != 1 && !fixtures_only && !change_consumption) {
    return 2;
  }
  struct Base64Fixture {
    const char *name;
    const char *input;
  };
  const std::array fixtures = {
      Base64Fixture{"empty", ""}, Base64Fixture{"short_unpadded", "YQ"},
      Base64Fixture{"short_padded", "YQ=="}, Base64Fixture{"nonzero_tail", "YR=="},
      Base64Fixture{"two_unpadded", "YWI"}, Base64Fixture{"two_padded", "YWI="},
      Base64Fixture{"full_group", "YWJj"}, Base64Fixture{"stream_spaced", " QWJy YQ "},
      Base64Fixture{"stream_tail", "QWJy YQ"},
      Base64Fixture{"ascii_space", " QWJy\tYWNh\nZGFi\rcmEh\f"},
      Base64Fixture{"single_tail", "QWJyY"}, Base64Fixture{"padded_tail", "QWJyYQ=="},
      Base64Fixture{"standard_alphabet", "++//"}, Base64Fixture{"url_alphabet", "--__"},
      Base64Fixture{"long_unpadded", "aGVsbG8td29ybGQ"}, Base64Fixture{"four_unpadded", "YWJjZA"},
      Base64Fixture{"four_padded", "YWJjZA=="}, Base64Fixture{"five_padded", "YWJjZGU="}};
  const std::array modes = {
      Mode{"loose", simdutf::base64_default, simdutf::loose},
      Mode{"strict", simdutf::base64_default, simdutf::strict},
      Mode{"stream", simdutf::base64_default, simdutf::stop_before_partial},
      Mode{"url", simdutf::base64_url, simdutf::loose}};
  if (!fixtures_only) {
    for (const auto &fixture : fixtures) {
      for (const auto mode : modes) {
        const std::string as_bytes(fixture.input);
        const std::u16string as_wide(as_bytes.begin(), as_bytes.end());
        observe_base64(fixture.name, as_bytes, mode);
        observe_base64(fixture.name, as_wide, mode);
      }
    }
  }
  struct Utf16Fixture {
    const char *name;
    std::u16string input;
  };
  const std::array utf16_fixtures = {
      Utf16Fixture{"empty", u""}, Utf16Fixture{"ascii", u"A"},
      Utf16Fixture{"two_bytes", u"\u00A9"}, Utf16Fixture{"three_bytes", u"\u20AC"},
      Utf16Fixture{"pair", u"\U0001F642"}, Utf16Fixture{"mixed", u"A\u00A9\u20AC\U0001F642Z"},
      Utf16Fixture{"unpaired_after_ascii", {u'A', char16_t(0xd800)}},
      Utf16Fixture{"unpaired_first", {char16_t(0xdc00), u'B'}}};
  for (const auto &fixture : utf16_fixtures) {
    if (fixtures_only) {
      std::vector<char> bytes;
      for (auto unit : fixture.input) {
        bytes.push_back(static_cast<char>(unit & 255));
        bytes.push_back(static_cast<char>(unit >> 8));
      }
      std::cout << fixture.name << '\t';
      write_hex(bytes, bytes.size());
      std::cout << '\n';
      continue;
    }
    for (size_t capacity : {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12}) {
      observe_utf16(fixture.name, fixture.input, capacity, change_consumption);
    }
  }
}
