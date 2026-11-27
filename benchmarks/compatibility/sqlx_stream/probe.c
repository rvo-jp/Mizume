#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

/* VIEWS and CASES are defined by the fixture driver. */
static int write_trace(FILE *report, const char *name) {
    FILE *trace = fopen(name, "rb");
    if (!trace) return 0;
    int byte;
    while ((byte = fgetc(trace)) != EOF && fputc(byte, report) != EOF) {}
    int ok = feof(trace) && !ferror(trace) && !ferror(report);
    fclose(trace);
    return ok && remove(name) == 0;
}

static int write_view(FILE *report, void *image, const char *symbol, int comma) {
    int32_t (*observe)(int32_t) = (int32_t (*)(int32_t))dlsym(image, symbol);
    if (!observe) return 13;
    if (fprintf(report, "%s\"%s\":{", comma ? "," : "", symbol) < 0) return 12;
    for (size_t trial = 0; trial < sizeof CASES / sizeof *CASES; ++trial) {
        char name[64];
        snprintf(name, sizeof name, "trace-%zu.json", trial);
        if (observe((int32_t)trial) != 0) return 14;
        if (fprintf(report, "%s\"%s\":", trial ? "," : "", CASES[trial]) < 0 ||
            !write_trace(report, name)) return 12;
    }
    return fputc('}', report) == EOF ? 12 : 0;
}

static int write_manifest(FILE *report, void *image, const char *path) {
    FILE *list = fopen(path, "rb");
    if (!list) return 15;
    char *symbol = NULL;
    size_t capacity = 0;
    int count = 0, status = 0;
    ssize_t length;
    while ((length = getline(&symbol, &capacity, list)) != -1) {
        if (length < 2 || symbol[length - 1] != '\n') {
            status = 15;
            break;
        }
        symbol[length - 1] = '\0';
        status = write_view(report, image, symbol, count++);
        if (status) break;
    }
    if (count == 0 || ferror(list)) status = 15;
    free(symbol);
    fclose(list);
    return status;
}

int main(int argc, char **argv) {
    if (argc != 3 && argc != 4) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    FILE *report = fopen(argv[argc - 1], "wb");
    if (!report || fputc('{', report) == EOF) return 12;
    int status = 0;
    if (argc == 4) {
        status = write_manifest(report, image, argv[2]);
    } else {
        for (size_t view = 0; view < sizeof VIEWS / sizeof *VIEWS && !status; ++view)
            status = write_view(report, image, VIEWS[view], view != 0);
    }
    if (fputc('}', report) == EOF || fclose(report) != 0) return 12;
    if (dlclose(image) != 0 && !status) return 11;
    return status;
}
