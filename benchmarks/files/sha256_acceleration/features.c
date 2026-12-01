#include <stdio.h>
#include <stdlib.h>
#include <sys/auxv.h>

unsigned long __real_getauxval(unsigned long key);

static unsigned queries;
static unsigned sha_calls;
static unsigned crc_calls;

unsigned long __wrap_getauxval(unsigned long key) {
    const unsigned long result = __real_getauxval(key);
    if (key != AT_HWCAP) {
        return result;
    }
    ++queries;
    return result & strtoul(getenv("MIZUME_PROBE_FEATURES"), NULL, 10);
}

void mizume_observe_sha(void) { ++sha_calls; }
void mizume_observe_crc(void) { ++crc_calls; }

__attribute__((destructor)) static void report(void) {
    fprintf(stderr, "%u %u %u\n", queries, sha_calls, crc_calls);
}
