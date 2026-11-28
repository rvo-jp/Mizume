/* A common bounded, atomic file writer for finite byte transitions. */
#include "../../src/file_runtime.c"

#include "transitions.h"

static int emit(FILE *file, const unsigned char *bytes, size_t length, size_t *remaining) {
    if (length > *remaining)
        return bad_data;
    if (length && fwrite(bytes, 1, length, file) != length)
        return io_error;
    *remaining -= length;
    return 0;
}

static int transform(int input, FILE *output) {
    unsigned char source[INPUT_BUFFER];
    unsigned char target[OUTPUT_BUFFER];
    size_t remaining_input = INPUT_LIMIT, remaining_output = OUTPUT_LIMIT;
    unsigned state = 0;
    for (;;) {
        size_t count;
        int status = read_checked(input, source, sizeof(source), remaining_input, &count);
        if (status)
            return status;
        if (count == 0)
            break;
        remaining_input -= count;
        size_t emitted = 0;
        for (size_t i = 0; i < count; ++i) {
            struct transition next = steps[state][source[i]];
            memcpy(target + emitted, next.bytes, next.length);
            emitted += next.length;
            state = next.state;
        }
        status = emit(output, target, emitted, &remaining_output);
        if (status)
            return status;
    }
#ifdef RESTRICTED_DOMAIN
    if (!accepting[state])
        return bad_data;
#endif
    return emit(output, finish[state].bytes, finish[state].length, &remaining_output);
}

static int atomically_transform(const char *source, const char *destination) {
    int input;
    int status = open_regular(source, INPUT_LIMIT, &input);
    if (status)
        return status;
    const char *separator = strrchr(destination, '/');
    size_t parent = separator == NULL ? 0 : (size_t)(separator - destination) + 1;
    static const char suffix[] = ".mizume-stream.XXXXXX";
    if (parent > SIZE_MAX - sizeof(suffix)) {
        close(input);
        return no_memory;
    }
    char *temporary = malloc(parent + sizeof(suffix));
    if (!temporary) {
        close(input);
        return no_memory;
    }
    memcpy(temporary, destination, parent);
    memcpy(temporary + parent, suffix, sizeof(suffix));
    const int fd = mkstemp(temporary);
    if (fd < 0) {
        close(input);
        free(temporary);
        return io_error;
    }

    FILE *output = fdopen(fd, "wb");
    if (!output) {
        close(fd);
        status = io_error;
    } else {
        status = transform(input, output);
        if (fclose(output) != 0 && !status)
            status = io_error;
    }
    if (close(input) != 0 && !status)
        status = io_error;
    if (!status && rename(temporary, destination) != 0)
        status = io_error;
    if (status)
        unlink(temporary);
    free(temporary);
    return status;
}

int main(int argc, char **argv) {
    if (argc != 3)
        return 64;
    return atomically_transform(argv[1], argv[2]);
}
