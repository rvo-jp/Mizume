#include <float.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <sqlite3ext.h>
#include "cents.h"

SQLITE_EXTENSION_INIT1

_Static_assert(sizeof(double) == sizeof(uint64_t) && FLT_RADIX == 2
               && DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024, "requires IEEE binary64");
_Static_assert(sizeof(sqlite3_int64) == sizeof(int64_t), "requires signed 64-bit SQLite integers");

static uint64_t little_word(const uint8_t result[8]) {
    uint64_t word = 0;
    for (size_t k = 0; k < 8; ++k) {
        word |= (uint64_t)result[k] << (k * 8);
    }
    return word;
}

static void result_word(sqlite3_context *ctx, uint64_t word) {
    const int64_t value = word <= INT64_MAX ? (int64_t)word : -1 - (int64_t)(UINT64_MAX - word);
    sqlite3_result_int64(ctx, value);
}

static void cents(sqlite3_context *ctx, int count, sqlite3_value **arguments) {
    (void)count;
    const int kind = sqlite3_value_type(arguments[0]);
    if (kind == SQLITE_NULL) {
        sqlite3_result_null(ctx);
        return;
    }
    if (kind != SQLITE_FLOAT) {
        sqlite3_result_error(ctx, "audit_cents requires REAL or NULL", -1);
        return;
    }

    const double amount = sqlite3_value_double(arguments[0]);
    uint64_t bits;
    memcpy(&bits, &amount, sizeof bits);
    uint8_t result[8];
    if (decode_cents((uint32_t)(bits >> 32), (uint32_t)bits, result, sizeof result) != 0) {
        sqlite3_result_error(ctx, "audit_cents rejected a nonfinite or out-of-range REAL", -1);
        return;
    }

    result_word(ctx, little_word(result));
}

typedef struct {
    uint64_t high;
    uint64_t low;
    uint64_t count;
    bool failed;
} total;

static void sum_step(sqlite3_context *ctx, int count, sqlite3_value **arguments) {
    (void)count;
    total *state = sqlite3_aggregate_context(ctx, sizeof(total));
    if (!state) {
        sqlite3_result_error_nomem(ctx);
        return;
    }
    if (state->failed) return;
    const int kind = sqlite3_value_type(arguments[0]);
    if (kind == SQLITE_NULL) return;
    if (kind != SQLITE_INTEGER || state->count == INT64_MAX) {
        state->failed = true;
        sqlite3_result_error(ctx, "audit_sum_cents requires INTEGER or NULL within the row bound", -1);
        return;
    }
    // signed64 values with at most INT64_MAX terms fit exactly in signed128.
    const uint64_t next = (uint64_t)sqlite3_value_int64(arguments[0]);
    uint8_t result[16];
    if (cents_sum_step(state->high, state->low, next, result, sizeof result) != 0) {
        state->failed = true;
        sqlite3_result_error(ctx, "audit_sum_cents could not update its state", -1);
        return;
    }
    state->high = little_word(result);
    state->low = little_word(result + 8);
    ++state->count;
}

static void sum_final(sqlite3_context *ctx) {
    const total *state = sqlite3_aggregate_context(ctx, 0);
    if (!state || (!state->failed && state->count == 0)) {
        sqlite3_result_null(ctx);
        return;
    }
    if (state->failed) return;
    uint8_t result[8];
    if (cents_sum_finish(state->high, state->low, result, sizeof result) != 0) {
        sqlite3_result_error(ctx, "audit_sum_cents final result exceeds signed64", -1);
        return;
    }
    result_word(ctx, little_word(result));
}

__attribute__((visibility("default")))
int sqlite3_auditcents_init(sqlite3 *db, char **message, const sqlite3_api_routines *api) {
    (void)message;
    SQLITE_EXTENSION_INIT2(api);
    const int flags = SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY;
    const int rounding = sqlite3_create_function_v2(db, "audit_cents", 1, flags,
                                                     NULL, cents, NULL, NULL, NULL);
    if (rounding != SQLITE_OK) return rounding;
    const int sum = sqlite3_create_function_v2(db, "audit_sum_cents", 1, flags,
                                               NULL, NULL, sum_step, sum_final, NULL);
    if (sum != SQLITE_OK) {
        sqlite3_create_function_v2(db, "audit_cents", 1, flags, NULL, NULL, NULL, NULL, NULL);
    }
    return sum;
}
