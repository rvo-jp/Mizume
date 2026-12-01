#include <inttypes.h>
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

sqlite3 *mz_ledger_open(const char *path, size_t length) {
    if (length == 0 || length > 4096 || memchr(path, 0, length) != NULL) {
        return NULL;
    }
    char name[4097];
    memcpy(name, path, length);
    name[length] = 0;
    sqlite3 *db = NULL;
    if (sqlite3_open_v2(name, &db, SQLITE_OPEN_READONLY, NULL) != SQLITE_OK) {
        sqlite3_close(db);
        return NULL;
    }
    return db;
}

sqlite3_stmt *mz_ledger_prepare(sqlite3 *db, int32_t row) {
    sqlite3_stmt *statement = NULL;
    if (sqlite3_prepare_v2(db, "SELECT cents FROM ledger WHERE rowid=?1", -1, &statement, NULL) != SQLITE_OK
        || sqlite3_bind_int(statement, 1, row) != SQLITE_OK || sqlite3_step(statement) != SQLITE_ROW) {
        sqlite3_finalize(statement);
        return NULL;
    }
    return statement;
}

int32_t mz_ledger_value_bytes(sqlite3_stmt *statement, uint8_t *out, size_t capacity) {
    if (capacity != 8) {
        return 65;
    }
    const uint64_t bits = (uint64_t)sqlite3_column_int64(statement, 0);
    for (size_t i = 0; i < 8; ++i) {
        out[i] = (uint8_t)(bits >> (i * 8));
    }
    return 0;
}

int64_t mz_ledger_value_i64(sqlite3_stmt *statement) {
    return (int64_t)sqlite3_column_int64(statement, 0);
}

int32_t mz_ledger_render(sqlite3_stmt *statement, char *out, size_t capacity) {
    int count = snprintf(out, capacity, "%" PRId64 "\n", (int64_t)sqlite3_column_int64(statement, 0));
    return count > 0 && (size_t)count < capacity ? count : 0;
}

int64_t mz_ledger_bind_echo(int64_t input) {
    sqlite3 *database = NULL;
    sqlite3_stmt *query = NULL;
    int64_t output = INT64_C(17);
    if (sqlite3_open(":memory:", &database) == SQLITE_OK
        && sqlite3_prepare_v2(database, "SELECT ?1", -1, &query, NULL) == SQLITE_OK
        && sqlite3_bind_int64(query, 1, (sqlite3_int64)input) == SQLITE_OK
        && sqlite3_step(query) == SQLITE_ROW
        && sqlite3_column_type(query, 0) == SQLITE_INTEGER) {
        output = (int64_t)sqlite3_column_int64(query, 0);
    }
    const int finalized = sqlite3_finalize(query);
    const int closed = sqlite3_close(database);
    return finalized == SQLITE_OK && closed == SQLITE_OK ? output : INT64_C(17);
}
