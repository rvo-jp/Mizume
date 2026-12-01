#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>

static uint64_t requests, bytes;

static ssize_t counted(int fd, void *data, size_t length, off_t position) {
    ssize_t n = pread(fd, data, length, position);
    if (n > 0) {
        requests++;
        bytes += (uint64_t)n;
    }
    return n;
}

__attribute__((used, section("__DATA,__interpose")))
static const struct { const void *replacement; const void *original; } call = {
    (const void *)(uintptr_t)&counted, (const void *)(uintptr_t)&pread
};

__attribute__((destructor)) static void report(void) {
    fprintf(stderr, "{\"pread_calls\":%" PRIu64 ",\"pread_bytes\":%" PRIu64 "}\n", requests, bytes);
}
