#include <stdint.h>

static uint8_t input[131072], output[131072];
#if defined(INVALID_WINDOW) || defined(INVALID_SECTIONS)
static uint32_t written;
#endif

uintptr_t input_address(void) { return (uintptr_t)input; }
uintptr_t output_address(void) {
#ifdef INVALID_ADDRESS
    return 655359;
#else
    return (uintptr_t)output;
#endif
}
uint32_t output_length(void) {
#ifdef INVALID_LENGTH
    return 131073;
#elif defined(INVALID_WINDOW) || defined(INVALID_SECTIONS)
    return written;
#else
    return 2;
#endif
}

int32_t decode(uint32_t length, uint32_t capacity) {
    (void)length;
    (void)capacity;
#ifdef WITH_IMPORT
    extern void request_host_service(void);
    request_host_service();
#elif defined(WITH_LOOP)
    static volatile unsigned counter;
    for (;;) ++counter;
#endif
    return 0;
}

#if defined(INVALID_WINDOW) || defined(INVALID_SECTIONS)
int32_t header(uint32_t length) {
    (void)length;
    for (unsigned i = 0; i < 16; ++i) output[i] = input[i + 8];
    for (unsigned i = 0; i < 32; ++i) output[i + 16] = input[i + 40];
#ifdef INVALID_SECTIONS
    output[0] ^= 1;
#endif
    written = 48;
    return 0;
}

int32_t locate(uint32_t length, uint64_t id) {
    (void)length;
    (void)id;
    for (unsigned i = 0; i < 8; ++i) output[i] = UINT8_MAX;
    output[8] = 1;
    written = 16;
    return 0;
}
#endif
