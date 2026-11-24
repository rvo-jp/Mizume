#include <unicode/brkiter.h>
#include <unicode/putil.h>
#include <unicode/rbbi.h>
#include <unicode/uchar.h>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <string>
#include <utility>
#include <vector>

int main(int argc, char **argv) {
    // Resolve data from the release being tested, including its compiled break rules.
    const char *data = std::getenv("ICU_DATA");
    if (!data) return 1;
    u_setDataDirectory(data);
    UVersionInfo ucd;
    u_getUnicodeVersion(ucd);
    std::cout << U_ICU_VERSION << " " << unsigned(ucd[0]) << "."
              << unsigned(ucd[1]) << "." << unsigned(ucd[2]) << "\n";
    UErrorCode status = U_ZERO_ERROR;
    std::unique_ptr<icu::BreakIterator> breaks;
    const bool binary = argc == 3 && std::string(argv[2]) == "--binary-rules";
    if (argc == 1) {
        breaks.reset(icu::BreakIterator::createCharacterInstance(icu::Locale::getRoot(), status));
    } else if (argc == 2 || binary) {
        std::ifstream file(argv[1], std::ios::binary);
        if (!file) return 2;
        std::string rules((std::istreambuf_iterator<char>(file)), {});
        UParseError error{};
        auto compiled = std::make_unique<icu::RuleBasedBreakIterator>(
            icu::UnicodeString::fromUTF8(rules), error, status);
        if (U_FAILURE(status)) return 2;
        if (binary) {
            uint32_t size = 0;
            const uint8_t *bytes = compiled->getBinaryRules(size);
            if (!bytes || !size) return 2;
            std::cout.write(reinterpret_cast<const char *>(bytes), size);
            return std::cout ? 0 : 4;
        }
        breaks = std::move(compiled);
    } else {
        return 2;
    }
    if (U_FAILURE(status) || !breaks) return 2;
    size_t length;
    while (std::cin >> length) {
        icu::UnicodeString text;
        std::vector<int32_t> offsets;
        for (size_t i = 0; i < length; i++) {
            UChar32 scalar;
            if (!(std::cin >> scalar) || scalar < 0 || scalar > 0x10ffff ||
                (scalar >= 0xd800 && scalar <= 0xdfff)) return 3;
            if (i) offsets.push_back(text.length());
            text.append(scalar);
        }
        breaks->setText(text);
        for (const auto offset : offsets) std::cout << (breaks->isBoundary(offset) ? '1' : '0');
        std::cout << '\n';
    }
    return std::cin.eof() && std::cout ? 0 : 4;
}
