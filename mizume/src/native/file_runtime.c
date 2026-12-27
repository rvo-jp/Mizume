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

struct publication_inputs {
    const char **paths;
    size_t count;
    size_t named_count;
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    size_t capacity;
    int observe_reads;
#endif
};

enum deferred_payload_kind {
    deferred_empty,
    deferred_staged_file,
    deferred_saved_prefix,
    deferred_saved_bytes
};

struct deferred_payload {
    enum deferred_payload_kind kind;
    union {
        char *file;
        struct {
            const struct bytes *buffer;
            size_t length;
        } prefix;
        struct bytes bytes;
    };
};

/* The compiler allows holding a buffer prefix when writable views are absent. */
static struct {
    const char *path;
    struct deferred_payload payload;
    FILE *candidate;
    uint64_t candidate_size;
    int require_candidate;
    int send_stdout;
    struct publication_inputs inputs;
    int can_hold;
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    const char *protected_inputs[MIZUME_PROTECTED_INPUT_LIMIT];
    size_t protected_count;
    int regular_destination;
#endif
} deferred_output;

/* A null destination discards a named temporary file. */
static int finish_named_output(char *temporary, const char *destination) {
    if (temporary == NULL) {
        return 0;
    }
    const int status = destination != NULL && rename(temporary, destination) != 0 ? io_error : 0;
    if (destination == NULL || status != 0) {
        unlink(temporary);
    }
    free(temporary);
    return status;
}

static int finish_deferred_file(const char *destination) {
    if (deferred_output.payload.kind != deferred_staged_file) {
        return 0;
    }
    char *temporary = deferred_output.payload.file;
    deferred_output.payload = (struct deferred_payload){0};
    return finish_named_output(temporary, destination);
}

static int holds_saved_prefix(const struct bytes *buffer) {
    return deferred_output.payload.kind == deferred_saved_prefix &&
           deferred_output.payload.prefix.buffer == buffer;
}

static void discard_deferred_payload(void) {
    if (deferred_output.payload.kind == deferred_saved_bytes) {
        free(deferred_output.payload.bytes.data);
    } else {
        finish_deferred_file(NULL);
    }
    deferred_output.payload = (struct deferred_payload){0};
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    deferred_output.protected_count = 0;
    deferred_output.regular_destination = 0;
#endif
}

#ifdef MIZUME_CHECK_OUTPUT_PATHS
static void retain_output_checks(const char *const *inputs, size_t count, int regular) {
    if (count != 0) {
        memmove(deferred_output.protected_inputs, inputs, count * sizeof(*inputs));
    }
    deferred_output.protected_count = count;
    deferred_output.regular_destination = regular;
}
#endif

_Noreturn void mizume_abort(int32_t status) {
    finish_deferred_file(NULL);
    if (deferred_output.candidate != NULL) {
        fclose(deferred_output.candidate);
    }
    _Exit(status);
}

#ifdef MIZUME_HANDLE_SIGPIPE
/* Let failed writes report an error and discard any staged output. */
void mizume_report_broken_pipe(void) {
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR) {
        mizume_abort(io_error);
    }
}
#endif

#ifdef MIZUME_HANDLE_SIGXFSZ
static void output_size_limit_reached(int signal_number) {
    (void)signal_number;
}

void mizume_report_file_limit(void) {
    struct sigaction previous;
    if (sigaction(SIGXFSZ, NULL, &previous) != 0) {
        mizume_abort(io_error);
    }
    if (previous.sa_handler != SIG_DFL) {
        return;
    }
    /* A caught signal makes write return EFBIG and resets on exec. */
    struct sigaction action = {0};
    action.sa_handler = output_size_limit_reached;
    if (sigemptyset(&action.sa_mask) != 0 || sigaction(SIGXFSZ, &action, NULL) != 0) {
        mizume_abort(io_error);
    }
}
#endif

struct output_transaction {
    const char *destination;
    char *temporary;
    int fd;
    FILE *spool;
    int retain_candidate;
    const char *const *protected_inputs;
    size_t protected_count;
    int regular_destination;
    struct scoped_artifact *append_to;
    uint64_t start;
};

static int stdout_is_writable(void) {
    int flags;
    do {
        flags = fcntl(STDOUT_FILENO, F_GETFL);
    } while (flags < 0 && errno == EINTR);
    return flags >= 0 && (flags & O_ACCMODE) != O_RDONLY;
}

static int duplicate_private(int fd);
static int open_sized_file(const char *path, int *opened, uint64_t *extent, int *missing);

static int prepare_spool(struct output_transaction *output, int retain_candidate) {
    static const char name[] = ".mizume-spool.XXXXXX";
    const char *directory = getenv("TMPDIR");
    if (directory == NULL || directory[0] == '\0') {
        directory = "/tmp";
    }
    const size_t prefix = strlen(directory);
    const size_t separator = directory[prefix - 1] == '/' ? 0 : 1;
    if (prefix > SIZE_MAX - separator - sizeof name) {
        return no_memory;
    }
    char *path = malloc(prefix + separator + sizeof name);
    if (path == NULL) {
        return no_memory;
    }
    memcpy(path, directory, prefix);
    if (separator != 0) {
        path[prefix] = '/';
    }
    memcpy(path + prefix + separator, name, sizeof name);
    const int original = mkstemp(path);
    if (original < 0) {
        free(path);
        return io_error;
    }
    // Opening the same empty file again gives the reader an independent,
    // read-only description. Removing its name precedes writing any contents.
    int reader = -1;
    uint64_t extent;
    int status = open_sized_file(path, &reader, &extent, NULL);
    struct stat writer_info, reader_info;
    if (status == 0 && (fstat(original, &writer_info) != 0 || fstat(reader, &reader_info) != 0 ||
                        writer_info.st_dev != reader_info.st_dev || writer_info.st_ino != reader_info.st_ino)) {
        status = io_error;
    }
    if (unlink(path) != 0) {
        status = io_error;
    }
    free(path);
    const int writer = status == 0 ? duplicate_private(original) : -1;
    const int closed = close(original);
    if (writer < 0 || closed != 0) {
        if (reader >= 0) {
            close(reader);
        }
        if (writer >= 0) {
            close(writer);
        }
        return io_error;
    }
    FILE *spool = fdopen(reader, "rb");
    if (spool == NULL) {
        close(reader);
        close(writer);
        return io_error;
    }
    *output = (struct output_transaction){
        .fd = writer, .spool = spool, .retain_candidate = retain_candidate,
    };
    return 0;
}

static int prepare_output(struct output_transaction *output, const char *path, int candidate) {
    if (candidate) {
        return deferred_output.require_candidate ? prepare_spool(output, 1) : bad_data;
    }
    if (deferred_output.path != NULL && deferred_output.path != path) {
        return bad_data;
    }
    if (path == NULL) {
        return stdout_is_writable() ? prepare_spool(output, 0) : io_error;
    }
    static const char suffix[] = ".mizume-output.XXXXXX";
    const char *separator = strrchr(path, '/');
    size_t parent = separator == NULL ? 0 : (size_t)(separator - path) + 1;
    if (parent > SIZE_MAX - sizeof suffix) {
        return no_memory;
    }
    char *temporary = malloc(parent + sizeof suffix);
    if (temporary == NULL) {
        return no_memory;
    }
    memcpy(temporary, path, parent);
    memcpy(temporary + parent, suffix, sizeof suffix);
    int fd = mkstemp(temporary);
    if (fd < 0) {
        free(temporary);
        return io_error;
    }
    *output = (struct output_transaction){.destination = path, .temporary = temporary, .fd = fd};
    return 0;
}

static int write_output(int fd, const unsigned char *data, size_t count) {
    while (count != 0) {
        ssize_t written = write(fd, data, count);
        if (written < 0 && errno == EINTR) {
            continue;
        }
        if (written <= 0) {
            return io_error;
        }
        data += written;
        count -= (size_t)written;
    }
    return 0;
}

static int close_writer(struct output_transaction *output, int status) {
    const int fd = output->fd;
    output->fd = -1;
    if (fd >= 0 && close(fd) != 0 && status == 0) {
        return io_error;
    }
    return status;
}

struct scoped_artifact {
    struct output_transaction output;
    uint64_t length;
    uint64_t max_bytes;
    int status;
};

struct fold_destination {
    const char *path;
    struct scoped_artifact *artifact;
    uint64_t max_output;
    int32_t candidate;
};

static int fold_submits_candidate(const struct fold_destination *destination) {
    return destination != NULL && destination->candidate;
}

static int prepare_fold_output(struct output_transaction *output,
                               const struct fold_destination *destination) {
    struct scoped_artifact *artifact = destination->artifact;
    if (artifact == NULL) {
        return prepare_output(output, destination->path, destination->candidate);
    }
    if (artifact->status != 0) {
        return artifact->status;
    }
    const int fd = artifact->output.fd;
    if (lseek(fd, (off_t)artifact->length, SEEK_SET) != (off_t)artifact->length) {
        artifact->status = io_error;
        return io_error;
    }
    *output = (struct output_transaction){.fd = fd, .append_to = artifact, .start = artifact->length};
    return 0;
}

static uint64_t fold_output_limit(const struct output_transaction *output, uint64_t limit) {
    if (output->append_to != NULL) {
        const uint64_t remaining = output->append_to->max_bytes - output->start;
        if (remaining < limit) {
            return remaining;
        }
    }
    return limit;
}

static int finish_fold_append(const struct output_transaction *output, int status) {
    struct scoped_artifact *artifact = output->append_to;
    const off_t start = (off_t)output->start;
    const int fd = output->fd;
    if (status == 0) {
        const off_t end = lseek(fd, 0, SEEK_END);
        if (end >= start && (uint64_t)end <= artifact->max_bytes) {
            artifact->length = (uint64_t)end;
            return 0;
        }
        status = io_error;
    }
    if (ftruncate(fd, start) != 0 || lseek(fd, start, SEEK_SET) != start) {
        artifact->status = io_error;
    }
    return status;
}

struct scoped_artifact *mizume_artifact_new(uint64_t max_bytes, int32_t *status) {
    struct scoped_artifact *artifact = calloc(1, sizeof(*artifact));
    if (artifact == NULL) {
        *status = no_memory;
        return NULL;
    }
    artifact->max_bytes = max_bytes;
    *status = prepare_spool(&artifact->output, 0);
    if (*status != 0) {
        free(artifact);
        return NULL;
    }
    return artifact;
}

void mizume_artifact_append(struct scoped_artifact *artifact, const unsigned char *data,
                            size_t count) {
    if (artifact->status != 0) {
        return;
    }
    if (count > artifact->max_bytes - artifact->length) {
        artifact->status = bad_data;
        return;
    }
    artifact->status = write_output(artifact->output.fd, data, count);
    if (artifact->status == 0) {
        artifact->length += count;
    }
}

int32_t mizume_artifact_finish(struct scoped_artifact *artifact, uint64_t *length,
                              int32_t *status) {
    artifact->status = close_writer(&artifact->output, artifact->status);
    const int reader = fileno(artifact->output.spool);
    if (reader < 0 && artifact->status == 0) {
        artifact->status = io_error;
    }
    *status = artifact->status;
    if (*status != 0) {
        return -1;
    }
    *length = artifact->length;
    return reader;
}

void mizume_artifact_drop(struct scoped_artifact *artifact) {
    if (artifact != NULL) {
        close_writer(&artifact->output, artifact->status);
        fclose(artifact->output.spool);
        free(artifact);
    }
}

static _Noreturn void report_bad_data(const char *diagnostic) {
    (void)write_output(STDERR_FILENO, (const unsigned char *)diagnostic, strlen(diagnostic));
    mizume_abort(bad_data);
}

static int copy_spool(int fd, int destination) {
    if (lseek(fd, 0, SEEK_SET) < 0) {
        return io_error;
    }
    unsigned char buffer[initial_capacity];
    for (;;) {
        ssize_t count = read(fd, buffer, sizeof(buffer));
        if (count < 0 && errno == EINTR) {
            continue;
        }
        if (count <= 0) {
            return count == 0 ? 0 : io_error;
        }
        int status = write_output(destination, buffer, (size_t)count);
        if (status != 0) {
            return status;
        }
    }
}

#ifdef MIZUME_CHECK_OUTPUT_PATHS
static int check_output_identity(const struct stat *destination, const char *const *inputs,
                                 size_t input_count) {
    for (size_t i = 0; i < input_count; ++i) {
        struct stat input;
        if (stat(inputs[i], &input) != 0) {
            return io_error;
        }
        if (destination != NULL && destination->st_dev == input.st_dev && destination->st_ino == input.st_ino) {
            return aliases_input;
        }
    }
    return 0;
}

static int check_output_path(const char *path, const char *const *inputs,
                             size_t input_count, int regular_destination) {
    struct stat destination;
    const int exists = (regular_destination ? lstat(path, &destination)
                                            : stat(path, &destination)) == 0;
    if (!exists) {
        if (errno != ENOENT) {
            return io_error;
        }
        // Refuse a dangling output link or an entry we could not resolve.
        if (!regular_destination && (lstat(path, &destination) == 0 || errno != ENOENT)) {
            return io_error;
        }
    }
    if (exists && regular_destination && !S_ISREG(destination.st_mode)) {
        return destination_not_regular;
    }
    return check_output_identity(exists ? &destination : NULL, inputs, input_count);
}
#endif

/* Ownership of spool passes to the publication only on success. */
static int retain_candidate(FILE *spool, uint64_t length) {
    FILE *previous = deferred_output.candidate;
    deferred_output.candidate = NULL;
    if (previous != NULL && fclose(previous) != 0) {
        return io_error;
    }
    deferred_output.candidate = spool;
    deferred_output.candidate_size = length;
    return 0;
}

static int finish_output(struct output_transaction *output, int status) {
    if (output->append_to != NULL) {
        return finish_fold_append(output, status);
    }
    status = close_writer(output, status);
    if (output->spool != NULL) {
        const int reader = fileno(output->spool);
        if (status == 0 && output->retain_candidate) {
            struct stat snapshot;
            if (fstat(reader, &snapshot) != 0 || snapshot.st_size < 0) {
                status = io_error;
            } else {
                status = retain_candidate(output->spool, (uint64_t)snapshot.st_size);
                if (status == 0) {
                    return 0;
                }
            }
        } else if (status == 0) {
            status = copy_spool(reader, STDOUT_FILENO);
        }
        if (fclose(output->spool) != 0 && status == 0) {
            status = io_error;
        }
        return status;
    }
    if (status == 0 && deferred_output.path != NULL) {
        /* Keep the latest successful write and its checks until publication. */
        discard_deferred_payload();
        deferred_output.payload = (struct deferred_payload){
            .kind = deferred_staged_file, .file = output->temporary
        };
#ifdef MIZUME_CHECK_OUTPUT_PATHS
        retain_output_checks(output->protected_inputs, output->protected_count,
                             output->regular_destination);
#endif
        return 0;
    }
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    if (status == 0 && (output->protected_count != 0 || output->regular_destination)) {
        status = check_output_path(output->destination, output->protected_inputs,
                                   output->protected_count, output->regular_destination);
    }
#endif
    const int published = finish_named_output(output->temporary, status == 0 ? output->destination : NULL);
    return status == 0 ? published : status;
}

struct read_budget {
    uint64_t per_read;
    uint64_t *remaining;
    struct read_budget *parent;
};

static void preserve_saved_bytes_on_drop(struct bytes *buffer) {
    if (holds_saved_prefix(buffer)) {
        const size_t length = deferred_output.payload.prefix.length;
        struct bytes saved = {0};
        if (length != 0) {
            // Growth after the save can leave much more capacity than the saved prefix needs.
            if (buffer->capacity > initial_capacity && length <= buffer->capacity / 2) {
                unsigned char *prefix = realloc(buffer->data, length);
                if (prefix != NULL) {
                    buffer->data = prefix;
                    buffer->capacity = length;
                }
            }
            saved = (struct bytes){buffer->data, length, buffer->capacity};
            buffer->data = NULL;
        }
        deferred_output.payload = (struct deferred_payload){
            .kind = deferred_saved_bytes, .bytes = saved
        };
    }
}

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

static void copy_saved_bytes(const struct bytes *buffer, size_t length) {
    finish_deferred_file(NULL);
    struct bytes saved = deferred_output.payload.kind == deferred_saved_bytes
        ? deferred_output.payload.bytes : (struct bytes){0};
    saved.len = 0;
    const int status = extend(&saved, buffer->data, length);
    if (status != 0) {
        mizume_abort(status);
    }
    deferred_output.payload = (struct deferred_payload){
        .kind = deferred_saved_bytes, .bytes = saved
    };
}

static void preserve_saved_bytes_on_truncate(const struct bytes *buffer, uint64_t length) {
    if (holds_saved_prefix(buffer) && length < deferred_output.payload.prefix.length) {
        // Appends after a truncation can overwrite the saved prefix.
        copy_saved_bytes(buffer, deferred_output.payload.prefix.length);
    }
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

int32_t mizume_path_is_dash(const char *path) {
    if (path[0] != '-' || path[1] != '\0') {
        return 0;
    }
    /* Explicitly protected paths stay named on the same publication route. */
    const struct publication_inputs *inputs = &deferred_output.inputs;
    for (size_t index = 0; index < inputs->named_count; ++index) {
        if (path == inputs->paths[index]) {
            return 0;
        }
    }
    return 1;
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

#ifdef MIZUME_CHECK_OUTPUT_PATHS
/* The compiler restricts these reads to paths originating in process arguments. */
static void record_completed_input(const char *path) {
    struct publication_inputs *inputs = &deferred_output.inputs;
    if (!inputs->observe_reads || path == NULL || path == deferred_output.path) {
        return;
    }
    for (size_t slot = 0; slot < inputs->count; ++slot) {
        if (inputs->paths[slot] == path) {
            return;
        }
    }
    if (inputs->count == inputs->capacity) {
        mizume_abort(io_error);
    }
    inputs->paths[inputs->count++] = path;
}
#endif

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

typedef void (*fold_chunk)(void *, const unsigned char *, size_t);
typedef int32_t (*fold_update)(void *, const unsigned char *, size_t);
typedef void (*fold_merge)(void *, const uint32_t *, size_t, const void *);

struct fold_schedule {
    uint32_t lanes;
    uint32_t grain;
    uint32_t summary_words;
    uint32_t matrix_count;
    const uint32_t *columns;
    fold_chunk summarize;
    fold_merge merge;
};

enum { fold_width = 32, fold_size_bits = sizeof(size_t) * 8, fold_max_lanes = 4 };
typedef uint32_t fold_matrix[fold_width];

struct fold_workspace {
    uint32_t *summaries;
    fold_matrix *powers;
};

#ifdef MIZUME_FILE_PARALLEL
static uint32_t fold_apply_matrix(const fold_matrix columns, uint32_t value) {
    uint32_t result = 0;
    for (size_t bit = 0; value != 0; ++bit, value >>= 1) {
        if (value & 1) {
            result ^= columns[bit];
        }
    }
    return result;
}

static void fold_powers(fold_matrix *powers, const uint32_t *columns) {
    memcpy(powers[0], columns, sizeof(fold_matrix));
    for (size_t bit = 1; bit < fold_size_bits; ++bit) {
        const uint32_t *previous = powers[bit - 1];
        for (size_t column = 0; column < fold_width; ++column) {
            powers[bit][column] = fold_apply_matrix(previous, previous[column]);
        }
    }
}

uint32_t mizume_fold_linear(const void *workspace, uint32_t matrix, uint32_t state, size_t count) {
    const fold_matrix *powers = (const fold_matrix *)workspace + matrix * (size_t)fold_size_bits;
    for (size_t bit = 0; count != 0; ++bit, count >>= 1) {
        if (count & 1) {
            state = fold_apply_matrix(powers[bit], state);
        }
    }
    return state;
}

struct fold_copy_layout {
    uint32_t modes;
    uint32_t words;
    fold_chunk scan;
    fold_chunk tail;
};

// A summary maps each word to one incoming word plus a wrapping offset.
// The extra source index represents a constant, with no incoming word.
static void copy_compose(uint32_t *summary, const uint32_t *step, uint32_t words) {
    const size_t width = 1 + (size_t)words * 2;
    uint32_t next[width];
    next[0] = step[0];
    for (size_t field = 0; field < words; ++field) {
        const size_t slot = 1 + field * 2;
        const size_t source = step[slot];
        const uint32_t offset = step[slot + 1];
        if (source == words) {
            next[slot] = (uint32_t)source;
            next[slot + 1] = offset;
        } else {
            const size_t previous = 1 + source * 2;
            next[slot] = summary[previous];
            next[slot + 1] = summary[previous + 1] + offset;
        }
    }
    memcpy(summary, next, width * sizeof(uint32_t));
}

static void copy_identity(uint32_t *summary, uint32_t initial, uint32_t words) {
    summary[0] = initial;
    for (uint32_t field = 0; field < words; ++field) {
        summary[1 + field * 2] = field;
        summary[2 + field * 2] = 0;
    }
}

void mizume_fold_copy_summary(uint32_t *destination, const uint8_t *data, size_t length,
                              const struct fold_copy_layout *layout) {
    const size_t width = 1 + (size_t)layout->words * 2;
    const size_t prefix = length <= 32 ? length : 32;
    // The compiler bounds both dimensions before emitting a schedule.
    uint32_t endings[layout->modes][width];
    unsigned char cached[layout->modes];
    memset(cached, 0, sizeof(cached));
    for (uint32_t initial = 0; initial < layout->modes; ++initial) {
        uint32_t *summary = destination + (size_t)initial * width;
        copy_identity(summary, initial, layout->words);
        layout->scan(summary, data, prefix);
        if (prefix != length) {
            const uint32_t mode = summary[0];
            uint32_t *tail = endings[mode];
            if (!cached[mode]) {
                copy_identity(tail, mode, layout->words);
                // A generated tail can use the preceding bytes in the same prefix.
                fold_chunk scan = layout->tail == NULL ? layout->scan : layout->tail;
                scan(tail, data + prefix, length - prefix);
                cached[mode] = 1;
            }
            copy_compose(summary, tail, layout->words);
        }
    }
}

struct fold_part {
    fold_chunk summarize;
    const unsigned char *bytes;
    size_t count;
    uint32_t *summary;
};

static void *fold_summarize(void *data) {
    struct fold_part *part = data;
    part->summarize(part->summary, part->bytes, part->count);
    return NULL;
}

static int fold_prepare(const struct fold_schedule *schedule, struct fold_workspace *workspace,
                        size_t window) {
    const uint32_t minimum = schedule->lanes == 1 ? 1 : 2;
    if (schedule->lanes == 0 || schedule->lanes > fold_max_lanes || schedule->grain == 0
        || window / schedule->grain < minimum || schedule->summary_words == 0) {
        return 0;
    }
    const size_t matrix_bytes = sizeof(fold_matrix) * fold_size_bits;
    const size_t word_bytes = sizeof(uint32_t) * schedule->lanes;
    if (schedule->summary_words > SIZE_MAX / word_bytes
        || schedule->matrix_count > SIZE_MAX / matrix_bytes) {
        return 0;
    }
    workspace->summaries = malloc(schedule->summary_words * word_bytes);
    if (workspace->summaries == NULL) {
        return 0;
    }
    if (schedule->matrix_count != 0) {
        workspace->powers = malloc(schedule->matrix_count * matrix_bytes);
        if (workspace->powers == NULL) {
            free(workspace->summaries);
            workspace->summaries = NULL;
            return 0;
        }
        for (size_t i = 0; i < schedule->matrix_count; ++i) {
            fold_powers(workspace->powers + i * fold_size_bits, schedule->columns + i * fold_width);
        }
    }
    return 1;
}

static void fold_join_parts(void *state, const unsigned char *chunk, size_t length, size_t lanes,
                            const struct fold_schedule *schedule, const struct fold_workspace *workspace) {
    struct fold_part parts[fold_max_lanes] = {0};
    pthread_t threads[fold_max_lanes];
    int started[fold_max_lanes] = {0};
    size_t start = 0;
    for (size_t lane = 0; lane < lanes; ++lane) {
        size_t count = length / lanes + (lane < length % lanes);
        parts[lane] = (struct fold_part){
            .summarize = schedule->summarize,
            .bytes = chunk + start,
            .count = count,
            .summary = workspace->summaries + lane * schedule->summary_words,
        };
        start += count;
        if (lane != 0) {
            started[lane] = pthread_create(&threads[lane], NULL, fold_summarize, &parts[lane]) == 0;
        }
    }
    for (size_t lane = 0; lane < lanes; ++lane) {
        if (started[lane]) {
            if (pthread_join(threads[lane], NULL) != 0) {
                mizume_abort(io_error);
            }
        } else {
            fold_summarize(&parts[lane]);
        }
        schedule->merge(state, parts[lane].summary, parts[lane].count, workspace->powers);
    }
}
#endif

static _Bool fold_apply(void *state, fold_update apply, const unsigned char *chunk, size_t length,
                       const struct fold_schedule *schedule, const struct fold_workspace *workspace) {
#ifdef MIZUME_FILE_PARALLEL
    if (schedule != NULL) {
        size_t lanes = length / schedule->grain;
        if (lanes > schedule->lanes) {
            lanes = schedule->lanes;
        }
        if (lanes > 1) {
            fold_join_parts(state, chunk, length, lanes, schedule, workspace);
            return 0;
        }
        if (lanes == 1 && schedule->lanes == 1) {
            schedule->summarize(workspace->summaries, chunk, length);
            schedule->merge(state, workspace->summaries, length, workspace->powers);
            return 0;
        }
    }
#else
    (void)schedule;
    (void)workspace;
#endif
    return apply(state, chunk, length) != 0;
}

static size_t fold_window(size_t capacity, size_t limit) {
    return capacity > limit ? (limit == 0 ? 1 : limit) : capacity;
}

struct input_scan {
    int status;
    int completed;
};

static void protect_candidate_input(int candidate, const char *path, struct input_scan input) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    if (candidate && input.completed) {
        record_completed_input(path);
    }
#else
    (void)candidate;
    (void)path;
    (void)input;
#endif
}

/* Visit bytes from a stream before waiting for a full window. */
static struct input_scan scan_fold(struct fold_reader *reader, size_t window,
                     void *state, fold_update apply, const struct fold_schedule *schedule) {
    int status = 0;
    int eof = 0;
    unsigned char *chunk = malloc(window);
    if (chunk == NULL) {
        close_fold_reader(reader);
        return (struct input_scan){.status = no_memory};
    }
    struct fold_workspace workspace = {0};
#ifdef MIZUME_FILE_PARALLEL
    if (schedule != NULL && !fold_prepare(schedule, &workspace, window)) {
        schedule = NULL;
    }
#endif
    size_t consumed = 0;
    size_t used = 0;
    while (status == 0) {
        size_t count = 0;
        const size_t remaining = reader->limit - consumed;
        const size_t capacity = reader->stream ? fold_window(window, remaining) : window - used;
        status = read_fold_window(reader, chunk + used, capacity, remaining, &count);
        consumed += count;
        if (status != 0 || count == 0) {
            eof = status == 0;
            break;
        }
        used += count;
        if (reader->stream || used == window) {
            const size_t length = used;
            used = 0;
            if (fold_apply(state, apply, chunk, length, schedule, &workspace)) {
                break;
            }
        }
    }
    if (!close_fold_reader(reader) && status == 0) {
        status = io_error;
    }
    if (status == 0 && used != 0) {
        fold_apply(state, apply, chunk, used, schedule, &workspace);
    }
    free(workspace.powers);
    free(workspace.summaries);
    free(chunk);
    charge_budget(reader->budget, consumed);
    return (struct input_scan){.status = status, .completed = status == 0 && eof};
}

int32_t mizume_file_fold_status(const char *path, struct read_budget *budget,
                                const struct fold_input_range *range, void *state,
                                fold_update apply, uint32_t capacity,
                                const struct fold_schedule *schedule) {
    struct fold_reader reader;
    const int status = open_fold_reader(path, budget, range, &reader);
    if (status != 0) {
        return status;
    }
    return scan_fold(&reader, fold_window(capacity, reader.limit), state, apply, schedule).status;
}

void mizume_file_fold(const char *path, struct read_budget *budget,
                      const struct fold_input_range *range, void *state,
                      fold_update apply, uint32_t capacity, const struct fold_schedule *schedule) {
    const int status = mizume_file_fold_status(path, budget, range, state, apply, capacity, schedule);
    if (status != 0) {
        mizume_abort(status);
    }
}

typedef int32_t (*block_update)(void *, const unsigned char *, size_t, int32_t, unsigned char *);
typedef uint64_t (*block_request)(void *);
typedef uint32_t (*block_frame_width)(const unsigned char *);

enum block_shape { fixed_block, requested_block, stamped_block };

struct block_writer {
    int fd;
    uint64_t remaining;
    int status;
};

static int write_block_output(struct block_writer *writer, const unsigned char *data, size_t length) {
    if (length > writer->remaining) {
        writer->status = bad_data;
    } else {
        writer->status = write_output(writer->fd, data, length);
        writer->remaining -= length;
    }
    return writer->status;
}

struct block_scan {
    void *state;
    block_update apply;
    block_request request;
    block_frame_width frame_width;
    unsigned char *pending;
    unsigned char *encoded;
    size_t encoded_width;
    struct block_writer *writer;
    size_t used;
    size_t width;
    size_t capacity;
    size_t remaining;
    int status;
    int stopped;
};

static inline void visit_block(struct block_scan *scan, const unsigned char *data,
                               size_t size, enum block_shape shape) {
    const int complete = shape != requested_block || scan->remaining == size;
    scan->remaining = shape == requested_block ? scan->remaining - size
        : shape == fixed_block ? scan->width : 0;
    const int32_t result = scan->apply(scan->state, data, size, complete, scan->encoded);
    /* A negative result means decoding failed before the state update. */
    if (result < 0) {
        scan->status = bad_data;
    }
    scan->stopped = result != 0;
    if (!scan->stopped && scan->encoded != NULL) {
        scan->stopped = write_block_output(scan->writer, scan->encoded, scan->encoded_width) != 0;
    }
}

static inline int32_t scan_block_window(struct block_scan *scan, const unsigned char *data,
                                        size_t length, enum block_shape shape) {
    while (length != 0 && !scan->stopped) {
        if (shape == requested_block && scan->remaining == 0) {
            const uint64_t next = scan->request(scan->state);
            if (next == 0 || next > UINT32_MAX) {
                scan->status = bad_data;
                return 1;
            }
            scan->remaining = (size_t)next;
        }
        if (shape == stamped_block && scan->remaining == 0) {
            const size_t stamp_bytes = 4;
            const unsigned char *stamp = data;
            if (scan->used != 0 || length < stamp_bytes) {
                /* A split stamp is the beginning of the same pending frame. */
                const size_t missing = stamp_bytes - scan->used;
                const size_t taken = missing < length ? missing : length;
                memcpy(scan->pending + scan->used, data, taken);
                scan->used += taken;
                data += taken;
                length -= taken;
                if (scan->used < stamp_bytes) {
                    break;
                }
                stamp = scan->pending;
            }
            const size_t width = scan->frame_width(stamp);
            if (width < stamp_bytes || width > scan->capacity) {
                scan->status = bad_data;
                return 1;
            }
            scan->remaining = width;
        }
        const size_t piece = shape == requested_block && scan->remaining > scan->capacity
            ? scan->capacity : scan->remaining;
        const size_t missing = piece - scan->used;
        const size_t taken = missing < length ? missing : length;
        if (scan->used == 0 && taken == piece) {
            visit_block(scan, data, piece, shape);
        } else {
            if (taken != 0) {
                memcpy(scan->pending + scan->used, data, taken);
            }
            scan->used += taken;
            if (scan->used == piece) {
                visit_block(scan, scan->pending, piece, shape);
                scan->used = 0;
            }
        }
        data += taken;
        length -= taken;
    }
    return scan->stopped;
}

static int32_t scan_fixed_blocks(void *context, const unsigned char *data, size_t length) {
    return scan_block_window(context, data, length, fixed_block);
}

static int32_t scan_requested_blocks(void *context, const unsigned char *data, size_t length) {
    return scan_block_window(context, data, length, requested_block);
}

static int32_t scan_stamped_blocks(void *context, const unsigned char *data, size_t length) {
    return scan_block_window(context, data, length, stamped_block);
}

struct block_output_plan {
    int32_t (*accept)(void *);
    int32_t (*finalize)(void *, unsigned char *, size_t, unsigned char *, size_t,
                        unsigned char *, size_t *);
    uint32_t prefix_window;
    int32_t patches_suffix;
    uint32_t end_capacity;
    int32_t report_rejection;
    uint32_t encoded_width;
};

static inline int32_t scan_blocks_and_copy(void *context, const unsigned char *data, size_t length,
                                            enum block_shape shape) {
    struct block_scan *scan = context;
    if (scan_block_window(scan, data, length, shape)) {
        return 1;
    }
    return scan->encoded == NULL && write_block_output(scan->writer, data, length) != 0;
}

static int32_t scan_fixed_blocks_and_copy(void *context, const unsigned char *data, size_t length) {
    return scan_blocks_and_copy(context, data, length, fixed_block);
}

static int32_t scan_requested_blocks_and_copy(void *context, const unsigned char *data, size_t length) {
    return scan_blocks_and_copy(context, data, length, requested_block);
}

static int32_t scan_stamped_blocks_and_copy(void *context, const unsigned char *data, size_t length) {
    return scan_blocks_and_copy(context, data, length, stamped_block);
}

static int finalize_block_output(const struct block_output_plan *plan, void *state, int fd, off_t start,
                               const struct bytes *prefix, const struct bytes *suffix,
                               uint64_t remaining) {
    size_t patch_length = prefix != NULL ? prefix->len : 0;
    if (patch_length > plan->prefix_window) {
        patch_length = plan->prefix_window;
    }

    const size_t suffix_length = suffix != NULL ? suffix->len : 0;
    const size_t suffix_patch_length = plan->patches_suffix ? suffix_length : 0;
    unsigned char *workspace = malloc(patch_length + suffix_patch_length + plan->end_capacity + 1);
    if (workspace == NULL) {
        return no_memory;
    }
    if (patch_length != 0) {
        memcpy(workspace, prefix->data, patch_length);
    }
    unsigned char *patched_suffix = workspace + patch_length;
    if (suffix_patch_length != 0) {
        memcpy(patched_suffix, suffix->data, suffix_patch_length);
    }
    unsigned char *ending = patched_suffix + suffix_patch_length;
    size_t emitted = 0;
    int status = plan->finalize(state, workspace, patch_length, patched_suffix,
                                suffix_patch_length, ending, &emitted);
    if (status == 0 && (emitted > plan->end_capacity || emitted > remaining)) {
        status = bad_data;
    }
    if (status == 0 && suffix_length != 0) {
        const unsigned char *data = plan->patches_suffix ? patched_suffix : suffix->data;
        status = write_output(fd, data, suffix_length);
    }
    if (status == 0) {
        status = write_output(fd, ending, emitted);
    }
    if (status == 0 && patch_length != 0 && memcmp(workspace, prefix->data, patch_length) != 0) {
        status = lseek(fd, start, SEEK_SET) == start ? write_output(fd, workspace, patch_length) : io_error;
    }
    free(workspace);
    return status;
}

static int read_blocks(const char *path, struct read_budget *budget,
                       const struct fold_input_range *range, void *state,
                       block_update apply, uint32_t capacity, uint32_t width, uint32_t prefix,
                       const struct fold_destination *destination,
                       const struct block_output_plan *plan, block_request request,
                       block_frame_width frame_width,
                       const struct bytes *copy_prefix, const struct bytes *copy_suffix) {
    const size_t prefix_length = copy_prefix != NULL ? copy_prefix->len : 0;
    const size_t suffix_length = copy_suffix != NULL ? copy_suffix->len : 0;
    uint64_t output_limit = destination != NULL ? destination->max_output : 0;
    if (prefix_length > output_limit || suffix_length > output_limit - prefix_length) {
        return bad_data;
    }
    struct fold_reader reader;
    int status = open_fold_reader(path, budget, range, &reader);
    if (status != 0) {
        return status;
    }
    const size_t piece_capacity = prefix > width ? prefix : width;
    const size_t encoded_width = plan != NULL ? plan->encoded_width : 0;
    unsigned char *pending = malloc(piece_capacity);
    unsigned char *encoded = encoded_width != 0 ? malloc(encoded_width) : NULL;
    if (pending == NULL || (encoded_width != 0 && encoded == NULL)) {
        close_fold_reader(&reader);
        free(pending);
        free(encoded);
        return no_memory;
    }
    struct output_transaction output;
    if (plan != NULL) {
        status = prepare_fold_output(&output, destination);
        if (status != 0) {
            close_fold_reader(&reader);
            free(pending);
            free(encoded);
            return status;
        }
        output_limit = fold_output_limit(&output, output_limit);
        if (prefix_length > output_limit || suffix_length > output_limit - prefix_length) {
            close_fold_reader(&reader);
            free(pending);
            free(encoded);
            return finish_output(&output, bad_data);
        }
    }
    struct block_writer writer = {0};
    struct block_scan scan = {
        .state = state, .apply = apply, .request = request, .frame_width = frame_width,
        .pending = pending, .encoded = encoded, .encoded_width = encoded_width,
        .writer = plan != NULL ? &writer : NULL,
        .width = width, .capacity = piece_capacity,
        .remaining = request != NULL || frame_width != NULL ? 0 : (prefix != 0 ? prefix : width),
    };
    if (plan != NULL) {
        writer.fd = output.fd;
        writer.remaining = output_limit - prefix_length - suffix_length;
        if (prefix_length != 0) {
            status = write_output(output.fd, copy_prefix->data, prefix_length);
            if (status != 0) {
                close_fold_reader(&reader);
                free(pending);
                free(encoded);
                return finish_output(&output, status);
            }
        }
    }
    const fold_update visit = frame_width != NULL
        ? (plan != NULL ? scan_stamped_blocks_and_copy : scan_stamped_blocks)
        : request != NULL
            ? (plan != NULL ? scan_requested_blocks_and_copy : scan_requested_blocks)
            : (plan != NULL ? scan_fixed_blocks_and_copy : scan_fixed_blocks);
    const struct input_scan input = scan_fold(&reader, fold_window(capacity, reader.limit),
        &scan, visit, NULL);
    protect_candidate_input(fold_submits_candidate(destination), path, input);
    status = input.status;
    if (status == 0) {
        status = writer.status != 0 ? writer.status : scan.status;
        if (status == 0 && !scan.stopped && scan.used != 0) {
            if (frame_width != NULL) {
                status = bad_data;
            } else {
                scan.stopped = apply(state, pending, scan.used, 0, NULL) != 0;
            }
        }
        if (status == 0 && plan != NULL
                && (scan.stopped || (plan->accept != NULL && !plan->accept(state)))) {
            status = plan->report_rejection ? -1 : bad_data;
        }
        if (status == 0 && plan != NULL && plan->finalize != NULL) {
            status = finalize_block_output(plan, state, output.fd, (off_t)output.start, copy_prefix, copy_suffix,
                                           writer.remaining);
        } else if (status == 0 && suffix_length != 0) {
            status = write_output(output.fd, copy_suffix->data, suffix_length);
        }
    }
    free(pending);
    free(encoded);
    return plan != NULL ? finish_output(&output, status) : status;
}

int32_t mizume_file_blocks(const char *path, struct read_budget *budget,
                           const struct fold_input_range *range, void *state,
                           block_update apply, uint32_t capacity, uint32_t width,
                           uint32_t prefix, int32_t exit_on_failure,
                           const struct fold_destination *destination,
                           const struct block_output_plan *plan, block_request request,
                           block_frame_width frame_width,
                           const struct bytes *copy_prefix, const struct bytes *copy_suffix) {
    int status = read_blocks(path, budget, range, state, apply, capacity, width, prefix, destination, plan,
                             request, frame_width, copy_prefix, copy_suffix);
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

typedef size_t (*line_finder)(void *, const unsigned char *, size_t);

struct line_boundary {
    line_finder find;
    void *state;
};

enum line_flags { line_present = 1, line_terminated = 2, line_assembled = 4 };

struct line_view {
    const unsigned char *data;
    size_t length;
    int32_t flags;
};

struct line_assembly {
    struct bytes pending;
    size_t maximum;
};

static int assemble_line(struct line_assembly *assembly, struct line_boundary boundary,
                         const unsigned char **data, size_t *length, struct line_view *line) {
    size_t count;
    if (boundary.find == NULL) {
        const unsigned char *lf = memchr(*data, '\n', *length);
        count = lf == NULL ? *length : (size_t)(lf - *data);
    } else {
        count = boundary.find(boundary.state, *data, *length);
        if (count > *length || (count < *length && (*data)[count] != '\n')) {
            return bad_data;
        }
    }
    const int terminated = count < *length;
    struct bytes *pending = &assembly->pending;
    if (count > assembly->maximum - pending->len) {
        return bad_data;
    }
    if (!terminated || pending->len != 0) {
        int status = extend(pending, *data, count);
        if (status != 0) {
            return status;
        }
        if (terminated) {
            *line = (struct line_view){pending->data, pending->len, line_present | line_terminated | line_assembled};
            pending->len = 0;
        }
    } else {
        *line = (struct line_view){*data, count, line_present | line_terminated};
    }
    *data += count + (size_t)terminated;
    *length -= count + (size_t)terminated;
    return 0;
}

static struct line_view last_line(struct line_assembly *assembly) {
    struct bytes *pending = &assembly->pending;
    if (pending->len == 0) {
        return (struct line_view){0};
    }
    struct line_view line = {pending->data, pending->len, line_present | line_assembled};
    pending->len = 0;
    return line;
}

struct line_cursor {
    struct line_assembly assembly;
    struct fold_reader reader;
    unsigned char *window;
    unsigned char *spare_window;
    struct bytes spare_pending;
    const unsigned char *unread;
    size_t count;
    size_t capacity;
    size_t remaining;
    int eof;
};

static int init_line_cursor(struct line_cursor *cursor, struct fold_reader reader,
                            uint32_t capacity, uint32_t maximum) {
    cursor->reader = reader;
    cursor->assembly.maximum = maximum;
    cursor->remaining = reader.limit;
    cursor->capacity = fold_window(capacity, reader.limit);
    cursor->window = malloc(cursor->capacity);
    return cursor->window == NULL ? no_memory : 0;
}

static int advance_line_cursor(struct line_cursor *cursor, struct line_boundary boundary,
                               struct line_view *line, int32_t loaned) {
    *line = (struct line_view){0};
    if ((loaned & line_assembled) != 0) {
        struct bytes prior = cursor->assembly.pending;
        cursor->assembly.pending = cursor->spare_pending;
        cursor->spare_pending = prior;
    }
    while (!cursor->eof) {
        if (cursor->count != 0) {
            int status = assemble_line(&cursor->assembly, boundary,
                                       &cursor->unread, &cursor->count, line);
            if (status != 0 || line->flags != 0) {
                return status;
            }
        }
        size_t allowed = cursor->remaining;
        if (cursor->reader.budget != NULL) {
            allowed = available_budget(cursor->reader.budget, allowed);
        }
        if ((loaned & (line_present | line_assembled)) == line_present) {
            // An earlier row in the old window is still borrowed by the next step.
            if (cursor->spare_window == NULL) {
                cursor->spare_window = malloc(cursor->capacity);
                if (cursor->spare_window == NULL) {
                    return no_memory;
                }
            }
            unsigned char *prior = cursor->window;
            cursor->window = cursor->spare_window;
            cursor->spare_window = prior;
            loaned = 0;
        }
        const size_t window = cursor->reader.stream ? fold_window(cursor->capacity, allowed) : cursor->capacity;
        int status = read_fold_window(&cursor->reader, cursor->window, window, allowed, &cursor->count);
        cursor->remaining -= cursor->count;
        charge_budget(cursor->reader.budget, cursor->count);
        if (status != 0) {
            return status;
        }
        cursor->unread = cursor->window;
        if (cursor->count == 0) {
            cursor->eof = 1;
            *line = last_line(&cursor->assembly);
        }
    }
    return 0;
}

static struct input_scan finish_line_cursor(struct line_cursor *cursor, int status) {
    const int closed = close_fold_reader(&cursor->reader);
    if (!closed && status == 0) {
        status = io_error;
    }
    free(cursor->assembly.pending.data);
    free(cursor->spare_pending.data);
    free(cursor->window);
    free(cursor->spare_window);
    return (struct input_scan){.status = status, .completed = closed && cursor->eof};
}

struct line_observation {
    const struct line_view *previous;
    uint64_t ordinal;
};

typedef int32_t (*line_visitor)(void *, const unsigned char *, size_t, int32_t,
                                const struct line_observation *);

static struct input_scan read_cursor_lines(struct fold_reader reader, uint32_t capacity,
                             uint32_t maximum, void *context, line_visitor visit,
                             struct line_boundary boundary, int32_t history) {
    struct line_cursor cursor = {0};
    int status = init_line_cursor(&cursor, reader, capacity, maximum);
    struct line_view row = {0};
    int32_t decision = 0;
    struct line_observation observation = {0};
    while (status == 0 && decision == 0) {
        const struct line_view previous = row;
        status = advance_line_cursor(&cursor, boundary, &row, history ? previous.flags : 0);
        if (status != 0 || row.flags == 0) {
            break;
        }
        observation.previous = history ? &previous : NULL;
        ++observation.ordinal;
        decision = visit(context, row.data, row.length,
                         (row.flags & line_terminated) != 0, &observation);
    }
    struct input_scan input = finish_line_cursor(&cursor, status);
    if (input.status == 0 && decision != 1) {
        input.status = decision;
    }
    return input;
}

struct line_scan {
    void *context;
    line_visitor visit;
    struct line_boundary boundary;
    struct line_assembly assembly;
    struct line_observation observation;
    int32_t result;
};

static int32_t scan_lines(void *context, const unsigned char *data, size_t length) {
    struct line_scan *scan = context;
    while (length != 0) {
        struct line_view line = {0};
        scan->result = assemble_line(&scan->assembly, scan->boundary, &data, &length, &line);
        if (scan->result == 0 && line.flags != 0) {
            ++scan->observation.ordinal;
            scan->result = scan->visit(scan->context, line.data, line.length, 1, &scan->observation);
        }
        if (scan->result != 0) {
            return 1;
        }
    }
    return 0;
}

static struct input_scan read_lines(struct fold_reader *reader, uint32_t capacity,
                      uint32_t maximum, void *context, line_visitor visit,
                      struct line_boundary boundary, int32_t history) {
    if (history != 0 || reader->stream) {
        return read_cursor_lines(*reader, capacity, maximum, context, visit, boundary, history);
    }
    struct line_scan scan = {context, visit, boundary, {{0}, maximum}, {0}, 0};
    struct input_scan input = scan_fold(reader, fold_window(capacity, reader->limit), &scan, scan_lines, NULL);
    if (input.status == 0 && scan.result == 0) {
        struct line_view line = last_line(&scan.assembly);
        if (line.flags != 0) {
            ++scan.observation.ordinal;
            scan.result = visit(context, line.data, line.length, 0, &scan.observation);
        }
    }
    free(scan.assembly.pending.data);
    if (input.status == 0 && scan.result != 1) {
        input.status = scan.result;
    }
    return input;
}

int32_t mizume_file_lines(const char *path, struct read_budget *budget,
                          const struct fold_input_range *range, void *state,
                          line_visitor apply, uint32_t capacity, uint32_t maximum,
                          line_finder boundary, int32_t exit_on_failure, int32_t history) {
    struct fold_reader reader;
    int status = open_fold_reader(path, budget, range, &reader);
    if (status == 0) {
        status = read_lines(&reader, capacity, maximum, state, apply,
                            (struct line_boundary){boundary, state}, history).status;
    }
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

struct line_range {
    uint64_t start;
    uint64_t end;
};

struct output_window;

struct line_fragment {
    const unsigned char *data;
    size_t length;
};

union line_selection_result {
    struct line_range range;
    struct line_fragment key;
};

struct line_selection_plan {
    int32_t (*apply)(void *, const unsigned char *, size_t, int32_t, union line_selection_result *,
                     struct output_window *, const struct line_observation *);
    int32_t (*finish)(const void *);
    const unsigned char *replacement;
    size_t replacement_length;
    int32_t has_range;
    const struct line_fragment *ordinal;
    uint32_t stdout_frame_max;
};

enum line_action { skip_line, select_range, keep_whole_line, parts_written, select_key };

struct line_counts {
    uint64_t kept;
    uint64_t skipped;
};

enum line_fallback_phase { fallback_pending, fallback_provisional, fallback_disabled };

struct output_window {
    int fd;
    struct line_counts *counts;
    enum line_fallback_phase fallback_phase;
    off_t fallback_start;
    uint64_t fallback_kept;
    uint64_t remaining;
    size_t used;
    size_t frame_max;
    unsigned char buffer[initial_capacity];
};

static int flush_output_window(struct output_window *output) {
    int status = write_output(output->fd, output->buffer, output->used);
    output->used = 0;
    return status;
}

int32_t mizume_line_fallback(struct output_window *output, int32_t disabled) {
    if (output->fallback_phase == fallback_disabled) {
        return 0;
    }
    if (disabled) {
        if (output->fallback_phase == fallback_provisional) {
            output->used = 0;
            const off_t start = output->fallback_start;
            if (ftruncate(output->fd, start) != 0 || lseek(output->fd, start, SEEK_SET) != start) {
                return io_error;
            }
            if (output->counts != NULL) {
                output->counts->kept -= output->fallback_kept;
                output->counts->skipped += output->fallback_kept;
            }
        }
        output->fallback_phase = fallback_disabled;
        return 0;
    }
    if (output->fallback_phase == fallback_pending) {
        const int status = flush_output_window(output);
        if (status != 0) {
            return status;
        }
        output->fallback_start = lseek(output->fd, 0, SEEK_CUR);
        if (output->fallback_start < 0) {
            return io_error;
        }
        output->fallback_phase = fallback_provisional;
    }
    return 1;
}

static int append_output_window(struct output_window *output, const unsigned char *data, size_t count) {
    if (output->frame_max == 0) {
        if (count > sizeof(output->buffer) - output->used) {
            int status = flush_output_window(output);
            if (status != 0) {
                return status;
            }
        }
        if (count >= sizeof(output->buffer)) {
            return write_output(output->fd, data, count);
        }
    }
    if (count != 0) {
        memcpy(output->buffer + output->used, data, count);
        output->used += count;
    }
    return 0;
}

static int reserve_output_window(struct output_window *output, size_t count) {
    if (count > output->remaining ||
        (output->frame_max != 0 && count > output->frame_max - output->used)) {
        return bad_data;
    }
    output->remaining -= count;
    return 0;
}

int32_t mizume_line_append_bytes(struct output_window *output, const unsigned char *data, size_t count) {
    int status = reserve_output_window(output, count);
    return status == 0 ? append_output_window(output, data, count) : status;
}

enum { max_decimal_bytes = 20 };

static unsigned char *format_size(unsigned char *end, uint64_t value) {
    do {
        *--end = (unsigned char)('0' + value % 10);
        value /= 10;
    } while (value != 0);
    return end;
}

static unsigned char *format_i64(unsigned char *end, int64_t value) {
    if (value >= 0) {
        return format_size(end, (uint64_t)value);
    }
    // Compute the magnitude in unsigned arithmetic, including INT64_MIN.
    unsigned char *start = format_size(end, 0 - (uint64_t)value);
    *--start = '-';
    return start;
}

int32_t mizume_line_append_size(struct output_window *output, uint64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_size(end, value);
    return mizume_line_append_bytes(output, data, (size_t)(end - data));
}

int32_t mizume_line_append_i64(struct output_window *output, int64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_i64(end, value);
    return mizume_line_append_bytes(output, data, (size_t)(end - data));
}

static int append_output_lf(struct output_window *output) {
    static const unsigned char lf = '\n';
    return append_output_window(output, &lf, 1);
}

struct line_selection {
    void *state;
    const struct line_selection_plan *plan;
    int writes_output;
    unsigned char digits[max_decimal_bytes];
    size_t digit_length;
    struct output_window output;
};

static int32_t select_line(void *context, const unsigned char *data, size_t length, int32_t terminated,
                           const struct line_observation *observation) {
    struct line_selection *selection = context;
    const struct line_selection_plan *plan = selection->plan;
    union line_selection_result result;
    struct output_window *output = &selection->output;
    int32_t action = plan->apply(selection->state, data, length, terminated, &result,
                                 selection->writes_output ? output : NULL, observation);
    if (action == skip_line) {
        if (output->counts != NULL) {
            ++output->counts->skipped;
        }
        return 0;
    }
    if (action == parts_written) {
        length = 0;
    } else if (action != select_range && action != keep_whole_line) {
        return action;
    }
    const unsigned char *suffix = NULL;
    size_t suffix_length = 0;
    size_t replacement_length = 0;
    if (action == select_range && plan->has_range != 0) {
        const struct line_range range = result.range;
        if (range.start > range.end || range.end > length) {
            return bad_data;
        }
        if (plan->replacement == NULL) {
            data += (size_t)range.start;
            length = (size_t)(range.end - range.start);
        } else {
            suffix = data + (size_t)range.end;
            suffix_length = length - (size_t)range.end;
            length = (size_t)range.start;
            replacement_length = plan->replacement_length;
        }
    }
    const size_t count = length + replacement_length + suffix_length + (size_t)terminated;
    int status = reserve_output_window(output, count);
    if (status == 0) {
        status = append_output_window(output, data, length);
    }
    if (status == 0 && replacement_length != 0) {
        status = append_output_window(output, plan->replacement, replacement_length);
    }
    if (status == 0 && suffix_length != 0) {
        status = append_output_window(output, suffix, suffix_length);
    }
    if (status == 0 && terminated != 0) {
        status = append_output_lf(output);
    }
    if (status == 0 && output->counts != NULL) {
        ++output->counts->kept;
        if (output->fallback_phase == fallback_provisional) {
            ++output->fallback_kept;
        }
    }
    return status;
}

static int32_t reply_to_line(void *context, const unsigned char *data, size_t length, int32_t terminated,
                             const struct line_observation *observation) {
    if (terminated == 0) {
        return bad_data;
    }
    const int status = select_line(context, data, length, terminated, observation);
    if (status != 0) {
        return status;
    }
    struct line_selection *selection = context;
    struct output_window *output = &selection->output;
    if (output->used == 0 || output->buffer[output->used - 1] != '\n' ||
        memchr(output->buffer, '\n', output->used - 1) != NULL) {
        return bad_data;
    }
    return flush_output_window(output);
}

static int32_t select_ordinal_line(void *context, const unsigned char *data, size_t length,
                                   int32_t terminated, const struct line_observation *observation) {
    (void)observation;
    struct line_selection *selection = context;
    unsigned char *digits = selection->digits;
    size_t at = max_decimal_bytes - 1;
    if (selection->digit_length == 0) {
        selection->digit_length = 1;
        digits[at] = '0';
    }
    const size_t start = max_decimal_bytes - selection->digit_length;
    while (digits[at] == '9') {
        digits[at] = '0';
        if (at == start) {
            // The input budget bounds the number of rows well below 10^20.
            if (at == 0) {
                return bad_data;
            }
            digits[--at] = '0';
            ++selection->digit_length;
            break;
        }
        --at;
    }
    ++digits[at];

    const struct line_fragment *literals = selection->plan->ordinal;
    static const unsigned char lf = '\n';
    const size_t digit_length = selection->digit_length;
    const struct line_fragment fragments[] = {
        literals[0],
        {digits + max_decimal_bytes - digit_length, digit_length},
        literals[1],
        {data, length},
        literals[2],
        {&lf, (size_t)terminated},
    };
    const size_t total = literals[0].length + digit_length + literals[1].length + length
        + literals[2].length + (size_t)terminated;
    struct output_window *output = &selection->output;
    int status = reserve_output_window(output, total);
    if (status != 0) {
        return status;
    }

    if (total <= sizeof(output->buffer) - output->used) {
        unsigned char *destination = output->buffer + output->used;
        for (size_t i = 0; i < sizeof fragments / sizeof fragments[0]; ++i) {
            if (fragments[i].length == 1) {
                *destination++ = *fragments[i].data;
            } else if (fragments[i].length != 0) {
                memcpy(destination, fragments[i].data, fragments[i].length);
                destination += fragments[i].length;
            }
        }
        output->used += total;
    } else {
        for (size_t i = 0; status == 0 && i < sizeof fragments / sizeof fragments[0]; ++i) {
            status = append_output_window(output, fragments[i].data, fragments[i].length);
        }
    }
    return status;
}

static int select_lines(const char *path, struct read_budget *budget,
                        const struct fold_input_range *range, void *state,
                        uint32_t capacity, uint32_t maximum,
                        const struct fold_destination *destination,
                        const struct line_selection_plan *plan, struct line_counts *counts,
                        line_finder boundary, int32_t history, int32_t writes_output) {
    struct fold_reader reader;
    int status = open_fold_reader(path, budget, range, &reader);
    if (status != 0) {
        return status;
    }
    struct line_selection selection;
    const int framed = plan->stdout_frame_max != 0;
    struct output_transaction output;
    if (!writes_output) {
        selection.output.fd = -1;
    } else if (framed) {
        if (destination->path != NULL || destination->artifact != NULL || destination->candidate ||
            deferred_output.path != NULL || plan->stdout_frame_max > sizeof(selection.output.buffer)) {
            status = bad_data;
        } else if (!stdout_is_writable()) {
            status = io_error;
        }
        selection.output.fd = STDOUT_FILENO;
    } else {
        status = prepare_fold_output(&output, destination);
        if (status == 0) {
            selection.output.fd = output.fd;
        }
    }
    if (status != 0) {
        close_fold_reader(&reader);
        return status;
    }
    struct line_counts observations = {0, 0};
    selection.state = state;
    selection.plan = plan;
    selection.writes_output = writes_output;
    selection.output.remaining = writes_output && !framed ? fold_output_limit(&output, destination->max_output) : destination->max_output;
    selection.output.frame_max = plan->stdout_frame_max;
    selection.output.counts = counts == NULL ? NULL : &observations;
    selection.output.used = 0;
    selection.output.fallback_phase = fallback_pending;
    selection.output.fallback_kept = 0;
    selection.digit_length = 0;
    line_visitor visit = plan->ordinal == NULL ? select_line : select_ordinal_line;
    if (framed) {
        visit = reply_to_line;
    }
    const struct input_scan input = read_lines(&reader, capacity, maximum, &selection, visit,
        (struct line_boundary){boundary, state}, history);
    protect_candidate_input(fold_submits_candidate(destination), path, input);
    status = input.status;
    if (status == 0 && !framed && plan->finish != NULL) {
        status = plan->finish(state);
    }
    if (writes_output && !framed) {
        if (status == 0) {
            status = flush_output_window(&selection.output);
        }
        status = finish_output(&output, status);
    }
    if (status == 0 && counts != NULL) {
        *counts = observations;
    }
    return status;
}

int32_t mizume_file_select_lines(const char *path, struct read_budget *budget,
                                 const struct fold_input_range *range, void *state,
                                 uint32_t capacity, uint32_t maximum,
                                 const struct fold_destination *destination,
                                 const struct line_selection_plan *plan, struct line_counts *counts,
                                 line_finder boundary, int32_t exit_on_failure, int32_t history, int32_t writes_output) {
    int status = select_lines(path, budget, range, state, capacity, maximum, destination, plan, counts, boundary, history, writes_output);
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

struct line_key {
    uint32_t start;
    uint32_t length;
    uint64_t count;
};

enum { key_cache_size = 1024 };

struct line_key_cache {
    uint16_t generation;
    uint16_t position;
};

struct line_key_counts {
    void *state;
    const struct line_selection_plan *plan;
    struct line_key *keys;
    unsigned char *bytes;
    size_t keys_used;
    size_t bytes_used;
    size_t key_limit;
    size_t byte_limit;
    struct line_key_cache cache[key_cache_size];
};

static int compare_line_key(const unsigned char *left, size_t left_length,
                            const unsigned char *right, size_t right_length) {
    const size_t common = left_length < right_length ? left_length : right_length;
    const int order = common == 0 ? 0 : memcmp(left, right, common);
    return order != 0 ? order : (left_length > right_length) - (left_length < right_length);
}

static uint32_t line_key_hash(const unsigned char *key, size_t length) {
    uint32_t hash = 2166136261u;
    const size_t prefix = length < 8 ? length : 8;
    for (size_t i = 0; i < prefix; ++i) {
        hash = (hash ^ key[i]) * 16777619u;
    }
    const size_t suffix = length > 16 ? length - 8 : 8;
    for (size_t i = suffix; i < length; ++i) {
        hash = (hash ^ key[i]) * 16777619u;
    }
    return hash ^ (uint32_t)length;
}

#ifdef MIZUME_FILE_INDEX
enum { duplicate_index_key = 67 };

struct indexed_line_key {
    const unsigned char *bytes;
    uint32_t length;
    uint32_t value;
};

struct index_payload_range {
    uint32_t offset;
    uint32_t length;
};

struct line_index {
    struct indexed_line_key *entries;
    uint32_t *key_slots;
    uint32_t key_slot_mask;
    unsigned char *arena;
    uint32_t count;
    uint32_t capacity;
    uint32_t used_bytes;
    uint32_t capacity_bytes;
    struct index_payload_range *payload_ranges;
    unsigned char *payload_arena;
    uint32_t used_payload;
    uint32_t capacity_payload;
    int sealed;
    _Atomic uint32_t last_hit;
};

void mizume_line_index_drop(struct line_index *index) {
    if (index != NULL) {
        free(index->entries);
        free(index->key_slots);
        free(index->arena);
        free(index->payload_ranges);
        free(index->payload_arena);
        free(index);
    }
}

struct line_index *mizume_line_index_new(uint32_t capacity, uint32_t capacity_bytes,
                                         uint32_t capacity_payload) {
    struct line_index *index = malloc(sizeof *index);
    if (index == NULL) {
        return NULL;
    }
    *index = (struct line_index){
        .entries = malloc((size_t)capacity * sizeof *index->entries),
        .arena = malloc(capacity_bytes),
        .capacity = capacity,
        .capacity_bytes = capacity_bytes,
        .capacity_payload = capacity_payload,
    };
    if (capacity_payload != 0) {
        index->payload_ranges = malloc((size_t)capacity * sizeof *index->payload_ranges);
        index->payload_arena = malloc(capacity_payload);
    }
    if (index->entries == NULL || index->arena == NULL ||
        (capacity_payload != 0 && (index->payload_ranges == NULL || index->payload_arena == NULL))) {
        mizume_line_index_drop(index);
        return NULL;
    }
    atomic_init(&index->last_hit, UINT32_MAX);
    return index;
}

static int32_t append_index_entry(struct line_index *index, const unsigned char *key,
                                  uint64_t length, uint32_t value) {
    if (index->sealed || index->count == index->capacity || length > index->capacity_bytes - index->used_bytes) {
        return bad_data;
    }
    unsigned char *destination = index->arena + index->used_bytes;
    if (length != 0) {
        memcpy(destination, key, (size_t)length);
    }
    index->entries[index->count++] = (struct indexed_line_key){destination, (uint32_t)length, value};
    index->used_bytes += (uint32_t)length;
    return 0;
}

int32_t mizume_line_index_insert(struct line_index *index, const unsigned char *key,
                                 uint64_t length, int32_t flag) {
    return append_index_entry(index, key, length, (uint32_t)flag);
}

int32_t mizume_line_index_insert_payload(struct line_index *index, const unsigned char *key,
                                         uint64_t key_length, const unsigned char *value,
                                         uint64_t length) {
    if (length > index->capacity_payload - index->used_payload) {
        return bad_data;
    }
    /* Entries carry their original payload slot when sealing changes the key order. */
    const uint32_t slot = index->count;
    const int32_t status = append_index_entry(index, key, key_length, slot);
    if (status != 0) {
        return status;
    }
    const uint32_t offset = index->used_payload;
    if (length != 0) {
        memcpy(index->payload_arena + offset, value, (size_t)length);
    }
    index->payload_ranges[slot] = (struct index_payload_range){offset, (uint32_t)length};
    index->used_payload += (uint32_t)length;
    return 0;
}

static int index_key_order(struct indexed_line_key left, struct indexed_line_key right) {
    return compare_line_key(left.bytes, left.length, right.bytes, right.length);
}

/* In-place heapsort gives a bounded workspace even for adversarial input order. */
static void sift_index_keys(struct indexed_line_key *entries, uint32_t root, uint32_t count) {
    struct indexed_line_key key = entries[root];
    uint32_t child = 2 * root + 1;
    while (child < count) {
        if (child + 1 < count && index_key_order(entries[child], entries[child + 1]) < 0) {
            ++child;
        }
        if (index_key_order(key, entries[child]) >= 0) {
            break;
        }
        entries[root] = entries[child];
        root = child;
        child = 2 * root + 1;
    }
    entries[root] = key;
}

enum { line_index_max_probes = 32 };

/* The sorted index remains available when a bounded hash table is unsuitable. */
static void prepare_index_slots(struct line_index *index) {
    if (index->payload_ranges == NULL || index->count < 64) {
        return;
    }
    uint32_t capacity = 1;
    while (capacity < 2 * index->count) {
        capacity *= 2;
    }
    uint32_t *slots = calloc(capacity, sizeof *slots);
    if (slots == NULL) {
        return;
    }
    const uint32_t mask = capacity - 1;
    for (uint32_t position = 0; position < index->count; ++position) {
        const struct indexed_line_key entry = index->entries[position];
        uint32_t bucket = line_key_hash(entry.bytes, entry.length) & mask;
        unsigned int probe = 0;
        while (slots[bucket] != 0 && probe < line_index_max_probes) {
            bucket = (bucket + 1) & mask;
            ++probe;
        }
        if (probe == line_index_max_probes) {
            free(slots);
            return;
        }
        slots[bucket] = position + 1;
    }
    index->key_slots = slots;
    index->key_slot_mask = mask;
}

int32_t mizume_line_index_seal(struct line_index *index) {
    struct indexed_line_key *entries = index->entries;
    for (uint32_t parent = index->count / 2; parent > 0; --parent) {
        sift_index_keys(entries, parent - 1, index->count);
    }
    for (uint32_t end = index->count; end > 1; --end) {
        struct indexed_line_key maximum = entries[0];
        entries[0] = entries[end - 1];
        entries[end - 1] = maximum;
        sift_index_keys(entries, 0, end - 1);
    }
    for (uint32_t offset = 1; offset < index->count; ++offset) {
        if (index_key_order(entries[offset - 1], entries[offset]) == 0) {
            return duplicate_index_key;
        }
    }
    prepare_index_slots(index);
    index->sealed = 1;
    return 0;
}

static int index_key_matches(struct indexed_line_key entry, const unsigned char *key, uint64_t length) {
    return entry.length == length && (length == 0 || memcmp(key, entry.bytes, (size_t)length) == 0);
}

static uint32_t find_index_slot(struct line_index *index, const unsigned char *key, uint64_t length) {
    const uint32_t mask = index->key_slot_mask;
    uint32_t bucket = line_key_hash(key, (size_t)length) & mask;
    for (unsigned int probe = 0; probe < line_index_max_probes; ++probe) {
        const uint32_t slot = index->key_slots[bucket];
        if (slot == 0) {
            break;
        }
        const struct indexed_line_key entry = index->entries[slot - 1];
        if (index_key_matches(entry, key, length)) {
            atomic_store_explicit(&index->last_hit, slot - 1, memory_order_relaxed);
            return entry.value;
        }
        bucket = (bucket + 1) & mask;
    }
    return UINT32_MAX;
}

static uint32_t find_index_entry(struct line_index *index, const unsigned char *key, uint64_t length) {
    if (!index->sealed) {
        return UINT32_MAX;
    }
    /* A hit owns its key in the sealed table, across all input windows. */
    const uint32_t last = atomic_load_explicit(&index->last_hit, memory_order_relaxed);
    if (last < index->count) {
        const struct indexed_line_key entry = index->entries[last];
        if (index_key_matches(entry, key, length)) {
            return entry.value;
        }
    }
    if (index->key_slots != NULL) {
        return find_index_slot(index, key, length);
    }
    uint32_t first = 0;
    uint32_t end = index->count;
    while (first < end) {
        const uint32_t middle = first + (end - first) / 2;
        const struct indexed_line_key entry = index->entries[middle];
        const int order = compare_line_key(key, (size_t)length, entry.bytes, entry.length);
        if (order == 0) {
            atomic_store_explicit(&index->last_hit, middle, memory_order_relaxed);
            return entry.value;
        }
        if (order < 0) {
            end = middle;
        } else {
            first = middle + 1;
        }
    }
    return UINT32_MAX;
}

int32_t mizume_line_index_find(struct line_index *index, const unsigned char *key, uint64_t length) {
    const uint32_t result = find_index_entry(index, key, length);
    return result == UINT32_MAX ? -1 : (int32_t)result;
}

int64_t mizume_line_index_payload(struct line_index *index, const unsigned char *key, uint64_t length,
                                   const unsigned char **value) {
    const uint32_t result = find_index_entry(index, key, length);
    if (result == UINT32_MAX) {
        *value = NULL;
        return -1;
    }
    const struct index_payload_range range = index->payload_ranges[result];
    *value = index->payload_arena + range.offset;
    return range.length;
}

#endif

static size_t line_key_cache_index(const unsigned char *key, size_t length) {
    return line_key_hash(key, length) & (key_cache_size - 1);
}

static int increment_line_key(struct line_key *key) {
    if (key->count == UINT64_MAX) {
        return bad_data;
    }
    ++key->count;
    return 0;
}

static int32_t count_line_key(void *context, const unsigned char *data, size_t length,
                              int32_t terminated, const struct line_observation *observation) {
    struct line_key_counts *counts = context;
    union line_selection_result result;
    const int32_t action = counts->plan->apply(counts->state, data, length, terminated,
                                              &result, NULL, observation);
    struct line_fragment group;
    if (action == select_key) {
        group = result.key;
    } else if (action == select_range) {
        const struct line_range range = result.range;
        if (range.start > range.end || range.end > length) {
            return bad_data;
        }
        group = (struct line_fragment){
            range.start == 0 ? data : data + (size_t)range.start,
            (size_t)(range.end - range.start),
        };
    } else {
        return action;
    }
    const size_t key_length = group.length;
    const unsigned char *key_bytes = group.data;
    struct line_key_cache *cached = &counts->cache[line_key_cache_index(key_bytes, key_length)];
    if (cached->generation != 0 && cached->generation == counts->keys_used) {
        struct line_key *key = &counts->keys[cached->position];
        if (key_length == key->length
                && (key_length == 0 || memcmp(key_bytes, counts->bytes + key->start, key_length) == 0)) {
            return increment_line_key(key);
        }
    }
    size_t first = 0;
    size_t end = counts->keys_used;
    while (first < end) {
        const size_t middle = first + (end - first) / 2;
        struct line_key *key = &counts->keys[middle];
        const int order = compare_line_key(key_bytes, key_length, counts->bytes + key->start,
                                           key->length);
        if (order == 0) {
            *cached = (struct line_key_cache){(uint16_t)counts->keys_used, (uint16_t)middle};
            return increment_line_key(key);
        }
        if (order < 0) {
            end = middle;
        } else {
            first = middle + 1;
        }
    }
    if (counts->keys_used == counts->key_limit || key_length > counts->byte_limit - counts->bytes_used) {
        return bad_data;
    }
    if (key_length != 0) {
        memcpy(counts->bytes + counts->bytes_used, key_bytes, key_length);
    }
    struct line_key *insert = &counts->keys[first];
    memmove(insert + 1, insert, (counts->keys_used - first) * sizeof *insert);
    *insert = (struct line_key){(uint32_t)counts->bytes_used, (uint32_t)key_length, 1};
    counts->bytes_used += key_length;
    ++counts->keys_used;
    // Inserting into the sorted array may move any cached position.
    *cached = (struct line_key_cache){(uint16_t)counts->keys_used, (uint16_t)first};
    return 0;
}

typedef int32_t (*line_key_renderer)(struct output_window *, const unsigned char *, size_t, uint64_t);

static int write_line_key_counts(const struct fold_destination *destination,
                                 const struct line_key_counts *counts,
                                 line_key_renderer render) {
    struct output_transaction transaction;
    int status = prepare_fold_output(&transaction, destination);
    if (status != 0) {
        return status;
    }
    struct output_window output = {.fd = transaction.fd,
        .remaining = fold_output_limit(&transaction, destination->max_output)};
    for (size_t i = 0; status == 0 && i < counts->keys_used; ++i) {
        const struct line_key *key = &counts->keys[i];
        status = render(&output, counts->bytes + key->start, key->length, key->count);
    }
    if (status == 0) {
        status = flush_output_window(&output);
    }
    return finish_output(&transaction, status);
}

int32_t mizume_file_count_line_keys(const char *path, struct read_budget *budget,
                                     const struct fold_input_range *range, void *state,
                                     uint32_t capacity, uint32_t maximum,
                                     const struct fold_destination *destination,
                                     const struct line_selection_plan *plan, line_key_renderer render,
                                     line_finder boundary, int32_t exit_on_failure, int32_t history,
                                     uint32_t key_limit, uint32_t key_bytes) {
    struct fold_reader reader;
    int status = open_fold_reader(path, budget, range, &reader);
    if (status == 0) {
        struct line_key_counts counts = {
            .state = state, .plan = plan, .key_limit = key_limit, .byte_limit = key_bytes,
            .keys = malloc((size_t)key_limit * sizeof *counts.keys), .bytes = malloc(key_bytes),
        };
        if (counts.keys == NULL || counts.bytes == NULL) {
            close_fold_reader(&reader);
            status = no_memory;
        } else {
            const struct input_scan input = read_lines(&reader, capacity, maximum, &counts, count_line_key,
                (struct line_boundary){boundary, state}, history);
            protect_candidate_input(fold_submits_candidate(destination), path, input);
            status = input.status;
            if (status == 0 && plan->finish != NULL) {
                status = plan->finish(state);
            }
            if (status == 0) {
                status = write_line_key_counts(destination, &counts, render);
            }
        }
        free(counts.keys);
        free(counts.bytes);
    }
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

typedef int32_t (*line_pair_step)(void *, const unsigned char *, size_t, int32_t,
                                 const unsigned char *, size_t, int32_t, const struct line_view *,
                                 int32_t, int32_t, struct output_window *, int32_t *);

enum { line_pair_stop = 16 };

struct line_pair_options {
    uint32_t history;
    int ensure_lf;
};

static int write_pair_line(struct output_window *output, const struct line_view *line, int ensure_lf) {
    const int terminated = ensure_lf || (line->flags & line_terminated) != 0;
    int status = reserve_output_window(output, line->length + (size_t)terminated);
    if (status == 0) {
        status = append_output_window(output, line->data, line->length);
    }
    if (status == 0 && terminated) {
        status = append_output_lf(output);
    }
    return status;
}

static int process_line_pair(struct line_cursor cursors[2], void *state, line_pair_step step,
                             struct output_window *output, struct line_pair_options options) {
    struct line_view rows[2] = {{0}};
    struct line_view previous[2];
    int32_t advance = 3;
    for (;;) {
        for (unsigned index = 0; index < 2; ++index) {
            const int advancing = (advance & (1 << index)) != 0;
            int32_t loaned = 0;
            if ((options.history & (1 << index)) != 0) {
                previous[index] = advancing ? rows[index] : (struct line_view){0};
                loaned = previous[index].flags;
            }
            if (advancing) {
                int status = advance_line_cursor(&cursors[index], (struct line_boundary){0}, &rows[index], loaned);
                if (status != 0) {
                    return status;
                }
            }
        }
        int32_t present = (rows[0].flags & line_present) | ((rows[1].flags & line_present) << 1);
        if (present == 0) {
            return 0;
        }
        int32_t decision = 0;
        const int32_t status = step(state, rows[0].data, rows[0].length, rows[0].flags,
                                    rows[1].data, rows[1].length, rows[1].flags,
                                    options.history != 0 ? previous : NULL,
                                    (advance & 1) != 0, (advance & 2) != 0, output, &decision);
        if (status != 0) {
            return status;
        }
        if (decision == line_pair_stop && output == NULL) {
            return 0;
        }
        advance = decision & present;
        int32_t emit = decision >> 2;
        if (advance == 0 || (emit & ~advance) != 0 || (emit != 0 && output == NULL)) {
            return bad_data;
        }
        for (unsigned index = 0; index < 2 && emit != 0; ++index) {
            if ((emit & (1 << index)) != 0) {
                int status = write_pair_line(output, &rows[index], options.ensure_lf);
                if (status != 0) {
                    return status;
                }
            }
        }
    }
}

static int open_line_cursor(struct line_cursor *cursor, const char *path, struct read_budget *budget,
                            uint32_t capacity, uint32_t maximum) {
    struct fold_reader reader;
    const int status = open_fold_reader(path, budget, NULL, &reader);
    return status != 0 ? status : init_line_cursor(cursor, reader, capacity, maximum);
}

int32_t mizume_file_line_pair(const char *left, struct read_budget *left_budget,
                             const char *right, struct read_budget *right_budget,
                             void *state, line_pair_step step, uint32_t capacity,
                             uint32_t maximum, int32_t exit_on_failure,
                             const struct fold_destination *destination, uint32_t history,
                             int32_t ensure_lf) {
    struct line_cursor cursors[2] = {{.reader.fd = -1}, {.reader.fd = -1}};
    int status = left == NULL && right == NULL
        ? io_error
        : open_line_cursor(&cursors[0], left, left_budget, capacity, maximum);
    if (status == 0) {
        status = open_line_cursor(&cursors[1], right, right_budget, capacity, maximum);
    }
    struct output_window window;
    struct output_transaction output;
    int writing = 0;
    if (status == 0 && destination != NULL) {
        status = prepare_fold_output(&output, destination);
        if (status == 0) {
            window = (struct output_window){.fd = output.fd,
                .remaining = fold_output_limit(&output, destination->max_output)};
            writing = 1;
        }
    }
    if (status == 0) {
        status = process_line_pair(cursors, state, step, writing ? &window : NULL,
                                   (struct line_pair_options){history, ensure_lf});
    }
    const char *paths[2] = {left, right};
    for (unsigned index = 0; index < 2; ++index) {
        const struct input_scan input = finish_line_cursor(&cursors[index], status);
        protect_candidate_input(fold_submits_candidate(destination), paths[index], input);
        status = input.status;
    }
    if (writing) {
        if (status == 0) {
            status = flush_output_window(&window);
        }
        status = finish_output(&output, status);
    }
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

typedef int32_t (*transform_chunk)(void *, const unsigned char *, size_t, unsigned char *, size_t *);
typedef int32_t (*transform_end)(void *, unsigned char *, size_t *);

struct transform_plan {
    transform_chunk transform;
    transform_end finish;
    uint32_t bytes_per_step;
    uint32_t bytes_at_end;
};

struct fold_output {
    void *state;
    const struct transform_plan *plan;
    int fd;
    unsigned char *buffer;
    uint64_t remaining;
    int status;
};

static int write_fold_output(struct fold_output *output, size_t count) {
    if (count > output->remaining) {
        return bad_data;
    }
    const int status = write_output(output->fd, output->buffer, count);
    if (status == 0) {
        output->remaining -= count;
    }
    return status;
}

static int32_t transform_and_write(void *context, const unsigned char *chunk, size_t size) {
    struct fold_output *output = context;
    size_t count = 0;
    output->status = output->plan->transform(output->state, chunk, size, output->buffer, &count);
    if (output->status == 0) {
        output->status = write_fold_output(output, count);
    }
    return output->status != 0;
}

static int transform_file(const char *path, struct read_budget *budget,
                          const struct fold_input_range *range, void *state,
                          uint32_t capacity, const struct fold_destination *destination,
                          const struct transform_plan *plan) {
    struct fold_reader reader;
    int status = open_fold_reader(path, budget, range, &reader);
    if (status != 0) {
        return status;
    }
    struct output_transaction output;
    status = prepare_fold_output(&output, destination);
    if (status != 0) {
        close_fold_reader(&reader);
        return status;
    }
    size_t window = fold_window(capacity, reader.limit);
    if (plan->bytes_per_step != 0 && window > byte_limit / plan->bytes_per_step) {
        window = byte_limit / plan->bytes_per_step;
    }
    size_t output_capacity = window * plan->bytes_per_step;
    if (output_capacity < plan->bytes_at_end) {
        output_capacity = plan->bytes_at_end;
    }
    unsigned char *buffer = malloc(output_capacity == 0 ? 1 : output_capacity);
    if (buffer == NULL) {
        close_fold_reader(&reader);
        return finish_output(&output, no_memory);
    }
    struct fold_output writer = {state, plan, output.fd, buffer, fold_output_limit(&output, destination->max_output), 0};
    const struct input_scan input = scan_fold(&reader, window, &writer, transform_and_write, NULL);
    protect_candidate_input(fold_submits_candidate(destination), path, input);
    status = input.status == 0 ? writer.status : input.status;
    if (status == 0 && plan->finish != NULL) {
        size_t count = 0;
        status = plan->finish(state, buffer, &count);
        if (status == 0) {
            status = write_fold_output(&writer, count);
        }
    }
    free(buffer);
    return finish_output(&output, status);
}

int32_t mizume_file_transform(const char *path, struct read_budget *budget,
                              const struct fold_input_range *range, void *state,
                              uint32_t capacity, const struct fold_destination *destination,
                              const struct transform_plan *plan,
                              int32_t exit_on_failure) {
    int status = transform_file(path, budget, range, state, capacity, destination, plan);
    if (status != 0 && exit_on_failure != 0) {
        mizume_abort(status);
    }
    return status;
}

int32_t mizume_bytes_len(const struct bytes *buffer) {
    return (int32_t)buffer->len;
}

unsigned char *mizume_bytes_data(struct bytes *buffer) {
    return buffer->data;
}

void mizume_bytes_truncate(struct bytes *buffer, uint64_t length) {
    if (length > buffer->len) {
        mizume_abort(bad_data);
    }
    preserve_saved_bytes_on_truncate(buffer, length);
    buffer->len = (size_t)length;
}

int32_t mizume_bytes_at(const struct bytes *buffer, int32_t index) {
    if (index < 0 || (size_t)index >= buffer->len) {
        mizume_abort(bad_data);
    }
    return buffer->data[index];
}

void mizume_bytes_append(struct bytes *buffer, int32_t value) {
    if (value < 0 || value > UINT8_MAX) {
        mizume_abort(bad_data);
    }
    unsigned char byte = (unsigned char)value;
    int status = extend(buffer, &byte, 1);
    if (status != 0) {
        mizume_abort(status);
    }
}

void mizume_bytes_repeat(struct bytes *buffer, int32_t value, int32_t count) {
    if (value < 0 || value > UINT8_MAX || count < 0) {
        mizume_abort(bad_data);
    }
    if (count == 0) {
        return;
    }
    int status = reserve_extra(buffer, (size_t)count);
    if (status != 0) {
        mizume_abort(status);
    }
    memset(buffer->data + buffer->len, value, (size_t)count);
    buffer->len += (size_t)count;
}

void mizume_bytes_append_text(struct bytes *buffer, const char *data, uint64_t length) {
    int status = extend(buffer, data, length);
    if (status != 0) {
        mizume_abort(status);
    }
}

void mizume_bytes_append_view(struct bytes *buffer, const unsigned char *data, size_t length) {
    if (length == 0) {
        return;
    }
    const uintptr_t base = (uintptr_t)buffer->data;
    const uintptr_t address = (uintptr_t)data;
    const int from_buffer = buffer->data != NULL && address >= base && address - base < buffer->capacity;
    const size_t offset = from_buffer ? address - base : 0;
    if (from_buffer && (offset >= buffer->len || length > buffer->len - offset)) {
        mizume_abort(bad_data);
    }
    const int status = reserve_extra(buffer, length);
    if (status != 0) {
        mizume_abort(status);
    }
    if (from_buffer) {
        data = buffer->data + offset;
    }
    // A self-append reads only from the old initialized prefix.
    memcpy(buffer->data + buffer->len, data, length);
    buffer->len += length;
}

void mizume_bytes_append_i64(struct bytes *buffer, int64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_i64(end, value);
    mizume_bytes_append_text(buffer, (const char *)data, (size_t)(end - data));
}

void mizume_bytes_append_i32(struct bytes *buffer, int32_t value) {
    mizume_bytes_append_i64(buffer, value);
}

void mizume_bytes_append_size(struct bytes *buffer, uint64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_size(end, value);
    mizume_bytes_append_text(buffer, (const char *)data, (size_t)(end - data));
}

static void write_stream(const void *data, size_t length, int32_t use_stderr) {
    FILE *stream = use_stderr ? stderr : stdout;
    if ((length != 0 && fwrite(data, 1, length, stream) != length) || fflush(stream) != 0) {
        mizume_abort(io_error);
    }
}

void mizume_bytes_write_stream(const struct bytes *buffer, int32_t use_stderr) {
    write_stream(buffer->data, buffer->len, use_stderr);
}

void mizume_cli_usage(const char *help, int32_t use_stderr) {
    write_stream(help, strlen(help), use_stderr);
}

struct cli_value {
    const char *name;
    int32_t code;
};

int32_t mizume_cli_parse(int32_t argc, char **argv, int32_t expected_positionals,
                       const char *option, const struct cli_value *values, size_t value_count,
                       const char *help, int32_t default_mode, int32_t has_default) {
    if (argc == 2 && strcmp(argv[1], "--help") == 0) {
        mizume_cli_usage(help, 0);
        mizume_abort(0);
    }
    int32_t positionals = 0;
    int32_t mode = default_mode;
    _Bool selected = 0;
    _Bool options = 1;
    for (int32_t index = 1; index < argc; ++index) {
        char *arg = argv[index];
        if (options && strcmp(arg, "--") == 0) {
            options = 0;
        } else if (options && arg[0] == '-' && arg[1] != '\0') {
            if (option == NULL || strcmp(arg, option) != 0 || selected || index + 1 == argc) {
                goto invalid;
            }
            const char *value = argv[++index];
            for (size_t position = 0; position < value_count; ++position) {
                if (strcmp(value, values[position].name) == 0) {
                    mode = values[position].code;
                    selected = 1;
                    break;
                }
            }
            if (!selected) {
                goto invalid;
            }
        } else {
            argv[++positionals] = arg;
        }
    }
    if (positionals == expected_positionals && (selected || option == NULL || has_default != 0)) {
        return mode;
    }
invalid:
    mizume_cli_usage(help, 1);
    mizume_abort(64);
}

static void require_published(int status) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    if (status == aliases_input) {
        report_bad_data("{\"error\":\"output_input_alias\"}\n");
    }
    if (status == destination_not_regular) {
        report_bad_data("{\"error\":\"output_not_regular\"}\n");
    }
#endif
    if (status != 0) {
        mizume_abort(status);
    }
}

void mizume_artifact_submit(const struct scoped_artifact *artifact) {
    if (!deferred_output.require_candidate || artifact->status != 0) {
        mizume_abort(bad_data);
    }
    // The read block can keep using the source after submission and can
    // replace the selected candidate. Each owner needs its own descriptor.
    const int fd = duplicate_private(fileno(artifact->output.spool));
    if (fd < 0) {
        mizume_abort(io_error);
    }
    FILE *spool = fdopen(fd, "rb");
    if (spool == NULL) {
        close(fd);
        mizume_abort(io_error);
    }
    const int status = retain_candidate(spool, artifact->length);
    if (status != 0) {
        fclose(spool);
        mizume_abort(status);
    }
}

static void replace_file(const struct bytes *buffer, const char *path,
                         const char *const *protected_inputs, size_t protected_count,
                         int regular_destination) {
    struct output_transaction output;
    int status = prepare_output(&output, path, 0);
    if (status == 0) {
        output.protected_inputs = protected_inputs;
        output.protected_count = protected_count;
        output.regular_destination = regular_destination;
        status = finish_output(&output, write_output(output.fd, buffer->data, buffer->len));
    }
    require_published(status);
}

/* The wrapper owns the storage through finish. The explicit prefix is initialized.
 * Nonzero read capacity reserves one slot per entry path argument. */
void mizume_output_begin(const char *path, int32_t can_hold, const char **inputs,
                         size_t explicit_count, int32_t named_protection, size_t read_capacity,
                         int32_t require_candidate, int32_t stdout_on_dash) {
    deferred_output.path = path;
    deferred_output.send_stdout = stdout_on_dash && path[0] == '-' && path[1] == '\0';
    deferred_output.can_hold = can_hold;
    deferred_output.require_candidate = require_candidate;
    deferred_output.inputs = (struct publication_inputs){
        .paths = inputs,
        .count = explicit_count,
        .named_count = named_protection ? explicit_count : 0,
#ifdef MIZUME_CHECK_OUTPUT_PATHS
        .capacity = read_capacity,
        .observe_reads = read_capacity != 0,
#endif
    };
#ifndef MIZUME_CHECK_OUTPUT_PATHS
    (void)read_capacity;
#endif
}

static int saved_output_bytes(struct bytes *result) {
    if (deferred_output.payload.kind == deferred_saved_prefix) {
        *result = *deferred_output.payload.prefix.buffer;
        result->len = deferred_output.payload.prefix.length;
        return 1;
    }
    if (deferred_output.payload.kind == deferred_saved_bytes) {
        *result = deferred_output.payload.bytes;
        return 1;
    }
    return 0;
}

static void materialize_spool(void) {
    FILE *spool = deferred_output.candidate;
    if (spool == NULL) {
        report_bad_data("{\"error\":\"output_candidate_missing\"}\n");
    }
    deferred_output.candidate = NULL;
    struct output_transaction output;
    int status = prepare_output(&output, deferred_output.path, 0);
    if (status == 0) {
        status = copy_spool(fileno(spool), output.fd);
        if (fclose(spool) != 0 && status == 0) {
            status = io_error;
        }
        status = finish_output(&output, status);
    } else {
        fclose(spool);
    }
    require_published(status);
}

static void begin_output_verification(void) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    deferred_output.inputs.observe_reads = 0;
#endif
}

static void candidate_read_budget(struct read_budget *budget, uint64_t *remaining,
                                  uint64_t limit, struct read_budget *shared) {
    const uint64_t length = deferred_output.candidate_size;
    *remaining = length;
    *budget = (struct read_budget){
        .per_read = length < limit ? length : limit,
        .remaining = remaining,
        .parent = shared,
    };
}

/* Borrow the still-private candidate for verification without staging its name. */
int32_t mizume_output_view(uint64_t *size, struct read_budget *budget, uint64_t *remaining,
                           uint64_t limit, struct read_budget *shared) {
    begin_output_verification();
    if (deferred_output.candidate == NULL) {
        report_bad_data("{\"error\":\"output_candidate_missing\"}\n");
    }
    const int fd = fileno(deferred_output.candidate);
    if (fd < 0) {
        mizume_abort(io_error);
    }
    *size = deferred_output.candidate_size;
    candidate_read_budget(budget, remaining, limit, shared);
    return fd;
}

/* Called only after successful execution, before the read-only verifier. */
const char *mizume_output_candidate(struct read_budget *budget, uint64_t *remaining,
                                    uint64_t limit, struct read_budget *shared) {
    begin_output_verification();
    if (deferred_output.require_candidate) {
        materialize_spool();
        deferred_output.require_candidate = 0;
    }
    if (deferred_output.payload.kind != deferred_staged_file) {
        struct bytes result;
        if (!saved_output_bytes(&result)) {
            report_bad_data("{\"error\":\"output_candidate_missing\"}\n");
        }
        struct output_transaction output;
        int status = prepare_output(&output, deferred_output.path, 0);
        if (status == 0) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
            output.protected_inputs = deferred_output.protected_inputs;
            output.protected_count = deferred_output.protected_count;
            output.regular_destination = deferred_output.regular_destination;
#endif
            status = finish_output(&output, write_output(output.fd, result.data, result.len));
        }
        require_published(status);
    }
    if (budget != NULL) {
        candidate_read_budget(budget, remaining, limit, shared);
    }
    return deferred_output.payload.file;
}

static void publish_artifact_stdout(void) {
    FILE *candidate = deferred_output.candidate;
    struct bytes bytes;
    if (candidate == NULL && !saved_output_bytes(&bytes)) {
        report_bad_data("{\"error\":\"output_candidate_missing\"}\n");
    }
    if (!stdout_is_writable()) {
        mizume_abort(io_error);
    }
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    const struct publication_inputs *inputs = &deferred_output.inputs;
    if (inputs->count != 0) {
        struct stat receiver;
        if (fstat(STDOUT_FILENO, &receiver) != 0) {
            mizume_abort(io_error);
        }
        require_published(check_output_identity(&receiver, inputs->paths, inputs->count));
    }
#endif
    if (candidate != NULL) {
        int status = copy_spool(fileno(candidate), STDOUT_FILENO);
        deferred_output.candidate = NULL;
        if (fclose(candidate) != 0 && status == 0) {
            status = io_error;
        }
        require_published(status);
    } else {
        require_published(write_output(STDOUT_FILENO, bytes.data, bytes.len));
    }
    discard_deferred_payload();
}

void mizume_output_finish(int32_t status, int32_t regular_destination) {
    const char *destination = (uint8_t)status == 0 ? deferred_output.path : NULL;
    if (destination != NULL && deferred_output.send_stdout) {
        publish_artifact_stdout();
        deferred_output.path = NULL;
        return;
    }
    if (destination != NULL && deferred_output.require_candidate) {
        materialize_spool();
    }
    deferred_output.require_candidate = 0;
    deferred_output.path = NULL;
    if (deferred_output.candidate != NULL) {
        fclose(deferred_output.candidate);
        deferred_output.candidate = NULL;
    }
    const char *const *protected_inputs = NULL;
    size_t input_count = 0;
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    const size_t entry_input_count = deferred_output.inputs.count;
    input_count = entry_input_count + deferred_output.protected_count;
    const char *merged_inputs[input_count + 1];
    for (size_t i = 0; i < entry_input_count; ++i) {
        merged_inputs[i] = deferred_output.inputs.paths[i];
    }
    for (size_t i = 0; i < deferred_output.protected_count; ++i) {
        merged_inputs[entry_input_count + i] = deferred_output.protected_inputs[i];
    }
    protected_inputs = merged_inputs;
    regular_destination |= deferred_output.regular_destination;
#endif
    if (deferred_output.payload.kind == deferred_staged_file) {
        int checked = 0;
#ifdef MIZUME_CHECK_OUTPUT_PATHS
        if (destination != NULL && (input_count != 0 || regular_destination)) {
            checked = check_output_path(destination, protected_inputs, input_count,
                                        regular_destination);
        }
#endif
        const int published = finish_deferred_file(checked == 0 ? destination : NULL);
        require_published(checked == 0 ? published : checked);
    } else if (destination != NULL) {
        struct bytes result;
        if (saved_output_bytes(&result)) {
            replace_file(&result, destination, protected_inputs, input_count, regular_destination);
        }
    }
    discard_deferred_payload();
}

static void save_bytes(const struct bytes *buffer, const char *path,
                       const char *const *protected_inputs, size_t protected_count,
                       int regular_destination) {
    if (deferred_output.path == NULL) {
        replace_file(buffer, path, protected_inputs, protected_count, regular_destination);
        return;
    }
    if (deferred_output.path != path) {
        mizume_abort(bad_data);
    }
    if (deferred_output.can_hold) {
        discard_deferred_payload();
        deferred_output.payload = (struct deferred_payload){
            .kind = deferred_saved_prefix,
            .prefix = {.buffer = buffer, .length = buffer->len}
        };
    } else {
        copy_saved_bytes(buffer, buffer->len);
    }
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    // The path values refer to process arguments. The caller's pointer array
    // can be local to a function that returns before the file is published.
    retain_output_checks(protected_inputs, protected_count, regular_destination);
#endif
}

void mizume_bytes_save(const struct bytes *buffer, const char *path) {
    save_bytes(buffer, path, NULL, 0, 0);
}

#ifdef MIZUME_CHECK_OUTPUT_PATHS
void mizume_bytes_save_checked(const struct bytes *buffer, const char *path,
                               const char *const *protected_inputs, size_t protected_count,
                               int32_t regular_destination) {
    if (path == NULL || protected_count > MIZUME_PROTECTED_INPUT_LIMIT) {
        mizume_abort(bad_data);
    }
    save_bytes(buffer, path, protected_inputs, protected_count, regular_destination);
}
#endif
