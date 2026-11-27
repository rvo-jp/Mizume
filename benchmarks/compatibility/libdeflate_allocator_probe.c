#include "libdeflate.h"

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <zlib.h>

enum owner { HOST, PRIVATE };
struct allocation {
    _Alignas(max_align_t) size_t bytes;
    enum owner owner;
};
struct ledger {
    size_t ceiling, live;
    unsigned attempts, allocated, freed, denied;
};
static struct ledger ledgers[] = {{.ceiling = SIZE_MAX}, {.ceiling = SIZE_MAX}};
static _Thread_local enum owner routed_owner;
static unsigned wrong_releases;

static void *allocate(enum owner owner, size_t bytes) {
    struct ledger *ledger = &ledgers[owner];
    ++ledger->attempts;
    if (bytes > ledger->ceiling - ledger->live || bytes > SIZE_MAX - sizeof(struct allocation)) {
        ++ledger->denied;
        return NULL;
    }
    struct allocation *allocation = malloc(sizeof(*allocation) + bytes);
    if (!allocation) return NULL;
    allocation->bytes = bytes;
    allocation->owner = owner;
    ledger->live += bytes;
    ++ledger->allocated;
    return allocation + 1;
}

static void release(void *pointer) {
    if (!pointer) return;
    struct allocation *allocation = (struct allocation *)pointer - 1;
    struct ledger *ledger = &ledgers[allocation->owner];
    ledger->live -= allocation->bytes;
    ++ledger->freed;
    free(allocation);
}

static void release_for(enum owner owner, void *pointer) {
    if (pointer && ((struct allocation *)pointer - 1)->owner != owner) ++wrong_releases;
    release(pointer);
}

static void *host_alloc(size_t bytes) { return allocate(HOST, bytes); }
static void host_free(void *pointer) { release_for(HOST, pointer); }
static void *private_alloc(size_t bytes) { return allocate(PRIVATE, bytes); }
static void private_free(void *pointer) { release_for(PRIVATE, pointer); }
static void *routed_alloc(size_t bytes) { return allocate(routed_owner, bytes); }

#if LIBDEFLATE_VERSION_MINOR >= 19
#ifdef SOURCE_CONTROL
extern struct libdeflate_compressor *select_allocator(int, void *(*)(size_t), void (*)(void *));
#else
static struct libdeflate_compressor *select_allocator(int level, void *(*allocate_bytes)(size_t),
                                                     void (*release_bytes)(void *)) {
    const struct libdeflate_options options = {
        .sizeof_options = sizeof(struct libdeflate_options),
        .malloc_func = allocate_bytes,
        .free_func = release_bytes,
    };
    return libdeflate_alloc_compressor_ex(level, &options);
}
#endif
#endif

static unsigned round_trips(struct libdeflate_compressor *compressor) {
    if (!compressor) return 0;
    uint8_t input[4096], encoded[8192], decoded[4096];
    const size_t lengths[] = {1, 64, sizeof(input)};
    unsigned passed = 0;
    for (unsigned pattern = 0; pattern < 3; ++pattern) {
        for (size_t j = 0; j < sizeof(input); ++j) {
            input[j] = pattern == 0 ? 0 : (uint8_t)(pattern == 1 ? j : (j / 19) % 11);
        }
        for (size_t i = 0; i < sizeof(lengths) / sizeof(lengths[0]); ++i) {
            const size_t written = libdeflate_zlib_compress(compressor, input, lengths[i], encoded, sizeof(encoded));
            unsigned long length = sizeof(decoded);
            if (written && written <= sizeof(encoded)
                && uncompress(decoded, &length, encoded, written) == Z_OK
                && length == lengths[i] && memcmp(decoded, input, length) == 0) {
                ++passed;
            }
        }
    }
    return passed;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    const bool global = strcmp(argv[1], "global") == 0;
    const bool routed = strcmp(argv[1], "routed") == 0;
    const bool scoped = strcmp(argv[1], "scoped") == 0;
    if (!global && !routed && !scoped && strcmp(argv[1], "default") != 0) return 2;
    if (!strcmp(argv[2], "deny")) ledgers[PRIVATE].ceiling = 0;
    else if (strcmp(argv[2], "allow")) return 2;

    // Change the process default only before any compressor is acquired.
    if (global) libdeflate_set_memory_allocator(private_alloc, private_free);
    else if (routed) libdeflate_set_memory_allocator(routed_alloc, release);
    else libdeflate_set_memory_allocator(host_alloc, host_free);

    struct libdeflate_compressor *sessions[3];
    unsigned routes[3];
    unsigned round_trip_counts[3];
    bool acquired[3];
    for (size_t i = 0; i < 3; ++i) {
        const bool private = i == 1;
        const unsigned host_before = ledgers[HOST].attempts;
        const unsigned private_before = ledgers[PRIVATE].attempts;
        if (private && scoped) {
#if LIBDEFLATE_VERSION_MINOR >= 19
            sessions[i] = select_allocator(6, private_alloc, private_free);
#else
            return 2;
#endif
        } else {
            if (private && routed) routed_owner = PRIVATE;
            sessions[i] = libdeflate_alloc_compressor(6);
            routed_owner = HOST;
        }
        acquired[i] = sessions[i] != NULL;
        routes[i] = (ledgers[HOST].attempts > host_before ? 1 : 0)
                  | (ledgers[PRIVATE].attempts > private_before ? 2 : 0);
    }
    const unsigned attempts_before_use = ledgers[HOST].attempts + ledgers[PRIVATE].attempts;
    for (size_t i = 0; i < 3; ++i) round_trip_counts[i] = round_trips(sessions[i]);
    const unsigned allocations_during_use = ledgers[HOST].attempts + ledgers[PRIVATE].attempts - attempts_before_use;
    // Release outside the acquisition context, with both host resources live.
    libdeflate_free_compressor(sessions[1]);
    const bool private_released_first = ledgers[PRIVATE].live == 0;
    libdeflate_free_compressor(sessions[2]);
    libdeflate_free_compressor(sessions[0]);

    printf("{\"routes\":[%u,%u,%u],\"acquired\":[%d,%d,%d],\"round_trips\":[%u,%u,%u],"
           "\"private_released_first\":%d,\"wrong_releases\":%u,\"attempts_during_use\":%u,\"ledgers\":[",
           routes[0], routes[1], routes[2], acquired[0], acquired[1], acquired[2], round_trip_counts[0],
           round_trip_counts[1], round_trip_counts[2], private_released_first, wrong_releases, allocations_during_use);
    for (unsigned i = 0; i < 2; ++i) {
        const struct ledger ledger = ledgers[i];
        printf("%s{\"attempts\":%u,\"allocated\":%u,\"freed\":%u,\"denied\":%u,\"live\":%zu}",
               i ? "," : "", ledger.attempts, ledger.allocated, ledger.freed, ledger.denied, ledger.live);
    }
    puts("]}");
    return 0;
}
