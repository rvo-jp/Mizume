#define _POSIX_C_SOURCE 200809L
#define ZLIB_CONST
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <zlib.h>

struct gzip_input {
    int fd;
    size_t extent;
    int32_t status;
};

enum { invalid_data = 65, out_of_memory = 66, io_error = 74 };
enum { compressed_max = 8 << 20, expanded_max = 64 << 20 };

static int private_temporary_fd(void) {
    FILE *temporary = tmpfile();
    if (temporary == NULL) return -1;
    int fd;
    do {
        fd = fcntl(fileno(temporary), F_DUPFD_CLOEXEC, STDERR_FILENO + 1);
    } while (fd < 0 && errno == EINTR);
    if (fclose(temporary) != 0) {
        if (fd >= 0) close(fd);
        return -1;
    }
    return fd;
}

static int write_block(int fd, const uint8_t *data, size_t size) {
    while (size != 0) {
        const ssize_t count = write(fd, data, size);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) return io_error;
        data += count;
        size -= (size_t)count;
    }
    return 0;
}

struct gzip_input *verified_gzip_open(const uint8_t *data, size_t count, size_t limit) {
    struct gzip_input *archive = calloc(1, sizeof(*archive));
    if (archive == NULL) return NULL;
    archive->fd = -1;
    archive->status = invalid_data;
    if (count == 0 || count > compressed_max || limit > expanded_max) return archive;

    z_stream stream = {.next_in = data, .avail_in = (uInt)count};
    int result = inflateInit2(&stream, MAX_WBITS + 16);
    if (result != Z_OK) {
        archive->status = result == Z_MEM_ERROR ? out_of_memory : invalid_data;
        return archive;
    }
    const int output = private_temporary_fd();
    if (output < 0) {
        inflateEnd(&stream);
        archive->status = io_error;
        return archive;
    }

    uint8_t block[32768];
    size_t written = 0;
    for (;;) {
        const uInt previous_input = stream.avail_in;
        stream.next_out = block;
        stream.avail_out = sizeof(block);
        result = inflate(&stream, Z_NO_FLUSH);
        const size_t size = sizeof(block) - stream.avail_out;
        if (result == Z_MEM_ERROR) {
            archive->status = out_of_memory;
            break;
        }
        if ((result != Z_OK && result != Z_STREAM_END) || size > limit - written) break;
        if (write_block(output, block, size) != 0) {
            archive->status = io_error;
            break;
        }
        written += size;
        if (result == Z_STREAM_END) {
            if (stream.avail_in == 0) archive->status = 0;
            break;
        }
        if (size == 0 && stream.avail_in == previous_input) break;
    }
    if (inflateEnd(&stream) != Z_OK && archive->status == 0) archive->status = io_error;
    if (archive->status == 0) {
        archive->fd = output;
        archive->extent = written;
    } else {
        close(output);
    }
    return archive;
}

int32_t verified_gzip_status(const struct gzip_input *archive) { return archive->status; }
size_t verified_gzip_extent(const struct gzip_input *archive) { return archive->extent; }

int32_t verified_gzip_read_at(struct gzip_input *archive, size_t offset, uint8_t *out, size_t count) {
    if (archive->status != 0 || offset > archive->extent || count > archive->extent - offset) return invalid_data;
    size_t read = 0;
    while (read < count) {
        const ssize_t size = pread(archive->fd, out + read, count - read, (off_t)(offset + read));
        if (size < 0 && errno == EINTR) continue;
        if (size <= 0) return io_error;
        read += (size_t)size;
    }
    return 0;
}

int32_t verified_gzip_close(struct gzip_input *archive) {
    int32_t status = archive->fd >= 0 && close(archive->fd) != 0 ? io_error : 0;
    free(archive);
    return status;
}
