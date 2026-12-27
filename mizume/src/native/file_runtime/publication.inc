/* Own staged files, deferred payloads and placement. */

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

static void protect_candidate_input(const struct fold_destination *destination,
                                    const char *path, int completed) {
#ifdef MIZUME_CHECK_OUTPUT_PATHS
    if (destination != NULL && destination->candidate && completed) {
        record_completed_input(path);
    }
#else
    (void)destination;
    (void)path;
    (void)completed;
#endif
}

static int prepare_framed_stdout(const struct fold_destination *destination, int *fd) {
    if (destination->path != NULL || destination->artifact != NULL
        || destination->candidate || deferred_output.path != NULL) {
        return bad_data;
    }
    if (!stdout_is_writable()) {
        return io_error;
    }
    *fd = STDOUT_FILENO;
    return 0;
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
