/* Batch consumer for the v1.1.2 C API on macOS arm64. All output words retain 32 bits. */
#include <crc32c/crc32c.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

_Static_assert(_Generic(&crc32c_extend, uint32_t (*)(uint32_t, const uint8_t *, size_t): 1, default: 0),
               "unexpected extend declaration");
_Static_assert(_Generic(&crc32c_value, uint32_t (*)(const uint8_t *, size_t): 1, default: 0),
               "unexpected value declaration");

#ifdef RECORD_API
#include "crc32c_records.h"
#endif

struct span {
    uint8_t *mapping;
    size_t mapped_size;
    uint8_t *data;
};

static int prepare(struct span *span, const uint8_t *bytes, size_t n, unsigned offset, size_t page) {
    size_t usable = ((n + 4 + page - 1) / page) * page;
    span->mapped_size = usable + 2 * page;
    span->mapping = mmap(NULL, span->mapped_size, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    if (span->mapping == MAP_FAILED) return 0;
    uint8_t *area = span->mapping + page;
    if (mprotect(area, usable, PROT_READ | PROT_WRITE)) return 0;
    /* 4 selects an end exactly at the guard page. Empty spans keep a valid address. */
    span->data = offset == 4 ? area + usable - (n ? n : 1) : area + offset;
    memcpy(span->data, bytes, n);
    return mprotect(area, usable, PROT_READ) == 0;
}

int main(void) {
    long page = sysconf(_SC_PAGESIZE);
    if (page <= 0) return 2;
    uint8_t bytes[65536];
    for (;;) {
        uint32_t record[4];
        size_t received = fread(record, 1, sizeof(record), stdin);
        if (received == 0 && feof(stdin)) return 0;
        if (received != sizeof(record)) return 2;
        uint32_t seed = record[0], n = record[1], split = record[2], offset = record[3];
        if (n > sizeof(bytes) || split > n || offset > 4 || fread(bytes, 1, n, stdin) != n) return 2;
#ifdef RECORD_API
        struct span head, body;
        if (!prepare(&head, bytes, split, offset, page) ||
            !prepare(&body, bytes + split, n - split, offset, page)) return 2;
        uint32_t results[] = {crc32c_wire_record(seed, head.data, split, body.data, n - split),
                              crc32c_archive_record(seed, head.data, split, body.data, n - split)};
        if (munmap(head.mapping, head.mapped_size) || munmap(body.mapping, body.mapped_size)) return 2;
#else
        struct span input;
        if (!prepare(&input, bytes, n, offset, page)) return 2;
        uint32_t prefix = crc32c_extend(seed, input.data, split);
        const uint8_t *suffix = split == n ? input.data : input.data + split;
        uint32_t results[] = {crc32c_value(input.data, n), crc32c_extend(seed, input.data, n),
                              crc32c_extend(prefix, suffix, n - split)};
        if (munmap(input.mapping, input.mapped_size)) return 2;
#endif
        if (fwrite(results, sizeof(results), 1, stdout) != 1) return 2;
    }
}
