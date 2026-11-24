#ifndef COCTRA_BENCHMARK_CRC32C_RECORDS_H
#define COCTRA_BENCHMARK_CRC32C_RECORDS_H

#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
uint32_t crc32c_wire_record(uint32_t seed, const uint8_t *header, size_t header_size,
                            const uint8_t *payload, size_t payload_size);
uint32_t crc32c_archive_record(uint32_t seed, const uint8_t *header, size_t header_size,
                               const uint8_t *payload, size_t payload_size);
#ifdef __cplusplus
}
#endif
#endif
