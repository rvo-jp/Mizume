#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

int main(int argc, char **argv) {
    if (argc != 2) return 64;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        fputs(dlerror(), stderr);
        return 1;
    }
    int32_t (*hash)(const uint8_t *, size_t, uint8_t *, size_t) =
        (int32_t (*)(const uint8_t *, size_t, uint8_t *, size_t))dlsym(library, "mizume_sha256_buffer");
    if (!hash) return 2;
    uint8_t input[130];
    for (size_t i = 0; i < sizeof(input); ++i) input[i] = (uint8_t)i;
    uint8_t output[33];
    output[32] = 0xa7;
    if (hash(input, sizeof(input), output, sizeof(output)) || output[32] != 0xa7) return 3;
    for (size_t i = 0; i < 32; ++i) printf("%02x", (unsigned)output[i]);
    puts("");
    return dlclose(library) ? 4 : 0;
}
