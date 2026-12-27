/* Common declarations for the native runtime translation unit. */

/* Host operations used by generated code. Buffer and file handles stay private. */
#ifdef MIZUME_DIRECTORY_INPUT
#if defined(__linux__)
#define _GNU_SOURCE
#elif defined(__APPLE__)
#define _DARWIN_C_SOURCE
#endif
#endif
#define _POSIX_C_SOURCE 200809L
#include <errno.h>
#include <fcntl.h>
#if defined(MIZUME_HANDLE_SIGPIPE) || defined(MIZUME_HANDLE_SIGXFSZ) || defined(MIZUME_CHECKED_INPUT_DIAGNOSTICS)
#include <signal.h>
#endif
#ifdef MIZUME_FILE_INDEX
#include <stdatomic.h>
#endif
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#if defined(MIZUME_DIRECTORY_INPUT) && defined(__linux__)
#include <linux/openat2.h>
#include <sys/syscall.h>
#endif
#ifdef MIZUME_FILE_PARALLEL
#include <pthread.h>
#endif

enum { byte_limit = MIZUME_BYTE_LIMIT, bad_data = 65, no_memory = 66, io_error = 74 };
enum { initial_capacity = 16 * 1024 };
enum { aliases_input = -1, destination_not_regular = -2 };
/* Discriminants used by the generated file observation branch. */
enum { bytes_available = 0, bytes_missing = 1, bytes_unavailable = 2, bytes_limit = 3 };

struct bytes {
    unsigned char *data;
    size_t len;
    size_t capacity;
};

struct read_budget {
    uint64_t per_read;
    uint64_t *remaining;
    struct read_budget *parent;
};

static int extend(struct bytes *buffer, const void *data, size_t count);

/* Bounded range operations shared by file reads and artifact copies. */
static size_t available_budget(const struct read_budget *budget, uint64_t ceiling) {
    if (budget == NULL) {
        return byte_limit;
    }
    for (; budget != NULL; budget = budget->parent) {
        if (budget->per_read < ceiling) {
            ceiling = budget->per_read;
        }
        if (budget->remaining != NULL && *budget->remaining < ceiling) {
            ceiling = *budget->remaining;
        }
    }
    return (size_t)ceiling;
}

static void charge_budget(struct read_budget *budget, size_t consumed) {
    for (; budget != NULL; budget = budget->parent) {
        if (budget->remaining != NULL) {
            *budget->remaining -= consumed;
        }
    }
}

static ssize_t read_at(int fd, unsigned char *buffer, size_t length, uint64_t offset) {
    ssize_t count;
    do {
        count = pread(fd, buffer, length, (off_t)offset);
    } while (count < 0 && errno == EINTR);
    return count;
}

static int contains_file_range(uint64_t base, uint64_t extent, uint64_t offset, uint64_t length) {
    return base <= INT64_MAX && extent <= INT64_MAX - base
        && offset <= extent && length <= extent - offset;
}
