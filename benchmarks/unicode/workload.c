#include "utf8proc.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>

enum { length = 8192, laps = 256 };
static int32_t points[length];

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    const int32_t indic[] = {0x915, 0x94d, 0x915, 0x301, 0x924, 0x20};
    const int32_t emoji[] = {0x1f468, 0x1f3fd, 0x200d, 0x1f469, 0x1f1f8, 0x1f1ea, 0x20};
    uint32_t rng = 1201;
    for (int i = 0; i < length; i++) {
        if (strcmp(argv[1], "ascii") == 0) points[i] = 32 + i % 95;
        else if (strcmp(argv[1], "indic") == 0) points[i] = indic[i % 6];
        else if (strcmp(argv[1], "emoji") == 0) points[i] = emoji[i % 7];
        else if (strcmp(argv[1], "scalar") == 0) {
            rng = 1664525u * rng + 1013904223u;
            uint32_t cp = rng % (0x110000u - 0x800u);
            points[i] = (int32_t)(cp < 0xd800 ? cp : cp + 0x800);
        } else return 2;
    }
    struct timespec start, end;
    struct rusage usage;
    const char *version = utf8proc_version(), *ucd = utf8proc_unicode_version();
    uint64_t trace = UINT64_C(14695981039346656037);
    unsigned breaks = 0;
    if (clock_gettime(CLOCK_MONOTONIC, &start)) return 3;
    for (int round = 0; round < laps; round++) {
        int32_t state = 0;
        for (int i = 1; i < length; i++) {
            unsigned b = utf8proc_grapheme_break_stateful(points[i - 1], points[i], &state);
            breaks += b;
            trace = (trace ^ b) * UINT64_C(1099511628211);
        }
    }
    if (clock_gettime(CLOCK_MONOTONIC, &end) || getrusage(RUSAGE_SELF, &usage)) return 3;
    int64_t ns = INT64_C(1000000000) * (end.tv_sec - start.tv_sec) + end.tv_nsec - start.tv_nsec;
    printf("%s %s %" PRId64 " %ld %u %" PRIu64 "\n", version, ucd, ns,
           usage.ru_maxrss, breaks, trace);
    return 0;
}
