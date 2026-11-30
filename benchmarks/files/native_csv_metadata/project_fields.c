#define _POSIX_C_SOURCE 200809L
#include "mizume_csv.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint32_t read_le(const uint8_t *field) {
    return (uint32_t)field[0] |
           ((uint32_t)field[1] << 8) |
           ((uint32_t)field[2] << 16) |
           ((uint32_t)field[3] << 24);
}

static int write_span(const char *row, size_t row_size, const uint8_t *positions) {
    const uint32_t start = read_le(positions);
    const uint32_t end = read_le(positions + 4);
    if (start > end || end > row_size) {
        return 0;
    }
    return fwrite(row + start, 1, end - start, stdout) == end - start;
}

int main(int argc, char **argv) {
    if (argc != 4) {
        return 64;
    }
    const size_t first = strtoul(argv[2], NULL, 10);
    const size_t second = strtoul(argv[3], NULL, 10);
    FILE *input = fopen(argv[1], "rb");
    if (input == NULL) {
        return 74;
    }
    char *line = NULL;
    size_t capacity = 0;
    size_t width = 0;
    int32_t header = 1;
    int status = 0;
    while (status == 0) {
        const ssize_t got = getline(&line, &capacity, input);
        if (got < 0) {
            status = ferror(input) ? 74 : header ? 65 : 0;
            break;
        }
        if (got == 0 || line[got - 1] != '\n') {
            status = 65;
            break;
        }
        const size_t size = (size_t)got - 1;
        uint8_t metadata[20];
        if (mizume_csv_columns((const uint8_t *)line, size, header, first, second,
                               metadata, sizeof metadata) != 0) {
            status = 65;
            break;
        }
        if (header) {
            width = read_le(metadata);
            header = 0;
            continue;
        }
        if (read_le(metadata) != width) {
            status = 65;
            break;
        }
        if (!write_span(line, size, metadata + 4) || putchar('\t') == EOF ||
            !write_span(line, size, metadata + 12) || putchar('\n') == EOF) {
            status = 74;
        }
    }
    free(line);
    if (fclose(input) != 0 && status == 0) {
        status = 74;
    }
    if (fflush(stdout) != 0 && status == 0) {
        status = 74;
    }
    return status;
}
