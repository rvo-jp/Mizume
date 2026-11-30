#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

enum { bad_data = 65, no_memory = 66, io_error = 74 };
#include "archive_member.h"

static int write_all(const unsigned char *buffer, size_t length) {
    while (length != 0) {
        ssize_t count = write(STDOUT_FILENO, buffer, length);
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count <= 0) {
            return io_error;
        }
        buffer += count;
        length -= (size_t)count;
    }
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 3 || strcmp(argv[2], "stop_times.txt") != 0) {
        return 64;
    }
    const int fd = open(argv[1], O_RDONLY | O_NONBLOCK);
    if (fd < 0) {
        return io_error;
    }
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode)) {
        close(fd);
        return io_error;
    }
    if (info.st_size < 0 || (uint64_t)info.st_size > 64 * 1024 * 1024) {
        close(fd);
        return bad_data;
    }
    struct archive_member input = {0};
    const size_t cap = 256 * 1024 * 1024;
    int status = open_archive_member(&input, fd, cap);
    unsigned char buffer[64 * 1024];
    while (status == 0) {
        size_t count = 0;
        status = read_archive_member(&input, buffer, sizeof(buffer), cap, &count);
        if (status != 0 || count == 0) {
            break;
        }
        status = write_all(buffer, count);
    }
    return close_archive_member(&input, status);
}
