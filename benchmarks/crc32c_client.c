/* Batch consumer for the v1.1.2 C API on macOS arm64. All output words retain 32 bits. */
#include <crc32c/crc32c.h>
#include <stdio.h>
#include <sys/mman.h>
#include <unistd.h>

_Static_assert(_Generic(&crc32c_extend, uint32_t (*)(uint32_t, const uint8_t *, size_t): 1, default: 0),
               "unexpected extend declaration");
_Static_assert(_Generic(&crc32c_value, uint32_t (*)(const uint8_t *, size_t): 1, default: 0),
               "unexpected value declaration");

int main(void) {
    long page_size = sysconf(_SC_PAGESIZE);
    if (page_size <= 0) return 2;
    size_t page = (size_t)page_size;
    for (;;) {
        uint32_t record[4];
        size_t received = fread(record, 1, sizeof(record), stdin);
        if (received == 0 && feof(stdin)) return 0;
        if (received != sizeof(record)) return 2;
        uint32_t seed = record[0], length = record[1], split = record[2], offset = record[3];
        if (length > 65536 || split > length || offset > 4) return 2;
        size_t usable = ((length + 4 + page - 1) / page) * page;
        size_t total = usable + 2 * page;
        uint8_t *mem = mmap(NULL, total, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (mem == MAP_FAILED || mprotect(mem + page, usable, PROT_READ | PROT_WRITE)) return 2;
        /* 4 selects an end exactly at the guard page. Empty spans keep a valid address. */
        uint8_t *data = offset == 4 ? mem + page + usable - (length ? length : 1) : mem + page + offset;
        if (fread(data, 1, length, stdin) != length || mprotect(mem + page, usable, PROT_READ)) return 2;
        uint32_t prefix = crc32c_extend(seed, data, split);
        const uint8_t *suffix = split == length ? data : data + split;
        uint32_t results[] = {crc32c_value(data, length), crc32c_extend(seed, data, length),
                              crc32c_extend(prefix, suffix, length - split)};
        if (fwrite(results, sizeof(results), 1, stdout) != 1 || munmap(mem, total)) return 2;
    }
}
