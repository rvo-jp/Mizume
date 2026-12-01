#include "probe.h"
#include <stdlib.h>
#include <string.h>

enum { SCHEMA_REJECTED = 65, NO_BATCH = 67, PROVIDER_FAILED = 74 };
enum { MAX_ROWS = 65536 };

struct mz_arrow_holder {
    struct mz_arrow_probe *probe;
    int32_t last_status;
};

struct mz_arrow_batch {
    struct mz_arrow_probe *probe;
    struct ArrowArray array;
    uint32_t number;
    int32_t status;
    bool scanned;
};

static void note(struct mz_arrow_probe *probe, uint32_t event) {
    if (probe->event_count < sizeof(probe->events) / sizeof(*probe->events)) {
        probe->events[probe->event_count++] = event;
    }
}

struct mz_arrow_holder *mz_hold_arrow_stream(const uint8_t *memory, size_t length) {
    struct mz_arrow_probe *probe;
    if (length != sizeof(probe) || memory == NULL) return NULL;
    memcpy(&probe, memory, sizeof(probe));
    if (probe == NULL || probe->stream == NULL || probe->stream->release == NULL || probe->stream_closed) return NULL;
    struct mz_arrow_holder *holder = calloc(1, sizeof(*holder));
    if (holder == NULL) return NULL;
    holder->probe = probe;
    note(probe, 1);
    return holder;
}

int32_t mz_check_arrow_schema(struct mz_arrow_holder *holder) {
    struct mz_arrow_probe *probe = holder->probe;
    struct ArrowSchema schema = {0};
    const int rc = probe->stream->get_schema(probe->stream, &schema);
    if (rc != 0 || schema.release == NULL) return PROVIDER_FAILED;
    const bool valid = schema.format != NULL && strcmp(schema.format, "+s") == 0 &&
        schema.n_children == 1 && schema.children != NULL && schema.children[0] != NULL &&
        schema.children[0]->format != NULL && strcmp(schema.children[0]->format, "i") == 0 &&
        schema.children[0]->n_children == 0 && schema.children[0]->dictionary == NULL;
    schema.release(&schema);
    note(probe, 2);
    return valid ? 0 : SCHEMA_REJECTED;
}

int32_t mz_finish_arrow_stream(struct mz_arrow_holder *holder) {
    struct mz_arrow_probe *probe = holder->probe;
    if (probe->stream_closed || probe->stream->release == NULL) return PROVIDER_FAILED;
    probe->stream->release(probe->stream);
    if (probe->stream->release != NULL) return PROVIDER_FAILED;
    probe->stream_closed = true;
    note(probe, 3);
    return 0;
}

void mz_drop_arrow_holder(struct mz_arrow_holder *holder) {
    struct mz_arrow_probe *probe = holder->probe;
    if (!probe->stream_closed && probe->stream->release != NULL) (void)mz_finish_arrow_stream(holder);
    note(probe, 4);
    free(holder);
}

static bool valid_column(const struct ArrowArray *root) {
    if (root->offset != 0 || root->null_count != 0 || root->n_children != 1 || root->children == NULL ||
        root->children[0] == NULL || root->length < 0 || root->length > MAX_ROWS) {
        return false;
    }
    const struct ArrowArray *column = root->children[0];
    return column->length == root->length && column->offset >= 0 &&
        column->offset <= MAX_ROWS - column->length &&
        column->n_buffers == 2 && column->buffers != NULL &&
        column->null_count >= -1 && column->null_count <= column->length &&
        (column->length == 0 || (column->buffers[1] != NULL &&
         (column->null_count == 0 || column->buffers[0] != NULL))) &&
        column->dictionary == NULL;
}

static struct mz_arrow_batch *next_batch(struct mz_arrow_holder *holder) {
    struct mz_arrow_probe *probe = holder->probe;
    struct mz_arrow_batch *batch = calloc(1, sizeof(*batch));
    if (batch == NULL) return NULL;
    batch->probe = probe;
    batch->number = ++probe->next_batch;
    batch->status = PROVIDER_FAILED;
    if (probe->stream_closed) return batch;
    int code = probe->stream->get_next(probe->stream, &batch->array);
    if (code != 0) {
        note(probe, 60 + batch->number);
    } else if (batch->array.release == NULL) {
        batch->status = NO_BATCH;
        note(probe, 50 + batch->number);
    } else {
        batch->status = valid_column(&batch->array) ? 0 : SCHEMA_REJECTED;
        note(probe, 10 + batch->number);
    }
    return batch;
}

size_t mz_arrow_batch_rows(struct mz_arrow_batch *batch) {
    if (!batch->probe->stream_closed || batch->status != 0 || batch->array.release == NULL) return 0;
    batch->scanned = true;
    note(batch->probe, 20 + batch->number);
    return (size_t)batch->array.length;
}

size_t mz_arrow_batch_cell(struct mz_arrow_batch *batch, size_t index) {
    if (!batch->scanned || index >= (size_t)batch->array.length) return 0;
    const struct ArrowArray *column = batch->array.children[0];
    const size_t offset = (size_t)column->offset + index;
    const uint8_t *validity = column->buffers[0];
    if (validity != NULL && (validity[offset >> 3] & (1u << (offset & 7))) == 0) return 0;
    int32_t value;
    memcpy(&value, (const uint8_t *)column->buffers[1] + 4 * offset, sizeof(value));
    return ((size_t)1 << 32) | (uint32_t)value;
}

void mz_release_arrow_batch(struct mz_arrow_batch *batch) {
    if (batch->array.release != NULL) {
        batch->array.release(&batch->array);
        note(batch->probe, 30 + batch->number);
    }
    free(batch);
}

struct mz_arrow_batch *mz_acquire_arrow_batch(struct mz_arrow_holder *holder) {
    struct mz_arrow_batch *batch = next_batch(holder);
    holder->last_status = batch == NULL ? 66 : batch->status;
    if (holder->last_status != 0) {
        if (batch != NULL) mz_release_arrow_batch(batch);
        return NULL;
    }
    return batch;
}

int32_t mz_arrow_next_status(struct mz_arrow_holder *holder) { return holder->last_status; }
