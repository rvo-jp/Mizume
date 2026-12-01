#define _POSIX_C_SOURCE 200809L
#define ZLIB_CONST
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <zlib.h>

enum { gzip_window = 32 * 1024 };

struct gzip_input {
    int fd;
    size_t compressed_extent;
    size_t compressed_limit;
    size_t expanded_limit;
    size_t declared_extent;
    size_t compressed_loaded;
    size_t window_offset;
    size_t window_length;
    int32_t status;
    int started;
    int ended;
    z_stream stream;
    uint8_t compressed[gzip_window];
    uint8_t window[gzip_window];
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
    if (archive->started || count > archive->compressed_limit - archive->compressed_extent)
        return archive->status = invalid_data;
    archive->status = write_block(archive->fd, data, count);
    if (archive->status == 0) archive->compressed_extent += count;
    return archive->status;
}

int32_t verified_gzip_start(struct gzip_input *archive) {
    if (archive->status != 0) return archive->status;
    if (archive->started || archive->compressed_extent < 18)
        return archive->status = invalid_data;

    // The verified snapshot's ISIZE is a provisional bound for the tar scan.
    // inflate still has to reach a valid trailer and consume the exact file.
    uint8_t trailer[4];
    int32_t status = read_block(archive->fd, archive->compressed_extent - sizeof(trailer),
                                trailer, sizeof(trailer));
    if (status != 0) return archive->status = status;
    archive->declared_extent = (size_t)trailer[0] | (size_t)trailer[1] << 8
        | (size_t)trailer[2] << 16 | (size_t)trailer[3] << 24;
    if (archive->declared_extent > archive->expanded_limit)
        return archive->status = invalid_data;

    const int result = inflateInit2(&archive->stream, MAX_WBITS + 16);
    if (result != Z_OK)
        return archive->status = result == Z_MEM_ERROR ? out_of_memory : invalid_data;
    archive->started = 1;
    return 0;
}

static int32_t next_window(struct gzip_input *archive) {
    archive->window_offset += archive->window_length;
    archive->window_length = 0;
    z_stream *stream = &archive->stream;
    while (archive->window_length < sizeof(archive->window) && !archive->ended) {
        if (stream->avail_in == 0 && archive->compressed_loaded < archive->compressed_extent) {
            size_t count = archive->compressed_extent - archive->compressed_loaded;
            if (count > sizeof(archive->compressed)) count = sizeof(archive->compressed);
            int32_t status = read_block(archive->fd, archive->compressed_loaded,
                                        archive->compressed, count);
            if (status != 0) return archive->status = status;
            stream->next_in = archive->compressed;
            stream->avail_in = (uInt)count;
            archive->compressed_loaded += count;
        }
        const uInt before_input = stream->avail_in;
        const uInt capacity = sizeof(archive->window) - archive->window_length;
        stream->next_out = archive->window + archive->window_length;
        stream->avail_out = capacity;
        int result = inflate(stream, Z_NO_FLUSH);
        if (result == Z_MEM_ERROR) return archive->status = out_of_memory;
        if (result != Z_OK && result != Z_STREAM_END) return archive->status = invalid_data;
        const size_t produced = capacity - stream->avail_out;
        const size_t position = archive->window_offset + archive->window_length;
        if (produced > archive->declared_extent - position)
            return archive->status = invalid_data;
        archive->window_length += produced;
        if (result == Z_STREAM_END) {
            if (archive->window_offset + archive->window_length != archive->declared_extent
                || stream->avail_in != 0 || archive->compressed_loaded != archive->compressed_extent)
                return archive->status = invalid_data;
            archive->ended = 1;
        } else if (produced == 0 && stream->avail_in == before_input) {
            return archive->status = invalid_data;
        }
    }
    return 0;
}

size_t verified_gzip_extent(struct gzip_input *archive) { return archive->declared_extent; }

int32_t verified_gzip_read_at(struct gzip_input *archive, size_t offset, uint8_t *out, size_t count) {
    if (archive->status != 0) return archive->status;
    if (!archive->started || offset < archive->window_offset || offset > archive->declared_extent
        || count > archive->declared_extent - offset)
        return invalid_data;
    while (count != 0) {
        const size_t window_end = archive->window_offset + archive->window_length;
        if (offset >= window_end) {
            if (archive->ended) return invalid_data;
            const int32_t status = next_window(archive);
            if (status != 0) return status;
        } else {
            const size_t available = window_end - offset;
            const size_t copied = available < count ? available : count;
            memcpy(out, archive->window + (offset - archive->window_offset), copied);
            count -= copied;
            offset += copied;
            out += copied;
        }
    }
    return 0;
}

int32_t verified_gzip_finish(struct gzip_input *archive) {
    if (!archive->started) return invalid_data;
    while (archive->status == 0 && !archive->ended) next_window(archive);
    return archive->status;
}

int32_t verified_gzip_close(struct gzip_input *archive) {
    int32_t status = archive->started && !archive->ended ? invalid_data : 0;
    if (archive->started && inflateEnd(&archive->stream) != Z_OK && status == 0) status = io_error;
    if (archive->fd >= 0 && close(archive->fd) != 0 && status == 0) status = io_error;
    free(archive);
    return status;
}
