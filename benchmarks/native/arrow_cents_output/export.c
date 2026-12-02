#include "export.h"
#include "result.h"
#include "result_layout.h"

#include <errno.h>
#include <string.h>

#if __BYTE_ORDER__ != __ORDER_LITTLE_ENDIAN__
#error "The proof uses little-endian Arrow hosts"
#endif

static uint64_t read_word(const uint8_t *bytes) {
    uint64_t value;
    memcpy(&value, bytes, sizeof(value));
    return value;
}

static int build_schema(struct ArrowSchema *schema) {
    const char *names[] = {"location_id", "trips", "known_totals", "total_cents"};
    int error = ArrowSchemaSetTypeStruct(schema, 4);
    if (error) return error;
    schema->flags &= ~ARROW_FLAG_NULLABLE;
    for (int column = 0; column < 4; ++column) {
        struct ArrowSchema *child = schema->children[column];
        if (column == 3) {
            error = ArrowSchemaSetTypeDecimal(child, NANOARROW_TYPE_DECIMAL128, 38, 0);
        } else {
            error = ArrowSchemaSetType(child, column == 0 ? NANOARROW_TYPE_INT32 : NANOARROW_TYPE_UINT64);
        }
        if (error) return error;
        error = ArrowSchemaSetName(child, names[column]);
        if (error) return error;
        if (column == 0) {
            child->flags |= ARROW_FLAG_NULLABLE;
        } else {
            child->flags &= ~ARROW_FLAG_NULLABLE;
        }
    }
    return NANOARROW_OK;
}

static int append_rows(struct ArrowArray *array, const uint8_t *rows, int count) {
    int error = ArrowArrayStartAppending(array);
    if (error) return error;
    struct ArrowDecimal cents;
    ArrowDecimalInit(&cents, 128, 38, 0);
    struct ArrowArray **column = array->children;
    for (int row = 0; row < count; ++row) {
        const uint8_t *slot = rows + (size_t)row * MZ_RESULT_ROW_BYTES;
        const uint64_t location = read_word(slot);
        error = location == 0 ? ArrowArrayAppendNull(column[0], 1)
                              : ArrowArrayAppendInt(column[0], (int64_t)location);
        if (error) return error;
        error = ArrowArrayAppendUInt(column[1], read_word(slot + 8));
        if (error) return error;
        error = ArrowArrayAppendUInt(column[2], read_word(slot + 16));
        if (error) return error;
        ArrowDecimalSetBytes(&cents, slot + 24);
        error = ArrowArrayAppendDecimal(column[3], &cents);
        if (error) return error;
        error = ArrowArrayFinishElement(array);
        if (error) return error;
    }
    return ArrowArrayFinishBuildingDefault(array, NULL);
}

int mizume_cents_arrow_batch(const uint8_t *state, size_t state_bytes,
                            struct ArrowSchema *schema, struct ArrowArray *array) {
    if (!state || !schema || !array || schema->release || array->release ||
            state_bytes != MZ_RESULT_STATE_BYTES) return EINVAL;
    uint8_t rows[MZ_MAX_RESULT_ROWS * MZ_RESULT_ROW_BYTES];
    const int count = mizume_project_cents_rows(state, state_bytes, rows, sizeof(rows));
    if (count < 0 || count > MZ_MAX_RESULT_ROWS) return EINVAL;

    struct ArrowSchema pending_schema;
    ArrowSchemaInit(&pending_schema);
    struct ArrowArray pending_array = {0};
    int error = build_schema(&pending_schema);
    if (!error) error = ArrowArrayInitFromSchema(&pending_array, &pending_schema, NULL);
    if (!error) error = append_rows(&pending_array, rows, count);
    if (!error) {
        ArrowSchemaMove(&pending_schema, schema);
        ArrowArrayMove(&pending_array, array);
    }
    if (pending_array.release) ArrowArrayRelease(&pending_array);
    if (pending_schema.release) ArrowSchemaRelease(&pending_schema);
    return error;
}
