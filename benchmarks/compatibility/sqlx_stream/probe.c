#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

/* VIEWS and CASES are defined by the fixture driver. */
static int write_trace(FILE *report, size_t view, size_t trial) {
    char name[64];
    snprintf(name, sizeof name, "trace-%zu-%zu.json", view, trial);
    FILE *trace = fopen(name, "rb");
    if (!trace) return 0;
    int byte;
    while ((byte = fgetc(trace)) != EOF && fputc(byte, report) != EOF) {}
    int ok = feof(trace) && !ferror(trace) && !ferror(report);
    fclose(trace);
    return ok;
}

int main(int argc, char **argv) {
    if (argc != 3) return 10;
    void *image = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!image) return 11;
    FILE *report = fopen(argv[2], "wb");
    if (!report) return 12;
    if (fputc('{', report) == EOF) return 12;
    for (size_t view = 0; view < sizeof VIEWS / sizeof *VIEWS; ++view) {
        int32_t (*observe)(int32_t) = (int32_t (*)(int32_t))dlsym(image, VIEWS[view]);
        if (!observe) return 13;
        if (fprintf(report, "%s\"%s\":{", view ? "," : "", VIEWS[view]) < 0) return 12;
        for (size_t trial = 0; trial < sizeof CASES / sizeof *CASES; ++trial) {
            if (observe((int32_t)trial) != 0) return 14;
            if (fprintf(report, "%s\"%s\":", trial ? "," : "", CASES[trial]) < 0 ||
                !write_trace(report, view, trial)) return 12;
        }
        if (fputc('}', report) == EOF) return 12;
    }
    if (fputc('}', report) == EOF || fclose(report) != 0) return 12;
    return dlclose(image) != 0;
}
