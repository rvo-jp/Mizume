#include "catalog_row.h"
#include "catalog_loan.h"

#include <inttypes.h>
#include <sqlite3.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { MAX_ROWS = 65000 };

static int next_summary(sqlite3_stmt *row, bool generated, size_t *result) {
    if (sqlite3_column_type(row, 0) != SQLITE_BLOB || sqlite3_column_type(row, 1) != SQLITE_BLOB) {
        return 65;
    }
    sqlite3 *database = sqlite3_db_handle(row);
    const uint8_t *key = sqlite3_column_blob(row, 0);
    if (key == NULL) return sqlite3_errcode(database) == SQLITE_NOMEM ? 74 : 65;
    const int key_bytes = sqlite3_column_bytes(row, 0);
    if (key_bytes < 1) return sqlite3_errcode(database) == SQLITE_NOMEM ? 74 : 65;
    const uint8_t *name = sqlite3_column_blob(row, 1);
    if (name == NULL && sqlite3_errcode(database) == SQLITE_NOMEM) return 74;
    const int name_bytes = sqlite3_column_bytes(row, 1);
    if (name_bytes == 0 && sqlite3_errcode(database) == SQLITE_NOMEM) return 74;
    if (name_bytes < 0) return 65;
    if (generated) {
        const struct mz_args_catalog_row_summary args = {
            .arg_stop_id = {key, (size_t)key_bytes}, .arg_name = {name, (size_t)name_bytes}
        };
        return mz_loan_catalog_row_summary(&args, result) ? 0 : 65;
    }
    if (key_bytes > 256 || name_bytes > 1024 || (name_bytes != 0 && name == NULL)) {
        return 65;
    }
    *result = catalog_row_summary(key, (size_t)key_bytes, name, (size_t)name_bytes);
    return 0;
}

static int inspect(const char *input, bool generated) {
    sqlite3 *database = NULL;
    sqlite3_stmt *cursor = NULL;
    size_t rows = 0;
    const char *query = "SELECT stop_id,name FROM stops ORDER BY stop_id";
    size_t *summaries = calloc(MAX_ROWS, sizeof(*summaries));
    if (summaries == NULL) return 74;
    int status = 74;
    if (sqlite3_open_v2(input, &database, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK &&
        sqlite3_prepare_v3(database, query, -1, 0, &cursor, NULL) == SQLITE_OK) {
        while (true) {
            const int next = sqlite3_step(cursor);
            if (next == SQLITE_DONE) {
                status = 0;
                break;
            }
            if (next != SQLITE_ROW) {
                status = 74;
                break;
            }
            status = rows == MAX_ROWS ? 65 : next_summary(cursor, generated, &summaries[rows]);
            if (status != 0) break;
            ++rows;
        }
    }
    if (sqlite3_finalize(cursor) != SQLITE_OK && status == 0) status = 74;
    if (sqlite3_close(database) != SQLITE_OK && status == 0) status = 74;
    if (status == 0) {
        for (size_t i = 0; i < rows; ++i) {
            if (printf("%016" PRIx64 "\n", (uint64_t)summaries[i]) < 0) {
                status = 74;
                break;
            }
        }
        if (fflush(stdout) < 0) status = 74;
    }
    free(summaries);
    return status;
}

int main(int argc, char **argv) {
    bool generated = true;
    if (argc == 3 && strcmp(argv[1], "--direct") == 0) {
        generated = false;
        ++argv;
        --argc;
    }
    return argc == 2 ? inspect(argv[1], generated) : 64;
}
