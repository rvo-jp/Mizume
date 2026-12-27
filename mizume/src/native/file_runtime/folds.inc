/* Read and transform bytes or blocks, with optional ordered summaries. */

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
