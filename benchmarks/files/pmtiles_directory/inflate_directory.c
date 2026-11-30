#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <zlib.h>

#ifdef Z_SOLO
voidpf guest_allocate(voidpf, uInt, uInt);
void guest_release(voidpf, voidpf);
#endif

/* Decode exactly one complete gzip member within the caller's byte range. */
int32_t mizume_inflate_directory(const uint8_t *input, size_t length,
                                 uint8_t *output, size_t *output_length) {
    const size_t capacity = *output_length;
    *output_length = 0;
    if (length == 0 || length > UINT_MAX || capacity >= UINT_MAX) {
        return 65;
    }
    z_stream stream = {0};
#ifdef Z_SOLO
    stream.zalloc = guest_allocate;
    stream.zfree = guest_release;
#endif
    const int initialized = inflateInit2(&stream, 15 + 16);
    if (initialized != Z_OK) {
        return initialized == Z_MEM_ERROR ? 66 : 74;
    }
    stream.next_in = (Bytef *)input;
    stream.avail_in = (uInt)length;
    int32_t result = 65;
    uint8_t extra;
    for (;;) {
        const size_t available = capacity - stream.total_out;
        stream.next_out = available == 0 ? &extra : output + stream.total_out;
        stream.avail_out = available == 0 ? 1 : (uInt)available;
        const uLong before_in = stream.total_in;
        const uLong before_out = stream.total_out;
        const int status = inflate(&stream, Z_NO_FLUSH);
        if (stream.total_out > capacity) {
            break;
        }
        if (status == Z_STREAM_END) {
            if (stream.avail_in == 0) {
                result = 0;
            }
            break;
        }
        if (status == Z_MEM_ERROR) {
            result = 66;
            break;
        }
        if (status != Z_OK || (stream.total_in == before_in && stream.total_out == before_out)) {
            break;
        }
    }
    const size_t written = stream.total_out;
    if (inflateEnd(&stream) != Z_OK && result == 0) {
        return 74;
    }
    if (result == 0) {
        *output_length = written;
    }
    return result;
}
