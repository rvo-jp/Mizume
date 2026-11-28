#include <cassert>
#include <fstream>
#include <iostream>
#include <iterator>
#include <memory>
#include <string>
#include <string_view>
#include <zip.h>

struct Discard {
    void operator()(zip_t *archive) const {
        zip_discard(archive);
    }
};
using Archive = std::unique_ptr<zip_t, Discard>;

struct Completion {
    bool done;
    int error;
};

static Archive open(int flags) {
    int error;
    Archive archive(zip_open("archive.zip", flags, &error));
    assert(archive);
    return archive;
}

static void add(zip_t *archive, const char *name, std::string_view bytes) {
    zip_source_t *src = zip_source_buffer(archive, bytes.data(), bytes.size(), false);
    assert(src && zip_file_add(archive, name, src, ZIP_FL_ENC_UTF_8) >= 0);
}

[[nodiscard]] static Completion complete(Archive &archive) {
    if (zip_close(archive.get()) != 0) {
        return {false, zip_error_code_zip(zip_get_error(archive.get()))};
    }
    archive.release();
    return {true, 0};
}

static void prepare() {
    auto archive = open(ZIP_CREATE | ZIP_EXCL);
    add(archive.get(), "original.txt", "saved");
    add(archive.get(), "spare.txt", "spare");
    assert(complete(archive).done);
}

static void stage(zip_t *archive, std::string_view operation) {
    if (operation == "add") {
        add(archive, "added.txt", "new");
    } else if (operation == "delete") {
        assert(zip_delete(archive, 0) == 0);
    } else if (operation == "comment") {
        assert(zip_set_archive_comment(archive, "annotated", 9) == 0);
    } else if (operation == "move") {
        assert(zip_file_rename(archive, 0, "moved.txt", ZIP_FL_ENC_UTF_8) == 0);
    } else {
        assert(operation == "copy");
        zip_source_t *source = zip_source_zip_file(archive, archive, 0, ZIP_FL_UNCHANGED, 0, -1, nullptr);
        assert(source && zip_file_add(archive, "copied.txt", source, ZIP_FL_ENC_UTF_8) >= 0);
    }
}

static int cancel(zip_t *, void *) {
    return 1;
}

static std::string archive_bytes() {
    std::ifstream input("archive.zip", std::ios::binary);
    assert(input);
    return {std::istreambuf_iterator<char>(input), std::istreambuf_iterator<char>()};
}

int main(int argc, char **argv) {
    assert(argc == 3);
    prepare();
    const auto original = archive_bytes();
    auto archive = open(0);
    stage(archive.get(), argv[1]);
    if (std::string_view(argv[2]) == "cancel") {
        assert(zip_register_cancel_callback_with_state(archive.get(), cancel, nullptr, nullptr) == 0);
    }
    const auto result = complete(archive);
    if (result.done) {
        std::cout << "completed\n";
    }
    std::cout << "{\"complete\":" << (result.done ? "true" : "false")
              << ",\"cancelled\":" << (result.error == ZIP_ER_CANCELLED ? "true" : "false")
              << ",\"same_archive_bytes\":" << (archive_bytes() == original ? "true" : "false")
              << ",\"libzip\":\"" << zip_libzip_version() << "\"}\n";
}
