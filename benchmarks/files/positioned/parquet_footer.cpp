#include <array>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <new>
#include <span>
#include <string>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace {
constexpr std::array<uint8_t, 4> magic{'P', 'A', 'R', '1'};
constexpr uint64_t limit = 8 * 1024 * 1024;

class File {
public:
    explicit File(int descriptor) : fd(descriptor) {}
    File(const File &) = delete;
    File &operator=(const File &) = delete;
    ~File() { if (fd >= 0) ::close(fd); }
    int get() const { return fd; }
    bool finish() {
        const int closing = fd;
        fd = -1;
        return ::close(closing) == 0;
    }
private:
    int fd;
};

int invalid() {
    std::fputs("{\"error\":\"invalid_parquet_envelope\"}\n", stderr);
    return 65;
}

bool read_exact_at(int fd, uint64_t offset, std::span<uint8_t> bytes) {
    while (!bytes.empty()) {
        const auto count = pread(fd, bytes.data(), bytes.size(), static_cast<off_t>(offset));
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) return false;
        offset += count;
        bytes = bytes.subspan(static_cast<size_t>(count));
    }
    return true;
}

bool publish(const char *destination, std::span<const uint8_t> content) {
    std::string path(destination);
    const auto slash = path.rfind('/');
    std::string temporary = (slash == path.npos ? "" : path.substr(0, slash + 1))
                          + ".parquet-control.XXXXXX";
    File file(mkstemp(temporary.data()));
    if (file.get() < 0) return false;
    while (!content.empty()) {
        const auto n = write(file.get(), content.data(), content.size());
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { unlink(temporary.c_str()); return false; }
        content = content.subspan(static_cast<size_t>(n));
    }
    if (file.finish() && rename(temporary.c_str(), destination) == 0) return true;
    unlink(temporary.c_str());
    return false;
}
}

int main(int argc, char **argv) {
    if (argc != 3) return 64;
    try {
        int descriptor;
        do {
            descriptor = open(argv[1], O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        } while (descriptor < 0 && errno == EINTR);
        File file(descriptor);
        struct stat info;
        if (descriptor < 0 || fstat(descriptor, &info) != 0 || !S_ISREG(info.st_mode)) return 74;
        if (info.st_size < 13) return invalid();
        const auto trailer_offset = static_cast<uint64_t>(info.st_size) - 8;
        std::array<uint8_t, 4> header;
        std::array<uint8_t, 8> trailer;
        if (!read_exact_at(descriptor, 0, header)) return 74;
        if (header != magic) return invalid();
        if (!read_exact_at(descriptor, trailer_offset, trailer)) return 74;
        if (std::array{trailer[4], trailer[5], trailer[6], trailer[7]} != magic) return invalid();
        const uint64_t length = uint32_t{trailer[0]} | (uint32_t{trailer[1]} << 8)
                           | (uint32_t{trailer[2]} << 16) | (uint32_t{trailer[3]} << 24);
        if (length == 0 || length > limit || length > trailer_offset - header.size()) return invalid();
        std::vector<uint8_t> metadata(static_cast<size_t>(length));
        if (!read_exact_at(descriptor, trailer_offset - length, metadata) || !file.finish()) return 74;
        return publish(argv[2], metadata) ? 0 : 74;
    } catch (const std::bad_alloc &) {
        return 66;
    }
}
