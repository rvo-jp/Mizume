/* Host operations used by generated code. Buffer and file handles stay private. */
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

enum { byte_limit = COCTRA_BYTE_LIMIT, bad_data = 65, no_memory = 66, io_error = 74 };

struct bytes {
    unsigned char *data;
    size_t len;
    size_t capacity;
};

struct read_budget {
    uint64_t per_read;
    uint64_t remaining;
    uint64_t *shared_remaining;
};

void coctra_bytes_drop(struct bytes *buffer) {
    if (buffer != NULL) {
        free(buffer->data);
        free(buffer);
    }
}

static int reserve_extra(struct bytes *buffer, size_t count) {
    if (count > byte_limit - buffer->len) {
        return bad_data;
    }
    size_t size = buffer->len + count;
    if (size > buffer->capacity) {
        size_t capacity = buffer->capacity == 0 ? 16 * 1024 : buffer->capacity;
        while (capacity < size) {
            capacity *= 2;
        }
        unsigned char *allocation = realloc(buffer->data, capacity);
        if (allocation == NULL) {
            return no_memory;
        }
        buffer->data = allocation;
        buffer->capacity = capacity;
    }
    return 0;
}

static int extend(struct bytes *buffer, const void *data, size_t count) {
    int status = reserve_extra(buffer, count);
    if (status == 0 && count != 0) {
        memcpy(buffer->data + buffer->len, data, count);
        buffer->len += count;
    }
    return status;
}

static int read_file(struct bytes *buffer, const char *path, uint64_t limit) {
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0) {
        return io_error;
    }
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 0) {
        close(fd);
        return io_error;
    }
    if (limit > byte_limit) {
        limit = byte_limit;
    }
    if ((uint64_t)info.st_size > limit) {
        close(fd);
        return bad_data;
    }
    unsigned char chunk[16 * 1024];
    int status = 0;
    while (status == 0) {
        size_t remaining = (size_t)limit - buffer->len;
        size_t requested = remaining < sizeof chunk ? remaining + 1 : sizeof chunk;
        ssize_t count = read(fd, chunk, requested);
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count == 0) {
            break;
        }
        if (count < 0) {
            status = io_error;
        } else if ((size_t)count > remaining) {
            status = bad_data;
        } else {
            status = extend(buffer, chunk, (size_t)count);
        }
    }
    if (close(fd) != 0 && status == 0) {
        status = io_error;
    }
    return status;
}

struct bytes *coctra_bytes_new(struct bytes *old, const char *path, struct read_budget *budget) {
    coctra_bytes_drop(old);
    struct bytes *buffer = calloc(1, sizeof *buffer);
    if (buffer == NULL) {
        _Exit(no_memory);
    }
    uint64_t limit = byte_limit;
    if (budget != NULL) {
        limit = budget->per_read < budget->remaining ? budget->per_read : budget->remaining;
        if (budget->shared_remaining != NULL && *budget->shared_remaining < limit) {
            limit = *budget->shared_remaining;
        }
    }
    int status = path == NULL ? 0 : read_file(buffer, path, limit);
    if (status != 0) {
        coctra_bytes_drop(buffer);
        _Exit(status);
    }
    if (budget != NULL) {
        if (budget->remaining != UINT64_MAX) {
            budget->remaining -= buffer->len;
        }
        if (budget->shared_remaining != NULL) {
            *budget->shared_remaining -= buffer->len;
        }
    }
    return buffer;
}

int32_t coctra_bytes_len(const struct bytes *buffer) {
    return (int32_t)buffer->len;
}

unsigned char *coctra_bytes_data(struct bytes *buffer) {
    return buffer->data;
}

void coctra_bytes_truncate(struct bytes *buffer, uint64_t length) {
    if (length > buffer->len) {
        _Exit(bad_data);
    }
    buffer->len = (size_t)length;
}

int32_t coctra_bytes_at(const struct bytes *buffer, int32_t index) {
    if (index < 0 || (size_t)index >= buffer->len) {
        _Exit(bad_data);
    }
    return buffer->data[index];
}

void coctra_bytes_append(struct bytes *buffer, int32_t value) {
    if (value < 0 || value > UINT8_MAX) {
        _Exit(bad_data);
    }
    unsigned char byte = (unsigned char)value;
    int status = extend(buffer, &byte, 1);
    if (status != 0) {
        _Exit(status);
    }
}

void coctra_bytes_repeat(struct bytes *buffer, int32_t value, int32_t count) {
    if (value < 0 || value > UINT8_MAX || count < 0) {
        _Exit(bad_data);
    }
    if (count == 0) {
        return;
    }
    int status = reserve_extra(buffer, (size_t)count);
    if (status != 0) {
        _Exit(status);
    }
    memset(buffer->data + buffer->len, value, (size_t)count);
    buffer->len += (size_t)count;
}

void coctra_bytes_append_i32(struct bytes *buffer, int32_t value) {
    char decimal[12];
    int length = snprintf(decimal, sizeof decimal, "%" PRId32, value);
    if (length < 0 || (size_t)length >= sizeof decimal) {
        _Exit(io_error);
    }
    int status = extend(buffer, decimal, (size_t)length);
    if (status != 0) {
        _Exit(status);
    }
}

void coctra_bytes_save(const struct bytes *buffer, const char *path) {
    static const char suffix[] = ".coctra-output.XXXXXX";
    const char *separator = strrchr(path, '/');
    size_t parent = separator == NULL ? 0 : (size_t)(separator - path) + 1;
    if (parent > SIZE_MAX - sizeof suffix) {
        _Exit(no_memory);
    }
    char *temporary = malloc(parent + sizeof suffix);
    if (temporary == NULL) {
        _Exit(no_memory);
    }
    memcpy(temporary, path, parent);
    memcpy(temporary + parent, suffix, sizeof suffix);
    int fd = mkstemp(temporary);
    if (fd < 0) {
        free(temporary);
        _Exit(io_error);
    }
    FILE *output = fdopen(fd, "wb");
    int ok = 0;
    if (output == NULL) {
        close(fd);
    } else {
        ok = buffer->len == 0 || fwrite(buffer->data, 1, buffer->len, output) == buffer->len;
        if (fclose(output) != 0) {
            ok = 0;
        }
    }
    if (!ok || rename(temporary, path) != 0) {
        unlink(temporary);
        free(temporary);
        _Exit(io_error);
    }
    free(temporary);
}
