// Use the mature library through the same bounded file runtime as the experiment.
#include <bit>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <crc32c/crc32c.h>

extern "C" {
struct read_budget {
    std::uint64_t per_read;
    std::uint64_t remaining;
    std::uint64_t *shared_remaining;
};
struct bytes;
struct fold_schedule;
using fold_chunk = void (*)(void *, const unsigned char *, std::size_t);
void mizume_file_fold(const char *, read_budget *, void *, fold_chunk, std::uint32_t,
                      const fold_schedule *);
bytes *mizume_bytes_new(bytes *, const char *, read_budget *);
void mizume_bytes_append_i32(bytes *, std::int32_t);
void mizume_bytes_save(const bytes *, const char *);
void mizume_bytes_drop(bytes *);
}

extern "C" void update(void *state, const unsigned char *data, std::size_t length) {
    auto &checksum = *static_cast<std::uint32_t *>(state);
    checksum = crc32c_extend(checksum, data, length);
}

int main(int argc, char **argv) {
    if (argc != 3) {
        return 64;
    }
    constexpr std::uint64_t unlimited = std::numeric_limits<std::uint64_t>::max();
    read_budget budget{unlimited, unlimited, nullptr};
    std::uint32_t state = 0;
    mizume_file_fold(argv[1], &budget, &state, update, INPUT_BUFFER_BYTES, nullptr);
    bytes *result = mizume_bytes_new(nullptr, nullptr, nullptr);
    mizume_bytes_append_i32(result, std::bit_cast<std::int32_t>(state));
    mizume_bytes_save(result, argv[2]);
    mizume_bytes_drop(result);
    return 0;
}
