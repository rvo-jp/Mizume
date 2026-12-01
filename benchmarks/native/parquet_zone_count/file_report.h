#pragma once

#include <cerrno>
#include <filesystem>
#include <stdexcept>
#include <string_view>
#include <system_error>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

inline void failed_io(const char* action) {
    throw std::system_error(errno, std::generic_category(), action);
}

inline void check_destination(const std::filesystem::path& output, const struct stat& source) {
    struct stat prior{};
    if (lstat(output.c_str(), &prior) < 0) {
        if (errno == ENOENT) return;
        failed_io("inspect destination");
    }
    if (!S_ISREG(prior.st_mode)) throw std::runtime_error("destination is not a regular file");
    if (prior.st_dev == source.st_dev && prior.st_ino == source.st_ino) {
        throw std::runtime_error("input and destination refer to the same file");
    }
}

inline void publish(const std::filesystem::path& output, const struct stat& source, std::string_view csv) {
    check_destination(output, source);
    std::string temporary = (output.parent_path() / ".mizume-zones-XXXXXX").string();
    int file = mkstemp(temporary.data());
    if (file < 0) failed_io("create report in destination directory");
    try {
        while (!csv.empty()) {
            const ssize_t written = write(file, csv.data(), csv.size());
            if (written < 0 && errno == EINTR) continue;
            if (written < 0) failed_io("write report");
            if (written == 0) throw std::runtime_error("write report made no progress");
            csv.remove_prefix(size_t(written));
        }
        if (fsync(file) < 0) failed_io("sync report");
        const int closed = close(file);
        file = -1;
        if (closed < 0) failed_io("close report");
        check_destination(output, source);
        if (rename(temporary.c_str(), output.c_str()) < 0) failed_io("publish report");
    } catch (...) {
        if (file >= 0) (void)close(file);
        (void)unlink(temporary.c_str());
        throw;
    }
}

