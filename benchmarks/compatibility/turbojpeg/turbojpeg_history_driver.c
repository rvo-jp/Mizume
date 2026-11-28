#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>

typedef int32_t (*dimension)(const uint8_t *, size_t, int32_t);

static int run_fixture(dimension run, const char *path, const char *axis) {
    uint8_t bytes[8192];
    FILE *file = fopen(path, "rb");
    if (!file) return 4;
    size_t used = fread(bytes, 1, sizeof(bytes), file);
    int complete = feof(file) && !ferror(file);
    if (fclose(file) || !complete) return 5;
    char *end;
    long slot = strtol(axis, &end, 10);
    if (end == axis || *end || slot < 0 || slot > INT32_MAX) return 6;
    return printf("%" PRId32 "\n", run(bytes, used, (int32_t)slot)) < 0 ? 7 : 0;
}

int main(int argc, char **argv) {
    if (argc < 4 || argc % 2 != 0) return 1;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) return 2;
    dimension run = (dimension)dlsym(library, "image_dimension");
    if (!run) return 3;
    for (int index = 2; index < argc; index += 2) {
        int status = run_fixture(run, argv[index], argv[index + 1]);
        if (status) return status;
    }
    return dlclose(library) != 0;
}
