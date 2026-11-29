#define _POSIX_C_SOURCE 200809L
#include <fcntl.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include "local_table.h"

enum { window = 4 * 1024 * 1024, limit = 128 * 1024 * 1024, history = 3, workers = 4 };
typedef uint8_t lanes __attribute__((ext_vector_type(16)));

struct report {
    size_t points, units, error;
    int valid;
};

static lanes load(const uint8_t *input) {
    lanes bytes;
    memcpy(&bytes, input, sizeof(bytes));
    return bytes;
}

static size_t summarize(const uint8_t *input, size_t length, struct report *result) {
    size_t index = 0;
    while (length - index >= sizeof(lanes)) {
        const uint8_t *at = input + index;
        const lanes current = load(at);
        const lanes prior = load(at - 1), before = load(at - 2), earliest = load(at - 3);
        const lanes valid = (lanes)VALID_NEXT(current, prior, before, earliest);
        if (__builtin_reduce_and(valid) == 0) {
            break;
        }
        const lanes starts = (lanes)STARTS(current) & 1;
        const lanes widths = starts + ((lanes)EXTRA(current) & 1);
        result->points += __builtin_reduce_add(starts);
        result->units += __builtin_reduce_add(widths);
        index += sizeof(lanes);
    }
    for (; index < length; ++index) {
        const uint8_t *at = input + index;
        const uint8_t current = at[0];
        if (!VALID_NEXT(current, at[-1], at[-2], at[-3])) {
            break;
        }
        result->points += STARTS(current);
        result->units += STARTS(current) + EXTRA(current);
    }
    return index;
}

struct part {
    const uint8_t *input;
    size_t length, checked;
    struct report summary;
};

static void *compute(void *data) {
    struct part *part = data;
    part->checked = summarize(part->input, part->length, &part->summary);
    return NULL;
}

static size_t summarize_window(const uint8_t *input, size_t length, int parallel, struct report *result) {
    if (!parallel || length < 1024 * 1024) {
        return summarize(input, length, result);
    }
    pthread_t threads[workers - 1];
    struct part parts[workers] = {0};
    int started[workers - 1] = {0};
    size_t offset = 0;
    for (size_t lane = 0; lane < workers; ++lane) {
        const size_t count = length / workers + (lane < length % workers);
        parts[lane].input = input + offset;
        parts[lane].length = count;
        offset += count;
        if (lane != 0) {
            started[lane - 1] = pthread_create(&threads[lane - 1], NULL, compute, &parts[lane]) == 0;
        }
    }
    compute(&parts[0]);
    for (size_t lane = 1; lane < workers; ++lane) {
        if (started[lane - 1]) {
            if (pthread_join(threads[lane - 1], NULL) != 0) {
                _Exit(74);
            }
        } else {
            compute(&parts[lane]);
        }
    }
    offset = 0;
    for (size_t lane = 0; lane < workers; ++lane) {
        result->points += parts[lane].summary.points;
        result->units += parts[lane].summary.units;
        offset += parts[lane].checked;
        if (parts[lane].checked != parts[lane].length) {
            break;
        }
    }
    return offset;
}

static size_t saved_start(const uint8_t *input, size_t offset) {
    for (size_t back = 1; back <= history && back <= offset; ++back) {
        if (STARTS(*(input - back))) {
            return offset - back;
        }
    }
    return offset;
}

static int resume(const uint8_t *input) {
    size_t index = 0;
    for (size_t prior = 1; prior <= history; ++prior) {
        index = index * class_count + classes[*(input - prior)];
    }
    return modes[index];
}

static int first_error(const uint8_t *at, size_t offset, int offending, struct report *result) {
    const int mode = resume(at);
    if (mode < 0 || original[mode][*at] >= 0) {
        return 74;
    }
    result->error = offending || mode == 0 ? offset : saved_start(at, offset);
    return 0;
}

static int inspect(FILE *source, int offending, int parallel, struct report *result) {
    struct stat info = {0};
    if (fstat(fileno(source), &info) || !S_ISREG(info.st_mode) || info.st_size < 0) {
        return 74;
    }
    if (info.st_size > limit) {
        return 65;
    }
    uint8_t *window_bytes = malloc(window);
    if (!window_bytes) {
        return 66;
    }
    uint8_t *input = window_bytes + history;
    memset(window_bytes, neutral, history);
    size_t offset = 0;
    int status = 0;
    while (1) {
        const size_t count = fread(input, 1, window - history, source);
        if (ferror(source) || count > limit - offset) {
            status = count > limit - offset ? 65 : 74;
            break;
        }
        const size_t checked = summarize_window(input, count, parallel, result);
        if (checked != count) {
            status = first_error(input + checked, offset + checked, offending, result);
            break;
        }
        offset += count;
        if (feof(source)) {
            const int mode = resume(input + count);
            if (mode < 0) {
                status = 74;
            } else if (mode == 0) {
                result->valid = 1;
            } else {
                result->error = saved_start(input + count, offset);
            }
            break;
        }
        memmove(window_bytes, window_bytes + count, history);
    }
    free(window_bytes);
    return status;
}

int main(int argc, char **argv) {
    if (argc != 5 || (strcmp(argv[1], "start") && strcmp(argv[1], "offending"))
        || (strcmp(argv[2], "1") && strcmp(argv[2], "4"))) {
        return 64;
    }
    const int descriptor = open(argv[3], O_RDONLY | O_NONBLOCK);
    if (descriptor < 0) {
        return 74;
    }
    FILE *source = fdopen(descriptor, "rb");
    if (!source) {
        close(descriptor);
        return 74;
    }
    struct report result = {0};
    const int status = inspect(source, strcmp(argv[1], "offending") == 0, strcmp(argv[2], "4") == 0, &result);
    fclose(source);
    if (status) {
        return status;
    }
    FILE *target = fopen(argv[4], "wb");
    if (!target) {
        return 74;
    }
    const int written = result.valid ? fprintf(target, "%zu\n%zu\n-1\n", result.points, result.units) :
                                       fprintf(target, "-1\n-1\n%zu\n", result.error);
    const int failed = fclose(target);
    return written < 0 || failed ? 74 : 0;
}
