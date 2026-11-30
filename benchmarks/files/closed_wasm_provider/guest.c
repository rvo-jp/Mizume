#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

int32_t mizume_inflate_directory(const uint8_t *, size_t, uint8_t *, size_t *);
int32_t mizume_png_pmtiles_header(const uint8_t *, size_t, uint8_t *, size_t);
int32_t mizume_find_pmtiles_window(const uint8_t *, size_t, uint64_t, uint8_t *, size_t);

enum { buffer_capacity = 128 * 1024 };
static uint8_t input[buffer_capacity], output[buffer_capacity];
static _Alignas(max_align_t) uint8_t arena[192 * 1024];
static size_t allocated, written;

void *malloc(size_t bytes) {
    const size_t alignment = _Alignof(max_align_t);
    const size_t next = (allocated + alignment - 1) & ~(alignment - 1);
    if (next > sizeof arena || bytes > sizeof arena - next) return NULL;
    allocated = next + bytes;
    return arena + next;
}

void free(void *pointer) { (void)pointer; }

voidpf guest_allocate(voidpf context, uInt count, uInt size) {
    (void)context;
    if (size != 0 && count > SIZE_MAX / size) return NULL;
    const size_t bytes = (size_t)count * size;
    uint8_t *memory = malloc(bytes);
    if (memory != NULL) {
        for (size_t i = 0; i < bytes; ++i) memory[i] = 0;
    }
    return memory;
}

void guest_release(voidpf context, voidpf pointer) {
    (void)context;
    free(pointer);
}

void *memcpy(void *destination, const void *source, size_t bytes) {
    uint8_t *out = destination;
    const uint8_t *in = source;
    for (size_t i = 0; i < bytes; ++i) out[i] = in[i];
    return destination;
}

int memcmp(const void *left, const void *right, size_t bytes) {
    const uint8_t *a = left, *b = right;
    for (size_t i = 0; i < bytes; ++i) {
        if (a[i] != b[i]) return (int)a[i] - (int)b[i];
    }
    return 0;
}

void *memset(void *destination, int value, size_t bytes) {
    uint8_t *out = destination;
    for (size_t i = 0; i < bytes; ++i) out[i] = (uint8_t)value;
    return destination;
}

uintptr_t input_address(void) { return (uintptr_t)input; }
uintptr_t output_address(void) { return (uintptr_t)output; }
size_t output_length(void) { return written; }

int32_t decode(size_t length, size_t capacity) {
    if (length > sizeof input || capacity > sizeof output) return 65;
    allocated = 0;
    written = capacity;
    return mizume_inflate_directory(input, length, output, &written);
}

int32_t header(size_t length) {
    if (length > sizeof input) return 65;
    const int32_t status = mizume_png_pmtiles_header(input, length, output, 48);
    written = status == 0 ? 48 : 0;
    return status;
}

int32_t locate(size_t length, uint64_t tile) {
    if (length > sizeof input) return 65;
    allocated = 0;
    const int32_t status = mizume_find_pmtiles_window(input, length, tile, output, 16);
    written = status == 0 || status == 1 ? 16 : 0;
    return status;
}
