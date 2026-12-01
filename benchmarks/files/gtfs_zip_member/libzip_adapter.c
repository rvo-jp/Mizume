/* Versioned paired-line reader for a host-owned, metered archive. */
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <zip.h>
#include <zlib.h>

enum { bad_data = 65, no_memory = 66, io_error = 74 };

typedef int32_t (*zip_read_at)(void *, uint64_t, void *, size_t);

struct member_reader {
    zip_read_at read_at;
    void *context;
    uint64_t length;
    uint64_t position;
    int32_t host_failure;
    zip_error_t source_error;
    zip_t *archive;
    zip_file_t *member;
    uint64_t expanded_remaining;
    uint64_t compressed_remaining;
    uint32_t expected_crc;
    uLong crc;
    z_stream decoder;
    unsigned char compressed[32 * 1024];
    int deflated;
    int finished;
};

static zip_int64_t source_error(struct member_reader *reader, int error) {
    zip_error_set(&reader->source_error, error, 0);
    return -1;
}

static zip_int64_t read_archive(void *context, void *data, zip_uint64_t length,
                                zip_source_cmd_t command) {
    struct member_reader *reader = context;
    switch (command) {
        case ZIP_SOURCE_OPEN:
            reader->position = 0;
            return 0;
        case ZIP_SOURCE_READ: {
            const uint64_t remaining = reader->length - reader->position;
            const size_t count = length < remaining ? (size_t)length : (size_t)remaining;
            const int32_t status = count == 0 ? 0 : reader->read_at(reader->context, reader->position, data, count);
            if (status != 0) {
                reader->host_failure = status;
                return source_error(reader, ZIP_ER_READ);
            }
            reader->position += count;
            return (zip_int64_t)count;
        }
        case ZIP_SOURCE_CLOSE:
        case ZIP_SOURCE_FREE:
        case ZIP_SOURCE_ACCEPT_EMPTY:
            return 0;
        case ZIP_SOURCE_STAT: {
            zip_stat_t *stat = data;
            if (length < sizeof(*stat)) {
                return source_error(reader, ZIP_ER_INVAL);
            }
            zip_stat_init(stat);
            stat->size = reader->length;
            stat->valid = ZIP_STAT_SIZE;
            return sizeof(*stat);
        }
        case ZIP_SOURCE_ERROR:
            return zip_error_to_data(&reader->source_error, data, length);
        case ZIP_SOURCE_SEEK: {
            const zip_int64_t position = zip_source_seek_compute_offset(
                reader->position, reader->length, data, length, &reader->source_error);
            if (position < 0) {
                return -1;
            }
            reader->position = (uint64_t)position;
            return 0;
        }
        case ZIP_SOURCE_TELL:
            return (zip_int64_t)reader->position;
        case ZIP_SOURCE_SUPPORTS:
            return ZIP_SOURCE_SUPPORTS_SEEKABLE |
                ZIP_SOURCE_MAKE_COMMAND_BITMASK(ZIP_SOURCE_ACCEPT_EMPTY) |
                ZIP_SOURCE_MAKE_COMMAND_BITMASK(ZIP_SOURCE_SUPPORTS_REOPEN);
        default:
            return source_error(reader, ZIP_ER_OPNOTSUPP);
    }
}

static int32_t map_failure(const struct member_reader *reader, int error) {
    if (reader->host_failure != 0) {
        return reader->host_failure;
    }
    switch (error) {
        case ZIP_ER_MEMORY: return no_memory;
        case ZIP_ER_READ:
        case ZIP_ER_CLOSE: return io_error;
        default: return bad_data;
    }
}

static int32_t locate_member(struct member_reader *reader, const char *name, uint64_t maximum) {
    const zip_int64_t count = zip_get_num_entries(reader->archive, 0);
    if (count < 0) {
        return map_failure(reader, zip_error_code_zip(zip_get_error(reader->archive)));
    }
    zip_uint64_t selected = UINT64_MAX;
    for (zip_uint64_t index = 0; index < (zip_uint64_t)count; ++index) {
        const char *entry = zip_get_name(reader->archive, index, ZIP_FL_ENC_RAW);
        if (entry == NULL) {
            return map_failure(reader, zip_error_code_zip(zip_get_error(reader->archive)));
        }
        if (strcmp(name, entry) == 0) {
            if (selected != UINT64_MAX) {
                return bad_data;
            }
            selected = index;
        }
    }
    if (selected == UINT64_MAX) {
        return bad_data;
    }
    zip_stat_t stat;
    if (zip_stat_index(reader->archive, selected, 0, &stat) != 0) {
        return map_failure(reader, zip_error_code_zip(zip_get_error(reader->archive)));
    }
    const zip_uint64_t fields = ZIP_STAT_SIZE | ZIP_STAT_COMP_SIZE | ZIP_STAT_CRC
        | ZIP_STAT_COMP_METHOD | ZIP_STAT_ENCRYPTION_METHOD;
    if ((stat.valid & fields) != fields || stat.size > maximum || stat.encryption_method != ZIP_EM_NONE
        || (stat.comp_method != ZIP_CM_STORE && stat.comp_method != ZIP_CM_DEFLATE)) {
        return bad_data;
    }
    const int deflated = stat.comp_method == ZIP_CM_DEFLATE;
    reader->member = zip_fopen_index(reader->archive, selected, deflated ? ZIP_FL_COMPRESSED : 0);
    if (reader->member == NULL) {
        return map_failure(reader, zip_error_code_zip(zip_get_error(reader->archive)));
    }
    if (deflated) {
        const int status = inflateInit2(&reader->decoder, -MAX_WBITS);
        if (status != Z_OK) {
            return status == Z_MEM_ERROR ? no_memory : io_error;
        }
        reader->deflated = 1;
        reader->compressed_remaining = stat.comp_size;
        reader->expected_crc = stat.crc;
    }
    reader->expanded_remaining = stat.size;
    return 0;
}

int32_t mizume_zip_close_v1(void *context) {
    struct member_reader *reader = context;
    int32_t status = 0;
    if (reader->member != NULL) {
        const int error = zip_fclose(reader->member);
        if (error != 0) {
            status = map_failure(reader, error);
        }
    }
    if (reader->deflated && inflateEnd(&reader->decoder) != Z_OK && status == 0) {
        status = io_error;
    }
    if (reader->archive != NULL) {
        zip_discard(reader->archive);
    }
    zip_error_fini(&reader->source_error);
    free(reader);
    return status;
}

void *mizume_zip_open_v1(uint64_t size, zip_read_at read_at, void *context,
                        const char *member, uint64_t maximum, int32_t *status) {
    struct member_reader *reader = calloc(1, sizeof(*reader));
    if (reader == NULL) {
        *status = no_memory;
        return NULL;
    }
    reader->read_at = read_at;
    reader->context = context;
    reader->length = size;
    zip_error_init(&reader->source_error);
    zip_error_t error;
    zip_error_init(&error);
    zip_source_t *source = zip_source_function_create(read_archive, reader, &error);
    if (source != NULL) {
        reader->archive = zip_open_from_source(source, ZIP_RDONLY | ZIP_CHECKCONS, &error);
    }
    if (reader->archive == NULL) {
        if (source != NULL) {
            zip_source_free(source);
        }
        *status = map_failure(reader, zip_error_code_zip(&error));
    } else {
        *status = locate_member(reader, member, maximum);
    }
    zip_error_fini(&error);
    if (*status != 0) {
        mizume_zip_close_v1(reader);
        return NULL;
    }
    return reader;
}

static int32_t decode_deflate(struct member_reader *reader, void *bytes, size_t maximum, size_t *size) {
    if (reader->finished) {
        *size = 0;
        return 0;
    }
    if (maximum == 0 || maximum > UINT_MAX) {
        return io_error;
    }
    z_stream *decoder = &reader->decoder;
    decoder->next_out = bytes;
    decoder->avail_out = (uInt)maximum;
    int reached_end = 0;
    while (decoder->avail_out != 0 && !reached_end) {
        if (decoder->avail_in == 0 && reader->compressed_remaining != 0) {
            const size_t count = reader->compressed_remaining < sizeof reader->compressed
                ? (size_t)reader->compressed_remaining : sizeof reader->compressed;
            const zip_int64_t received = zip_fread(reader->member, reader->compressed, count);
            if (received < 0) {
                return map_failure(reader, zip_error_code_zip(zip_file_get_error(reader->member)));
            }
            if (received == 0) {
                return bad_data;
            }
            reader->compressed_remaining -= (uint64_t)received;
            decoder->next_in = reader->compressed;
            decoder->avail_in = (uInt)received;
        }
        const uInt input_before = decoder->avail_in;
        const uInt output_before = decoder->avail_out;
        const int status = inflate(decoder, Z_NO_FLUSH);
        reached_end = status == Z_STREAM_END;
        if (!reached_end && (status != Z_OK
            || (input_before == decoder->avail_in && output_before == decoder->avail_out))) {
            return status == Z_MEM_ERROR ? no_memory : bad_data;
        }
    }
    const size_t produced = maximum - decoder->avail_out;
    if (produced > reader->expanded_remaining) {
        return bad_data;
    }
    reader->expanded_remaining -= produced;
    reader->crc = crc32_z(reader->crc, bytes, produced);
    if (reached_end) {
        if (reader->expanded_remaining != 0 || reader->compressed_remaining != 0
            || decoder->avail_in != 0 || reader->crc != reader->expected_crc) {
            return bad_data;
        }
        reader->finished = 1;
    }
    *size = produced;
    return 0;
}

int32_t mizume_zip_read_v1(void *context, void *bytes, size_t capacity, size_t *size) {
    struct member_reader *reader = context;
    const size_t maximum = capacity <= reader->expanded_remaining ? capacity
        : (size_t)reader->expanded_remaining + 1;
    if (reader->deflated) {
        return decode_deflate(reader, bytes, maximum, size);
    }
    const zip_int64_t count = zip_fread(reader->member, bytes, maximum);
    if (count < 0) {
        return map_failure(reader, zip_error_code_zip(zip_file_get_error(reader->member)));
    }
    if ((uint64_t)count > reader->expanded_remaining || (count == 0 && reader->expanded_remaining != 0)) {
        return bad_data;
    }
    reader->expanded_remaining -= (uint64_t)count;
    *size = (size_t)count;
    return 0;
}
