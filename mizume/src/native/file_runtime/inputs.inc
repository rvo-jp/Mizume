/* Open and read bounded inputs and borrow maintained file ranges. */

void mizume_bytes_drop(struct bytes *buffer) {
    if (buffer == NULL) {
        return;
    }
    preserve_saved_bytes_on_drop(buffer);
    free(buffer->data);
    free(buffer);
}

static int reserve_extra(struct bytes *buffer, size_t count) {
    if (count > byte_limit - buffer->len) {
        return bad_data;
    }
    size_t size = buffer->len + count;
    if (size > buffer->capacity) {
        size_t capacity = buffer->capacity == 0 ? initial_capacity : buffer->capacity;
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

static int duplicate_private(int fd) {
    int private_fd;
    do {
        private_fd = fcntl(fd, F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    } while (private_fd < 0 && errno == EINTR);
    return private_fd;
}

static int open_sized_file(const char *path, int *opened, uint64_t *extent, int *missing) {
    int fd;
    do {
        fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    } while (fd < 0 && errno == EINTR);
    if (fd < 0) {
        if (missing != NULL) {
            *missing = errno == ENOENT && path[0] != '\0';
        }
        return io_error;
    }
    if (fd <= STDERR_FILENO) {
        // A named file must not become a standard stream in the input's body.
        const int private_fd = duplicate_private(fd);
        const int closed = close(fd);
        if (private_fd < 0 || closed != 0) {
            if (private_fd >= 0) {
                close(private_fd);
            }
            return io_error;
        }
        fd = private_fd;
    }
    struct stat info;
    if (fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 0) {
        close(fd);
        return io_error;
    }
    *extent = (uint64_t)info.st_size;
    *opened = fd;
    return 0;
}

static int open_regular(const char *path, uint64_t limit, int *opened, int *missing) {
    int fd;
    uint64_t extent;
    int status = open_sized_file(path, &fd, &extent, missing);
    if (status != 0) {
        return status;
    }
    if (extent > limit) {
        close(fd);
        return bad_data;
    }
    *opened = fd;
    return 0;
}

static int open_fold_input(const char *path, uint64_t limit, int *opened) {
    if (path != NULL) {
        return open_regular(path, limit, opened, NULL);
    }
    // A borrowed input must never take the place of a closed standard stream.
    const int fd = duplicate_private(STDIN_FILENO);
    if (fd < 0) {
        return io_error;
    }
    *opened = fd;
    return 0;
}

static int read_checked(int fd, void *buffer, size_t capacity, size_t remaining, size_t *size) {
    size_t requested = remaining < capacity ? remaining + 1 : capacity;
    ssize_t count;
    do {
        count = read(fd, buffer, requested);
    } while (count < 0 && errno == EINTR);
    if (count < 0) {
        return io_error;
    }
    if ((size_t)count > remaining) {
        // Consume the remaining allowance before reporting the overflow probe.
        *size = remaining;
        return bad_data;
    }
    *size = (size_t)count;
    return 0;
}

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

struct fold_input_range {
    int32_t fd;
    uint64_t extent;
    uint64_t offset;
    uint64_t length;
    uint64_t base;
};

static int contains_file_range(uint64_t base, uint64_t extent, uint64_t offset, uint64_t length) {
    return base <= INT64_MAX && extent <= INT64_MAX - base
        && offset <= extent && length <= extent - offset;
}

struct fold_reader {
    struct read_budget *budget;
    size_t limit;
    uint64_t position;
    uint64_t end;
    int fd;
    int positioned;
    int stream;
};

static int open_fold_reader(const char *path, struct read_budget *budget,
                            const struct fold_input_range *range, struct fold_reader *reader) {
    *reader = (struct fold_reader){.budget = budget, .fd = -1};
    if (range == NULL) {
        reader->limit = available_budget(budget, UINT32_MAX);
        reader->stream = path == NULL;
        return open_fold_input(path, reader->limit, &reader->fd);
    }
    if (range->fd < 0) {
        return io_error;
    }
    if (!contains_file_range(range->base, range->extent, range->offset, range->length)
            || range->length > SIZE_MAX
            || (budget != NULL && range->length > available_budget(budget, SIZE_MAX))) {
        return bad_data;
    }
    reader->fd = range->fd;
    reader->limit = (size_t)range->length;
    reader->position = range->base + range->offset;
    reader->end = reader->position + range->length;
    reader->positioned = 1;
    return 0;
}

static int read_fold_window(struct fold_reader *reader, unsigned char *buffer,
                           size_t capacity, size_t remaining, size_t *size) {
    if (!reader->positioned) {
        return read_checked(reader->fd, buffer, capacity, remaining, size);
    }
    const uint64_t left = reader->end - reader->position;
    *size = 0;
    if (left == 0) {
        return 0;
    }
    if (left > remaining) {
        return bad_data;
    }
    const size_t count = left < capacity ? (size_t)left : capacity;
    const ssize_t read = read_at(reader->fd, buffer, count, reader->position);
    if (read <= 0) {
        return io_error;
    }
    reader->position += (size_t)read;
    *size = (size_t)read;
    return 0;
}

static int close_fold_reader(const struct fold_reader *reader) {
    return reader->positioned || reader->fd < 0 || close(reader->fd) == 0;
}

void mizume_artifact_append_range(struct scoped_artifact *artifact, int fd, struct read_budget *budget,
                                  uint64_t extent, uint64_t offset, uint64_t length) {
    if (artifact->status != 0) {
        return;
    }
    if (!contains_file_range(0, extent, offset, length)
        || length > artifact->max_bytes - artifact->length
        || (budget != NULL && length > available_budget(budget, INT64_MAX))) {
        artifact->status = bad_data;
        return;
    }
    unsigned char window[32768];
    while (length != 0 && artifact->status == 0) {
        const size_t chunk = length < sizeof window ? (size_t)length : sizeof window;
        const ssize_t count = read_at(fd, window, chunk, offset);
        if (count <= 0) {
            artifact->status = io_error;
            return;
        }
        charge_budget(budget, (size_t)count);
        mizume_artifact_append(artifact, window, (size_t)count);
        offset += (size_t)count;
        length -= (size_t)count;
    }
}

static int read_file(struct bytes *buffer, const char *path, struct read_budget *budget, int *missing) {
    int fd;
    const size_t limit = available_budget(budget, byte_limit);
    int status = open_regular(path, limit, &fd, missing);
    if (status != 0) {
        return status;
    }
    unsigned char chunk[16 * 1024];
    size_t consumed = 0;
    while (status == 0) {
        size_t count = 0;
        status = read_checked(fd, chunk, sizeof chunk, limit - consumed, &count);
        consumed += count;
        if (status != 0 || count == 0) {
            break;
        }
        status = extend(buffer, chunk, count);
    }
    if (close(fd) != 0 && status == 0) {
        status = io_error;
    }
    charge_budget(budget, consumed);
    return status;
}

struct expected_file_contents {
    const unsigned char *data;
    uint64_t len;
};

struct bytes *mizume_bytes_new(struct bytes *old, const char *path, struct read_budget *budget,
                               const struct expected_file_contents *expected) {
    mizume_bytes_drop(old);
    struct bytes *buffer = calloc(1, sizeof *buffer);
    if (buffer == NULL) {
        mizume_abort(no_memory);
    }
    int status = path == NULL ? 0 : read_file(buffer, path, budget, NULL);
    if (status != 0) {
        mizume_bytes_drop(buffer);
        mizume_abort(status);
    }
    if (expected != NULL && (expected->len != buffer->len ||
                            (buffer->len != 0 && memcmp(buffer->data, expected->data, buffer->len) != 0))) {
        mizume_bytes_drop(buffer);
#ifdef MIZUME_CHECKED_INPUT_DIAGNOSTICS
        /* This process is about to exit. An unavailable diagnostic must preserve the data error. */
        struct sigaction ignore = {.sa_handler = SIG_IGN};
        if (sigemptyset(&ignore.sa_mask) != 0 || sigaction(SIGPIPE, &ignore, NULL) != 0 ||
            sigaction(SIGXFSZ, &ignore, NULL) != 0) {
            mizume_abort(bad_data);
        }
#endif
        report_bad_data("{\"error\":\"input_contents_mismatch\"}\n");
    }
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    record_completed_input(path);
#endif
    return buffer;
}

int32_t mizume_file_bytes(
    const char *path, struct read_budget *budget, struct bytes **result, int32_t observe_limit
) {
    struct bytes *buffer = calloc(1, sizeof *buffer);
    if (buffer == NULL) {
        mizume_abort(no_memory);
    }
    int missing = 0;
    const int status = read_file(buffer, path, budget, &missing);
    if (status == 0) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
        record_completed_input(path);
#endif
        *result = buffer;
        return bytes_available;
    }
    mizume_bytes_drop(buffer);
    if (observe_limit && status == bad_data) {
        return bytes_limit;
    }
    if (status != io_error) {
        mizume_abort(status);
    }
    return missing ? bytes_missing : bytes_unavailable;
}

int32_t mizume_range_open(const char *path, uint64_t *extent) {
    int fd;
    const int status = open_sized_file(path, &fd, extent, NULL);
    if (status != 0) {
        mizume_abort(status);
    }
    return fd;
}

void mizume_range_close(int fd) {
    if (close(fd) != 0) {
        mizume_abort(io_error);
    }
}

struct bytes *mizume_bytes_range(struct bytes *old, int fd, struct read_budget *budget,
                                 uint64_t extent, uint64_t offset, uint64_t length, uint64_t base) {
    if (!contains_file_range(base, extent, offset, length)
        || length > available_budget(budget, byte_limit)) {
        mizume_abort(bad_data);
    }
    struct bytes *buffer = mizume_bytes_new(old, NULL, NULL, NULL);
    const int status = reserve_extra(buffer, (size_t)length);
    if (status != 0) {
        mizume_abort(status);
    }
    while (buffer->len < length) {
        const ssize_t count = read_at(fd, buffer->data + buffer->len,
                                      (size_t)length - buffer->len, base + offset + buffer->len);
        if (count <= 0) {
            mizume_abort(io_error);
        }
        charge_budget(budget, (size_t)count);
        buffer->len += (size_t)count;
    }
    return buffer;
}

#ifdef MIZUME_DIRECTORY_INPUT
struct directory_input {
    int fd;
    dev_t device;
};

enum { relative_name_capacity = 1024 };

struct directory_input *mizume_directory_open(const char *path) {
    struct directory_input *input = malloc(sizeof *input);
    if (input == NULL) {
        mizume_abort(no_memory);
    }
    int fd;
    do {
        fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    } while (fd < 0 && errno == EINTR);
    if (fd >= 0 && fd <= STDERR_FILENO) {
        const int private_fd = duplicate_private(fd);
        if (close(fd) != 0) {
            if (private_fd >= 0) {
                close(private_fd);
            }
            free(input);
            return NULL;
        }
        fd = private_fd;
    }
    struct stat info;
    if (fd < 0 || fstat(fd, &info) != 0) {
        if (fd >= 0) {
            close(fd);
        }
        free(input);
        return NULL;
    }
    *input = (struct directory_input){fd, info.st_dev};
    return input;
}

void mizume_directory_close(struct directory_input *input, int32_t *result) {
    const int status = close(input->fd) == 0 ? 0 : io_error;
    free(input);
    if (result != NULL) {
        *result = status;
    } else if (status != 0) {
        mizume_abort(status);
    }
}

static int copy_relative_name(const unsigned char *name, size_t length,
                              char path[static relative_name_capacity]) {
    if (length == 0 || length >= relative_name_capacity) {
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
        } else if (name[i] < ' ' || name[i] > '~' || name[i] == '\\') {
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
#error "Directory input requires scoped file lookup"
#endif
}

static int open_scoped_regular(const struct directory_input *directory, const char *path,
                               uint64_t length, int *opened) {
    int fd;
    do {
        fd = open_relative(directory->fd, path);
    } while (fd < 0 && errno == EINTR);
    if (fd < 0) {
        return (errno == ENOENT || errno == ENOTDIR || errno == ELOOP || errno == EXDEV
#if defined(__APPLE__)
                || errno == ENOTCAPABLE
#endif
                ) ? bad_data : io_error;
    }
    struct stat info;
    int status = 0;
    if (fstat(fd, &info) != 0) {
        status = io_error;
    } else if (!S_ISREG(info.st_mode) || info.st_dev != directory->device || info.st_nlink != 1 ||
               info.st_size < 0 || (uint64_t)info.st_size != length) {
        status = bad_data;
    }
    if (status != 0) {
        close(fd);
    } else {
        *opened = fd;
    }
    return status;
}

static int read_relative_file(struct bytes *buffer, const struct directory_input *directory,
                              struct read_budget *budget, const char *path, size_t length) {
    int fd;
    int status = open_scoped_regular(directory, path, length, &fd);
    if (status != 0) {
        return status;
    }
    status = reserve_extra(buffer, length);
    if (status == 0) {
        // Charge the exact-length attempt and its one-byte EOF check.
        charge_budget(budget, length + 1);
        size_t done = 0;
        while (done < length) {
            size_t count;
            status = read_checked(fd, buffer->data + done, length - done, length - done, &count);
            if (status != 0 || count == 0) {
                status = status == 0 ? bad_data : status;
                break;
            }
            done += count;
        }
    }
    if (status == 0) {
        unsigned char extra;
        size_t ignored;
        status = read_checked(fd, &extra, 1, 0, &ignored);
    }
    if (close(fd) != 0 && status == 0) {
        status = io_error;
    }
    if (status == 0) {
        buffer->len = length;
    }
    return status;
}

int32_t mizume_relative_range_open(const struct directory_input *directory, const unsigned char *name,
                                    size_t name_length, uint64_t length, int32_t *result) {
    char path[relative_name_capacity];
    if (length > INT64_MAX || !copy_relative_name(name, name_length, path)) {
        *result = bad_data;
        return -1;
    }
    int fd;
    *result = open_scoped_regular(directory, path, length, &fd);
    if (*result != 0) {
        return -1;
    }
    if (fd <= STDERR_FILENO) {
        int private_fd = duplicate_private(fd);
        const int closed = close(fd);
        if (private_fd < 0 || closed != 0) {
            if (private_fd >= 0) {
                close(private_fd);
            }
            *result = io_error;
            return -1;
        }
        fd = private_fd;
    }
    return fd;
}

void mizume_relative_range_close(int fd, struct read_budget *budget, uint64_t length, int32_t *result) {
    struct stat info;
    int status = 0;
    if (fstat(fd, &info) != 0) {
        status = io_error;
    } else if (info.st_size < 0 || (uint64_t)info.st_size != length ||
               available_budget(budget, 1) == 0) {
        status = bad_data;
    } else {
        charge_budget(budget, 1);
        unsigned char extra;
        ssize_t count;
        do {
            count = pread(fd, &extra, 1, (off_t)length);
        } while (count < 0 && errno == EINTR);
        if (count != 0) {
            status = count < 0 ? io_error : bad_data;
        }
    }
    if (close(fd) != 0 && status == 0) {
        status = io_error;
    }
    if (*result == 0) {
        *result = status;
    }
}

struct bytes *mizume_bytes_relative(struct bytes *buffer, const struct directory_input *directory,
                                    struct read_budget *budget, const unsigned char *name, size_t name_length,
                                    size_t length, int32_t *status) {
    if (buffer == NULL || holds_saved_prefix(buffer)) {
        buffer = mizume_bytes_new(buffer, NULL, NULL, NULL);
    }
    buffer->len = 0;
    char path[relative_name_capacity];
    if (length > byte_limit || (budget != NULL && length >= available_budget(budget, byte_limit + 1)) ||
        !copy_relative_name(name, name_length, path)) {
        *status = bad_data;
    } else {
        *status = read_relative_file(buffer, directory, budget, path, length);
    }
    return buffer;
}
#endif
