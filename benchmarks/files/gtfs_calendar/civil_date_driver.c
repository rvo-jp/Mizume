#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "imports.h"

static double seconds(struct timespec started, struct timespec ended) {
    return (double)(ended.tv_sec - started.tv_sec) + (ended.tv_nsec - started.tv_nsec) / 1e9;
}

int main(int argc, char **argv) {
    if (argc != 3) return 64;
    long repeats = strtol(argv[2], NULL, 10);
    if (repeats <= 0) return 64;
    FILE *file = fopen(argv[1], "r");
    if (!file) return 74;
    char (*lines)[8] = NULL;
    char line[16];
    size_t count = 0;
    size_t capacity = 0;
    while (fgets(line, sizeof line, file)) {
        if (strlen(line) != 9 || line[8] != '\n') return 65;
        if (count == capacity) {
            if (capacity > SIZE_MAX / (2 * sizeof *lines)) return 65;
            capacity = capacity ? capacity * 2 : 256;
            void *grown = realloc(lines, capacity * sizeof *lines);
            if (!grown) return 74;
            lines = grown;
        }
        memcpy(lines[count++], line, 8);
    }
    if (ferror(file) || fclose(file) != 0) return 74;
    if (repeats == 1) {
        for (size_t i = 0; i < count; ++i) printf("%zu\n", civil_day_ordinal(lines[i], 8));
        free(lines);
        return 0;
    }
    struct timespec begin, end;
    if (clock_gettime(CLOCK_MONOTONIC, &begin) != 0) return 74;
    size_t checksum = 0;
    for (long repeat = 0; repeat < repeats; ++repeat) {
        for (size_t i = 0; i < count; ++i) checksum += civil_day_ordinal(lines[i], 8);
    }
    if (clock_gettime(CLOCK_MONOTONIC, &end) != 0) return 74;
    printf("%zu %.9f\n", checksum, seconds(begin, end));
    free(lines);
    return 0;
}
