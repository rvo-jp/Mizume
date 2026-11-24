// Inspect only the in-memory break-rule format of the pinned ICU 72.1 compiler.
#include "rbbidata.h"
#include <unicode/ucptrie.h>
#include <cstring>
#include <fstream>
#include <iostream>
#include <vector>

int main(int argc, char **argv) {
    if (argc != 2 || U_ICU_VERSION_MAJOR_NUM != 72 || U_ICU_VERSION_MINOR_NUM != 1) return 1;
    std::ifstream file(argv[1], std::ios::binary | std::ios::ate);
    if (!file) return 2;
    const auto size = file.tellg();
    if (size < static_cast<std::streamoff>(sizeof(icu::RBBIDataHeader)) || size > INT32_MAX) return 2;
    // Serialized ICU tries must be aligned on a 32-bit boundary.
    std::vector<uint32_t> storage((static_cast<size_t>(size) + 3) / 4);
    file.seekg(0);
    if (!file.read(reinterpret_cast<char *>(storage.data()), size)) return 2;
    icu::RBBIDataHeader header;
    std::memcpy(&header, storage.data(), sizeof(header));
    if (header.fMagic != 0xb1a0 || header.fLength != size ||
        std::memcmp(header.fFormatVersion, icu::RBBI_DATA_FORMAT_VERSION, 4) ||
        header.fTrie % 4 || header.fTrie < sizeof(header) || header.fTrie > header.fLength ||
        header.fTrieLen > header.fLength - header.fTrie) return 3;
    UErrorCode status = U_ZERO_ERROR;
    UCPTrie *trie = ucptrie_openFromBinary(UCPTRIE_TYPE_ANY, UCPTRIE_VALUE_BITS_ANY,
                                          storage.data() + header.fTrie / 4, header.fTrieLen,
                                          nullptr, &status);
    if (U_FAILURE(status) || !trie) return 4;
    for (UChar32 first = 0; first <= 0x10ffff;) {
        uint32_t category = 0;
        UChar32 last = ucptrie_getRange(trie, first, UCPMAP_RANGE_NORMAL, 0, nullptr, nullptr, &category);
        if (last < first || last > 0x10ffff || category >= header.fCatCount) {
            ucptrie_close(trie);
            return 5;
        }
        std::cout << last << " " << category << "\n";
        first = last + 1;
    }
    ucptrie_close(trie);
    return std::cout ? 0 : 6;
}
