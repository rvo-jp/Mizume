/* Read-only libzip source over a single descriptor and a compressed-byte cap. */
struct zip_source_budget {
    zip_error_t error;
    int fd;
    zip_uint64_t file_size;
    zip_uint64_t position;
    size_t remaining;
    size_t consumed;
};

static zip_int64_t reject_zip_source(struct zip_source_budget *source, int reason, int system) {
    zip_error_set(&source->error, reason, system);
    return -1;
}

static zip_int64_t read_zip_descriptor(struct zip_source_budget *source, void *buffer,
                                  zip_uint64_t requested) {
    if (source->position == source->file_size || requested == 0) {
        return 0;
    }
    const zip_uint64_t in_file = source->file_size - source->position;
    if (requested > in_file) {
        requested = in_file;
    }
    if (requested > source->remaining) {
        requested = source->remaining;
    }
    if (requested == 0) {
        return reject_zip_source(source, ZIP_ER_READ, EFBIG);
    }
    ssize_t count;
    do {
        count = pread(source->fd, buffer, (size_t)requested, (off_t)source->position);
    } while (count < 0 && errno == EINTR);
    if (count <= 0) {
        return reject_zip_source(source, ZIP_ER_READ, count < 0 ? errno : EIO);
    }
    source->position += (zip_uint64_t)count;
    source->remaining -= (size_t)count;
    source->consumed += (size_t)count;
    return count;
}

static zip_int64_t metered_zip_read(void *context, void *data, zip_uint64_t length,
                                   zip_source_cmd_t command) {
    struct zip_source_budget *source = context;
    switch (command) {
        case ZIP_SOURCE_OPEN:
            source->position = 0;
            return 0;
        case ZIP_SOURCE_READ:
            return read_zip_descriptor(source, data, length);
        case ZIP_SOURCE_CLOSE:
        case ZIP_SOURCE_FREE:
            return 0;
        case ZIP_SOURCE_STAT: {
            zip_stat_t *stats = data;
            if (length < sizeof(*stats)) {
                return reject_zip_source(source, ZIP_ER_INVAL, 0);
            }
            zip_stat_init(stats);
            stats->size = source->file_size;
            stats->valid = ZIP_STAT_SIZE;
            return sizeof(*stats);
        }
        case ZIP_SOURCE_ERROR:
            return zip_error_to_data(&source->error, data, length);
        case ZIP_SOURCE_SEEK: {
            const zip_int64_t offset = zip_source_seek_compute_offset(
                source->position, source->file_size, data, length, &source->error);
            if (offset < 0) {
                return -1;
            }
            source->position = (zip_uint64_t)offset;
            return 0;
        }
        case ZIP_SOURCE_TELL:
            return (zip_int64_t)source->position;
        case ZIP_SOURCE_SUPPORTS:
            return ZIP_SOURCE_SUPPORTS_SEEKABLE |
                ZIP_SOURCE_MAKE_COMMAND_BITMASK(ZIP_SOURCE_ACCEPT_EMPTY) |
                ZIP_SOURCE_MAKE_COMMAND_BITMASK(ZIP_SOURCE_SUPPORTS_REOPEN);
        case ZIP_SOURCE_ACCEPT_EMPTY:
            return 0;
        default:
            return reject_zip_source(source, ZIP_ER_OPNOTSUPP, 0);
    }
}
