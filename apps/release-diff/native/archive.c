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
    size_t compressed_limit;
    size_t expanded_limit;
    int32_t status;
    int expanded;
};

enum { invalid_data = 65, out_of_memory = 66, io_error = 74 };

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

static int read_block(int fd, size_t offset, uint8_t *out, size_t count) {
    size_t received = 0;
    while (received < count) {
        const ssize_t size = pread(fd, out + received, count - received, (off_t)(offset + received));
        if (size < 0 && errno == EINTR) continue;
        if (size <= 0) return io_error;
        received += (size_t)size;
    }
    return 0;
}

struct gzip_input *verified_gzip_open(size_t compressed_limit, size_t expanded_limit) {
    struct gzip_input *archive = calloc(1, sizeof(*archive));
    if (archive == NULL) return NULL;
    archive->compressed_limit = compressed_limit;
    archive->expanded_limit = expanded_limit;
    archive->fd = private_temporary_fd();
    archive->status = archive->fd < 0 ? io_error : 0;
    return archive;
}

int32_t verified_gzip_stage(struct gzip_input *archive, const uint8_t *data, size_t count) {
    if (archive->status != 0) return archive->status;
    if (archive->expanded || count > archive->compressed_limit - archive->extent)
        return archive->status = invalid_data;
    archive->status = write_block(archive->fd, data, count);
    if (archive->status == 0) archive->extent += count;
    return archive->status;
}

int32_t verified_gzip_expand(struct gzip_input *archive) {
    if (archive->status != 0) return archive->status;
    if (archive->expanded || archive->extent == 0) return archive->status = invalid_data;
    z_stream stream = {0};
    int result = inflateInit2(&stream, MAX_WBITS + 16);
    if (result != Z_OK) return archive->status = result == Z_MEM_ERROR ? out_of_memory : invalid_data;
    const int output = private_temporary_fd();
    if (output < 0) {
        inflateEnd(&stream);
        return archive->status = io_error;
    }

    uint8_t compressed[32768];
    uint8_t expanded[32768];
    size_t consumed = 0;
    size_t written = 0;
    archive->status = invalid_data;
    for (;;) {
        if (stream.avail_in == 0 && consumed < archive->extent) {
            size_t count = archive->extent - consumed;
            if (count > sizeof(compressed)) count = sizeof(compressed);
            if (read_block(archive->fd, consumed, compressed, count) != 0) {
                archive->status = io_error;
                break;
            }
            stream.next_in = compressed;
            stream.avail_in = (uInt)count;
            consumed += count;
        }
        const uInt previous_input = stream.avail_in;
        stream.next_out = expanded;
        stream.avail_out = sizeof(expanded);
        result = inflate(&stream, Z_NO_FLUSH);
        const size_t size = sizeof(expanded) - stream.avail_out;
        if (result == Z_MEM_ERROR) {
            archive->status = out_of_memory;
            break;
        }
        if ((result != Z_OK && result != Z_STREAM_END) || size > archive->expanded_limit - written) break;
        if (write_block(output, expanded, size) != 0) {
            archive->status = io_error;
            break;
        }
        written += size;
        if (result == Z_STREAM_END) {
            if (stream.avail_in == 0 && consumed == archive->extent) archive->status = 0;
            break;
        }
        if (size == 0 && stream.avail_in == previous_input) break;
    }
    if (inflateEnd(&stream) != Z_OK && archive->status == 0) archive->status = io_error;
    if (close(archive->fd) != 0 && archive->status == 0) archive->status = io_error;
    archive->fd = -1;
    if (archive->status == 0) {
        archive->fd = output;
        archive->extent = written;
        archive->expanded = 1;
    } else {
        close(output);
    }
    return archive->status;
}

size_t verified_gzip_extent(struct gzip_input *archive) { return archive->extent; }

int32_t verified_gzip_read_at(struct gzip_input *archive, size_t offset, uint8_t *out, size_t count) {
    if (archive->status != 0 || !archive->expanded || offset > archive->extent || count > archive->extent - offset)
        return invalid_data;
    return read_block(archive->fd, offset, out, count);
}

int32_t verified_gzip_close(struct gzip_input *archive) {
    int32_t status = archive->fd >= 0 && close(archive->fd) != 0 ? io_error : 0;
    free(archive);
    return status;
}
