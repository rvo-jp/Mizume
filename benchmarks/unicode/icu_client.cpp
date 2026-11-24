#include <unicode/brkiter.h>
#include <unicode/uchar.h>
#include <unicode/putil.h>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <vector>

int main() {
    // Resolve data from the release being tested, including its compiled break rules.
    const char *data = std::getenv("ICU_DATA");
    if (!data) return 1;
    u_setDataDirectory(data);
    UVersionInfo ucd;
    u_getUnicodeVersion(ucd);
    std::cout << U_ICU_VERSION << " " << unsigned(ucd[0]) << "."
              << unsigned(ucd[1]) << "." << unsigned(ucd[2]) << "\n";
    UErrorCode status = U_ZERO_ERROR;
    std::unique_ptr<icu::BreakIterator> breaks(
        icu::BreakIterator::createCharacterInstance(icu::Locale::getRoot(), status));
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
