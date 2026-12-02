#include <float.h>
#include <stdint.h>
#include <string.h>
#include <sqlite3ext.h>
#include "cents.h"

SQLITE_EXTENSION_INIT1

_Static_assert(sizeof(double) == sizeof(uint64_t) && FLT_RADIX == 2
               && DBL_MANT_DIG == 53 && DBL_MAX_EXP == 1024, "requires IEEE binary64");
_Static_assert(sizeof(sqlite3_int64) == sizeof(int64_t), "requires signed 64-bit SQLite integers");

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

    uint64_t word = 0;
    for (size_t k = 0; k < sizeof result; ++k) {
        word |= (uint64_t)result[k] << (k * 8);
    }
    const int64_t signed_word = word <= INT64_MAX
        ? (int64_t)word : -1 - (int64_t)(UINT64_MAX - word);
    sqlite3_result_int64(ctx, signed_word);
}

__attribute__((visibility("default")))
int sqlite3_auditcents_init(sqlite3 *db, char **message, const sqlite3_api_routines *api) {
    (void)message;
    SQLITE_EXTENSION_INIT2(api);
    return sqlite3_create_function_v2(db, "audit_cents", 1,
                                      SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY,
                                      NULL, cents, NULL, NULL, NULL);
}
