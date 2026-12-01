#include "bridge.h"
#include "zones.h"
#ifdef MZ_GENERATED_LOAN
#include "zone_loan.h"
#endif

#include <stdbool.h>
#include <stdio.h>
#include <string.h>

static size_t packed(uint32_t kind, uint32_t value) {
    return ((size_t)kind << 32) | value;
}

struct mz_parquet_source *mz_stream_open(const uint8_t *storage, size_t length) {
    struct mz_parquet_source *source;
    if (length != sizeof(source) || storage == NULL) return NULL;
    memcpy(&source, storage, sizeof(source));
    if (source == NULL || source->stream == NULL || source->stream->release == NULL ||
        source->stream->get_schema == NULL || source->stream->get_next == NULL ||
        source->close_reader == NULL) {
        return NULL;
    }
    return source;
}

int32_t mz_stream_close(struct mz_parquet_source *source) {
    const int32_t code = source->close_reader(source->reader);
    if (source->stream->release == NULL) return -1;
    source->stream->release(source->stream);
    return (code != 0 || source->stream->release != NULL) ? -1 : 0;
}

int32_t mz_stream_schema(struct mz_parquet_source *source) {
    struct ArrowSchema schema = {0};
    struct ArrowArrayStream *stream = source->stream;
    if (stream->get_schema(stream, &schema) != 0 || schema.release == NULL) return -1;
    const bool valid = schema.format != NULL && strcmp(schema.format, "+s") == 0 &&
        schema.n_children == 1 && schema.children != NULL && schema.children[0] != NULL &&
        schema.children[0]->format != NULL && strcmp(schema.children[0]->format, "i") == 0 &&
        schema.children[0]->name != NULL && strcmp(schema.children[0]->name, "PULocationID") == 0 &&
        schema.children[0]->n_children == 0 && schema.children[0]->dictionary == NULL;
    schema.release(&schema);
    return valid ? 0 : -1;
}

static size_t summarize(const struct ArrowArray *root, struct mz_parquet_source *source,
                        size_t bank, size_t remaining) {
    if (bank > 1 || root->length < 0 || root->length > MZ_MAX_BATCH || root->offset != 0 ||
        root->null_count != 0 || root->n_children != 1 || root->children == NULL ||
        root->children[0] == NULL || root->dictionary != NULL) {
        return packed(MZ_BATCH_INVALID, 0);
    }
    const size_t rows = (size_t)root->length;
    if (rows > remaining) return packed(MZ_ROWS_EXCEEDED, 0);
    const struct ArrowArray *child = root->children[0];
    if (child->length != root->length || child->offset < 0 || child->n_children != 0 ||
        child->null_count < -1 || child->null_count > child->length || child->n_buffers != 2 ||
        child->buffers == NULL || child->dictionary != NULL) {
        return packed(MZ_BATCH_INVALID, 0);
    }
    const size_t offset = (size_t)child->offset;
    if (offset > SIZE_MAX / 4 - rows) return packed(MZ_BATCH_INVALID, 0);
    const uint8_t *values = NULL, *validity = NULL;
    size_t origin = 0, bitmap_bytes = 0;
    if (rows != 0) {
        if (child->buffers[1] == NULL || (child->buffers[0] == NULL && child->null_count != 0)) {
            return packed(MZ_BATCH_INVALID, 0);
        }
        values = (const uint8_t *)child->buffers[1] + 4 * offset;
        if (child->buffers[0] != NULL) {
            validity = (const uint8_t *)child->buffers[0] + offset / 8;
            origin = offset % 8;
            bitmap_bytes = (origin + rows + 7) / 8;
        }
    }
#ifdef MZ_GENERATED_LOAN
    const struct mz_args_parquet_count_zone_batch arguments = {
        .arg_values = {values, rows * 4},
        .arg_validity = {validity, bitmap_bytes},
        .arg_rows = rows,
        .arg_bit_origin = origin,
        .arg_previous_counts = {source->counts[bank], MZ_COUNTER_BYTES},
        .arg_next_counts = {source->counts[1-bank], MZ_COUNTER_BYTES},
    };
    int32_t code;
    if (!mz_loan_parquet_count_zone_batch(&arguments, &code)) return packed(MZ_BATCH_INVALID, 0);
#else
    const int32_t code = parquet_count_zone_batch(values, rows * 4, validity, bitmap_bytes, rows, origin,
                                                    source->counts[bank], MZ_COUNTER_BYTES,
                                                    source->counts[1-bank], MZ_COUNTER_BYTES);
#endif
    if (code > 0) return packed(MZ_ZONE_INVALID, (uint32_t)code);
    if (code == -2) return packed(MZ_OVERFLOW, 0);
    if (code != 0) return packed(MZ_BATCH_INVALID, 0);
    return packed(MZ_BATCH, (uint32_t)rows);
}

size_t mz_stream_next(struct mz_parquet_source *source, size_t bank, size_t remaining) {
    struct ArrowArray array = {0};
    struct ArrowArrayStream *stream = source->stream;
    if (stream->get_next(stream, &array) != 0) {
        const char *error = stream->get_last_error == NULL ? NULL : stream->get_last_error(stream);
        if (error != NULL) snprintf(source->error, sizeof(source->error), "%.*s", (int)sizeof(source->error)-1, error);
        return packed(MZ_READ_FAILED, 0);
    }
    if (array.release == NULL) return packed(MZ_END, 0);
    const size_t result = summarize(&array, source, bank, remaining);
    array.release(&array);
    return array.release == NULL ? result : packed(MZ_BATCH_INVALID, 0);
}
