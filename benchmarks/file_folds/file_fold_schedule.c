/* Native file traversal for the experimental budget-selected fold. */
#define _POSIX_C_SOURCE 200809L
#ifdef __APPLE__
#define _DARWIN_C_SOURCE
#endif
#include "fold.h"
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

static ssize_t read_some(int fd, void *buffer, size_t bytes) {
    ssize_t count;
    do {
        count = read(fd, buffer, bytes);
    } while (count < 0 && errno == EINTR);
    return count;
}

int main(int argc, char **argv) {
    if (argc != 2) return 64;
    int fd = open(argv[1], O_RDONLY | O_NONBLOCK);
    if (fd < 0) return 74;
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 0) {
        close(fd);
        return 74;
    }
    if ((uint64_t)info.st_size > INPUT_LIMIT) {
        close(fd);
        return 65;
    }
    uint8_t *buffer = malloc(BUFFER_BYTES);
    if (!buffer) {
        close(fd);
        return 66;
    }

    uint32_t state = UINT32_MAX;
    size_t consumed = 0;
    size_t used = 0;
    int result = 0;
    while (consumed < INPUT_LIMIT) {
        size_t requested = INPUT_LIMIT - consumed;
        if (requested > BUFFER_BYTES - used) requested = BUFFER_BYTES - used;
        ssize_t count = read_some(fd, buffer + used, requested);
        if (count < 0) {
            result = 74;
            break;
        }
        if (count == 0) break;
        consumed += (size_t)count;
        used += (size_t)count;
        if (used == BUFFER_BYTES) {
            state = crc_update(state, buffer, used);
            used = 0;
        }
    }
    if (result == 0 && used != 0) state = crc_update(state, buffer, used);
    if (result == 0 && consumed == INPUT_LIMIT) {
        ssize_t extra = read_some(fd, buffer, 1);
        if (extra < 0) result = 74;
        if (extra > 0) result = 65;
    }
    free(buffer);
    if (close(fd) != 0 && result == 0) result = 74;
    if (result != 0) return result;

    struct rusage usage;
    if (getrusage(RUSAGE_SELF, &usage) != 0) return 74;
    printf("%" PRIu32 "\n", ~state);
    fprintf(stderr, "%zu %ld\n", (size_t)BUFFER_BYTES, usage.ru_maxrss);
    return ferror(stdout) || ferror(stderr) ? 74 : 0;
}
