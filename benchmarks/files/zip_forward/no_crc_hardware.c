#include <asm/hwcap.h>
#include <sys/auxv.h>

unsigned long __real_getauxval(unsigned long type);

// The comparison uses the same emitted program with CRC32 omitted from its input.
unsigned long __wrap_getauxval(unsigned long type) {
    const unsigned long value = __real_getauxval(type);
    return type == AT_HWCAP ? value & ~(unsigned long)HWCAP_CRC32 : value;
}
