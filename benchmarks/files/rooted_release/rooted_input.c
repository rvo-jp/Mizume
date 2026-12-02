#if defined(__linux__)
#define _GNU_SOURCE
#endif

#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#if defined(__linux__)
#include <linux/openat2.h>
#include <sys/syscall.h>
#endif

struct mz_release_root {
    int fd;
    dev_t device;
    size_t remaining;
};

enum {
    name_capacity = 1024,
    file_capacity = 128 * 1024,
    invalid_data = 65,
    read_error = 74
};

struct mz_release_root *mz_release_root_open(const char *name, size_t length, size_t budget) {
    char path[name_capacity];
    if (length == 0 || length >= sizeof path || memchr(name, 0, length) != NULL) {
        return NULL;
    }
    memcpy(path, name, length);
    path[length] = '\0';
    struct mz_release_root *root = malloc(sizeof *root);
    if (root == NULL) {
        return NULL;
    }
    root->fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    struct stat info;
    if (root->fd < 0 || fstat(root->fd, &info) != 0) {
        if (root->fd >= 0) {
            close(root->fd);
        }
        free(root);
        return NULL;
    }
    root->device = info.st_dev;
    root->remaining = budget;
    return root;
}

int32_t mz_release_root_close(struct mz_release_root *root) {
    int status = close(root->fd);
    free(root);
    return status == 0 ? 0 : read_error;
}

static int relative_name(const char *name, size_t length, char path[static name_capacity]) {
    if (length == 0 || length >= name_capacity) {
        return 0;
    }
    size_t start = 0;
    for (size_t i = 0; i <= length; ++i) {
        if (i == length || name[i] == '/') {
            const size_t count = i - start;
            if (count == 0 || (count == 1 && name[start] == '.') ||
                (count == 2 && name[start] == '.' && name[start + 1] == '.')) {
                return 0;
            }
            start = i + 1;
        } else if ((unsigned char)name[i] < ' ' || (unsigned char)name[i] > '~' || name[i] == '\\') {
            return 0;
        }
    }
    memcpy(path, name, length);
    path[length] = '\0';
    return 1;
}

static int open_relative(int root, const char *name) {
    const int flags = O_RDONLY | O_CLOEXEC | O_NONBLOCK | O_NOCTTY;
#if defined(__linux__)
    const struct open_how how = {
        .flags = flags,
        .resolve = RESOLVE_BENEATH | RESOLVE_NO_SYMLINKS | RESOLVE_NO_XDEV,
    };
    return (int)syscall(SYS_openat2, root, name, &how, sizeof how);
#elif defined(__APPLE__)
    return openat(root, name, flags | O_RESOLVE_BENEATH | O_NOFOLLOW_ANY | O_UNIQUE);
#else
#error "This research adapter needs a scoped file lookup"
#endif
}

static ssize_t read_next(int fd, void *buffer, size_t length) {
    ssize_t count;
    do {
        count = read(fd, buffer, length);
    } while (count < 0 && errno == EINTR);
    return count;
}

/* Verify shape and read the promised bytes from a single open descriptor. */
int32_t mz_release_read(struct mz_release_root *root, const char *name, size_t length,
                        uint8_t *buffer, size_t capacity, size_t expected) {
    char path[name_capacity];
    if (expected > capacity || expected > file_capacity ||
        expected >= root->remaining || !relative_name(name, length, path)) {
        return invalid_data;
    }
    const int fd = open_relative(root->fd, path);
    if (fd < 0) {
        return (errno == ENOENT || errno == ENOTDIR || errno == ELOOP || errno == EXDEV
#if defined(__APPLE__)
                || errno == ENOTCAPABLE
#endif
                ) ? invalid_data : read_error;
    }
    int32_t status = 0;
    struct stat info;
    if (fstat(fd, &info) != 0) {
        status = read_error;
    } else if (!S_ISREG(info.st_mode) || info.st_dev != root->device || info.st_nlink != 1 ||
               info.st_size < 0 || (uint64_t)info.st_size != expected) {
        status = invalid_data;
    } else {
        root->remaining -= expected + 1;
        size_t offset = 0;
        while (offset < expected) {
            const ssize_t count = read_next(fd, buffer + offset, expected - offset);
            if (count <= 0) {
                status = count < 0 ? read_error : invalid_data;
                break;
            }
            offset += (size_t)count;
        }
        if (status == 0) {
            unsigned char extra;
            const ssize_t count = read_next(fd, &extra, 1);
            if (count != 0) {
                status = count < 0 ? read_error : invalid_data;
            }
        }
    }
    if (close(fd) != 0) {
        status = read_error;
    }
    return status;
}
