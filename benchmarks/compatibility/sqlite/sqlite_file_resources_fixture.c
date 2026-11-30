#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "sqlite3.h"

sqlite3 *open_shape_index(const char *path, size_t length) {
    if (path == NULL || length == 0 || length == SIZE_MAX ||
        memchr(path, '\0', length) != NULL ||
        (length == sizeof(":memory:") - 1 && memcmp(path, ":memory:", length) == 0)) {
        return NULL;
    }

    char *filename = (char *)malloc(length + 1);
    if (filename == NULL) {
        return NULL;
    }
    memcpy(filename, path, length);
    filename[length] = '\0';

    sqlite3 *db = NULL;
    int status = sqlite3_open_v2(filename, &db, SQLITE_OPEN_READONLY, NULL);
    free(filename);
    if (status != SQLITE_OK) {
        sqlite3_close(db);
        return NULL;
    }
    return db;
}

sqlite3_stmt *prepare_shape_check(const char *sql, size_t length, sqlite3 *db,
                                 int32_t prep_flags) {
    if (sql == NULL || length == 0 || length > INT_MAX || memchr(sql, '\0', length) != NULL) {
        return NULL;
    }
    sqlite3_stmt *statement = NULL;
    int status = sqlite3_prepare_v3(db, sql, (int)length, (unsigned)prep_flags, &statement, NULL);
    if (status != SQLITE_OK) {
        sqlite3_finalize(statement);
        return NULL;
    }
    return statement;
}
