#include "sqlite_finalize_fixture.h"

static sqlite3 *writer;
static sqlite3 *reader;
static sqlite3_stmt *reading;

int fixture_complete(void) {
    int first = sqlite3_finalize(reading);
    reading = 0;
    int second = sqlite3_close(reader);
    reader = 0;
    int third = sqlite3_close(writer);
    writer = 0;
    return first ? first : second ? second : third;
}

sqlite3_stmt *fixture_statement(int mode) {
    sqlite3_stmt *writing = 0;
    const char *path = "statement.sqlite";
    const char *insert = mode == 3 ? "INSERT INTO jobs VALUES (1) RETURNING id"
                                   : "INSERT INTO jobs VALUES (2) RETURNING id";
    if (mode < 0 || mode > 3) return 0;
    if (sqlite3_open(path, &writer) != SQLITE_OK ||
        sqlite3_exec(writer, "PRAGMA journal_mode=DELETE; CREATE TABLE jobs(id INTEGER PRIMARY KEY);"
                             "INSERT INTO jobs VALUES (1)", 0, 0, 0) != SQLITE_OK)
        goto fail;
    if (mode == 1 || mode == 2) {
        if (sqlite3_open(path, &reader) != SQLITE_OK ||
            sqlite3_prepare_v2(reader, "SELECT id FROM jobs", -1, &reading, 0) != SQLITE_OK ||
            sqlite3_step(reading) != SQLITE_ROW)
            goto fail;
    }
    if (sqlite3_prepare_v2(writer, insert, -1, &writing, 0) == SQLITE_OK) return writing;
fail:
    sqlite3_finalize(writing);
    fixture_complete();
    return 0;
}

int fixture_maybe_unlock(int mode) {
    if (mode != 2) return SQLITE_OK;
    int code = sqlite3_finalize(reading);
    reading = 0;
    return code;
}
