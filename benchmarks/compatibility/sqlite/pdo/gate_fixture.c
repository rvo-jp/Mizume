#include <stddef.h>
#include <stdint.h>
#include "sqlite3.h"

/* The observer opens the file independently after this call returns. */
int32_t fixture_insert_sequence(const uint8_t *input, size_t length, int32_t mode) {
    if (!input || length < 2 || length > 5 || input[0] > 1) return -1;

    sqlite3 *database = NULL;
    sqlite3_stmt *statement = NULL;
    int32_t result = -1;
    if (sqlite3_open("jobs.sqlite", &database) != SQLITE_OK ||
        sqlite3_exec(database, "DROP TABLE IF EXISTS jobs; CREATE TABLE jobs (id INTEGER PRIMARY KEY)",
                     NULL, NULL, NULL) != SQLITE_OK ||
        (input[0] && sqlite3_exec(database, "INSERT INTO jobs VALUES (1)", NULL, NULL, NULL) != SQLITE_OK) ||
        sqlite3_prepare_v3(database, "INSERT INTO jobs VALUES (?)", -1,
                           SQLITE_PREPARE_PERSISTENT, &statement, NULL) != SQLITE_OK) {
        goto cleanup;
    }

    uint32_t packed = 0;
    for (size_t index = 1; index < length; ++index) {
        const int key = input[index];
        if (key < 1 || key > 3) goto cleanup;
        const int bound = sqlite3_bind_int(statement, 1, key);
        int status = bound;
        if (bound == SQLITE_OK) {
            const int step = sqlite3_step(statement);
            if (step == SQLITE_DONE || mode != 1) {
                const int reset = sqlite3_reset(statement);
                status = step == SQLITE_DONE ? reset : step;
            } else {
                status = step;
            }
            /* A second fault reports success after failing to preserve the last write. */
            if (mode == 2 && index == length - 1 && key == 3 && status == SQLITE_OK &&
                sqlite3_exec(database, "DELETE FROM jobs WHERE id = 3", NULL, NULL, NULL) != SQLITE_OK) {
                goto cleanup;
            }
        }
        packed |= (uint32_t)(status & 255) << (8 * (index - 1));
    }
    result = (int32_t)packed;

cleanup:
    sqlite3_finalize(statement);
    if (sqlite3_close(database) != SQLITE_OK) return -1;
    return result;
}
