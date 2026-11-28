#include <cassert>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <string_view>
#include <zip.h>
#include "libzippp.h"

using libzippp::ZipArchive;
namespace fs = std::filesystem;

static void write_input(const fs::path &path, const char *bytes) {
    std::ofstream input(path, std::ios::binary | std::ios::trunc);
    input << bytes;
    input.close();
    assert(input);
}

static void empty_archive(bool keep) {
    ZipArchive archive("result.zip");
    assert(archive.open(ZipArchive::Write));
    if (keep) {
#ifdef ZIP_AFL_CREATE_OR_KEEP_FILE_FOR_EMPTY_ARCHIVE
        assert(zip_set_archive_flag(archive.getZipHandle(), ZIP_AFL_CREATE_OR_KEEP_FILE_FOR_EMPTY_ARCHIVE, 1) == 0);
#else
        archive.discard();
        std::cout << "unsupported\n";
        return;
#endif
    }
    std::cout << "close=" << archive.close() << '\n';
}

static void changed_source(std::string_view mode) {
    ZipArchive archive(fs::absolute("result.zip").string());
    assert(archive.open(ZipArchive::Write));
    assert(archive.addData("original.txt", "saved", 5));
    assert(archive.close() == LIBZIPPP_OK);
    const fs::path input("staged.txt");
    write_input(input, "abcdef");
    assert(archive.open(ZipArchive::Write));
    if (mode == "shrink-unchecked") {
#ifdef ZIP_LENGTH_UNCHECKED
        zip_t *handle = archive.getZipHandle();
        zip_source_t *source = zip_source_file(handle, input.c_str(), 0, ZIP_LENGTH_UNCHECKED);
        assert(source && zip_file_add(handle, "added.txt", source, 0) == 1);
#else
        archive.discard();
        std::cout << "unsupported\n";
        return;
#endif
    } else {
        const fs::path source = mode == "cwd-absolute" ? fs::absolute(input) : input;
        assert(archive.addFile("added.txt", source.string()));
    }
    if (mode == "cwd-absolute" || mode == "cwd-relative") {
        fs::create_directory("other");
        write_input("other" / input, "fedcba");
        fs::current_path("other");
    } else if (mode == "rewrite-same-length") {
        write_input(input, "fedcba");
    } else if (mode == "shrink-default" || mode == "shrink-unchecked") {
        write_input(input, "abc");
    }
    int result = archive.close();
    std::cout << "close=" << result << '\n';
}

int main(int argc, char **argv) {
    assert(argc == 2);
    std::string_view mode(argv[1]);
    if (mode == "empty-default" || mode == "empty-keep") {
        empty_archive(mode == "empty-keep");
    } else if (mode == "stable" || mode == "rewrite-same-length" || mode == "cwd-relative" || mode == "cwd-absolute" ||
               mode == "shrink-default" || mode == "shrink-unchecked") {
        changed_source(mode);
    } else {
        return 2;
    }
}
