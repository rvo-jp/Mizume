/* Process, select and pair logical rows and index their retained keys. */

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
            has_deferred_destination() || plan->stdout_frame_max > sizeof(selection.output.buffer)) {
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
