#include <dlfcn.h>
#include <stdio.h>
#include "sqlite3.h"

static int matches_rows(int locked) {
    sqlite3 *db = NULL;
    sqlite3_stmt *rows = NULL;
    int matches = 0;
    if (sqlite3_open_v2("statement.sqlite", &db, SQLITE_OPEN_READONLY, NULL) == SQLITE_OK &&
        sqlite3_prepare_v2(db, "SELECT id FROM jobs ORDER BY id", -1, &rows, NULL) == SQLITE_OK) {
        matches = sqlite3_step(rows) == SQLITE_ROW && sqlite3_column_int(rows, 0) == 1;
        if (!locked)
            matches = matches && sqlite3_step(rows) == SQLITE_ROW && sqlite3_column_int(rows, 0) == 2;
        matches = matches && sqlite3_step(rows) == SQLITE_DONE;
    }
    if (sqlite3_finalize(rows) != SQLITE_OK) matches = 0;
    if (sqlite3_close(db) != SQLITE_OK) matches = 0;
    return matches;
}

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) return 3;
    int (*statement_result)(int) = (int (*)(int))dlsym(library, "statement_result");
    if (!statement_result) return 4;

    for (int locked = 0; locked <= 1; ++locked) {
        if (statement_result(locked) != (locked ? SQLITE_BUSY : SQLITE_OK)) return 40;
        if (!matches_rows(locked)) return 41;
        if (remove("statement.sqlite") != 0) return 5;
    }
    return dlclose(library) != 0;
}
