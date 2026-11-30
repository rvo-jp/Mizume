#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

int32_t mizume_inflate_directory(const uint8_t *, size_t, uint8_t *, size_t *);

/* This reader accepts v3 PNG archives with gzip directories and raw tiles. */
int32_t mizume_png_pmtiles_header(const uint8_t *bytes, size_t length,
                                 uint8_t *sections, size_t capacity) {
    if (length != 127 || capacity != 48 || memcmp(bytes, "PMTiles\x03", 8) != 0
        || bytes[97] != 2 || bytes[98] != 1 || bytes[99] != 2) {
        return 65;
    }
    memcpy(sections, bytes + 8, 16);  /* root offset and size */
    memcpy(sections + 16, bytes + 40, 32);  /* leaf and tile sections */
    return 0;
}

struct cursor {
    const uint8_t *next;
    const uint8_t *end;
};

static int read_integer(struct cursor *cursor, uint64_t *number) {
    uint64_t result = 0;
    for (unsigned shift = 0; shift <= 63 && cursor->next != cursor->end; shift += 7) {
        const uint8_t octet = *cursor->next++;
        if (shift == 63 && octet > 1) return 0;
        result |= (uint64_t)(octet & 127) << shift;
        if (octet < 128) {
            *number = result;
            return 1;
        }
    }
    return 0;
}

static void write_integer(uint8_t *output, uint64_t value) {
    for (unsigned i = 0; i < 8; ++i) {
        output[i] = (uint8_t)(value >> (8 * i));
    }
}

static int32_t find(const uint8_t *data, size_t size, uint64_t sought, uint8_t *window) {
    struct cursor scan = {data, data + size};
    uint64_t entries;
    if (!read_integer(&scan, &entries) || entries == 0
        || entries > (uint64_t)(scan.end - scan.next) / 4) {
        return 65;
    }
    uint64_t tile = 0, selected = entries, selected_id = 0;
    for (uint64_t i = 0; i < entries; ++i) {
        uint64_t delta;
        if (!read_integer(&scan, &delta) || (i != 0 && delta == 0) || delta > UINT64_MAX - tile) {
            return 65;
        }
        tile += delta;
        if (tile <= sought) {
            selected = i;
            selected_id = tile;
        }
    }
    uint64_t selected_run = 0;
    for (uint64_t i = 0; i < entries; ++i) {
        uint64_t run;
        if (!read_integer(&scan, &run) || run > UINT32_MAX) return 65;
        if (i == selected) selected_run = run;
    }
    struct cursor lengths = scan;
    for (uint64_t i = 0; i < entries; ++i) {
        uint64_t length;
        if (!read_integer(&scan, &length) || length == 0 || length > UINT32_MAX) return 65;
    }
    uint64_t next_relative = 0, relative = 0, width = 0;
    for (uint64_t i = 0; i < entries; ++i) {
        uint64_t code, length;
        if (!read_integer(&scan, &code) || !read_integer(&lengths, &length)
            || (code == 0 && i == 0)) {
            return 65;
        }
        const uint64_t start = code == 0 ? next_relative : code - 1;
        if (length > UINT64_MAX - start) return 65;
        next_relative = start + length;
        if (i == selected) {
            relative = start;
            width = length;
        }
    }
    if (scan.next != scan.end) return 65;
    if (selected == entries || (selected_run != 0 && sought - selected_id >= selected_run)) return 67;
    write_integer(window, relative);
    write_integer(window + 8, width);
    return selected_run == 0 ? 1 : 0;
}

#ifdef Z_SOLO
typedef uint64_t tile_identifier;
#else
typedef size_t tile_identifier;
#endif

int32_t mizume_find_pmtiles_window(const uint8_t *compressed, size_t length, tile_identifier tile,
                                  uint8_t *window, size_t capacity) {
    if (capacity != 16) return 65;
    size_t expanded = 128 * 1024;
    uint8_t *directory = malloc(expanded);
    if (directory == NULL) return 66;
    const int32_t decode = mizume_inflate_directory(compressed, length, directory, &expanded);
    const int32_t result = decode == 0 ? find(directory, expanded, tile, window) : decode;
    free(directory);
    return result;
}
