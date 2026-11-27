#define _POSIX_C_SOURCE 200809L
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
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

static int check_export(void *library, const char *symbol) {
    int (*statement_result)(int) = (int (*)(int))dlsym(library, symbol);
    if (!statement_result) return 4;
    for (int locked = 0; locked <= 1; ++locked) {
        if (statement_result(locked) != (locked ? SQLITE_BUSY : SQLITE_OK)) return 40;
        if (!matches_rows(locked)) return 41;
        if (remove("statement.sqlite") != 0) return 5;
    }
    return 0;
}

static int check_manifest(void *library, const char *path, size_t *checked) {
    FILE *symbols = fopen(path, "r");
    if (!symbols) return 6;
    char *symbol = NULL;
    size_t capacity = 0;
    int status = 6;
    ssize_t length;
    while ((length = getline(&symbol, &capacity, symbols)) != -1) {
        if (length < 2 || symbol[length - 1] != '\n') {
            status = 6;
            break;
        }
        symbol[length - 1] = '\0';
        status = check_export(library, symbol);
        if (status) break;
        ++*checked;
    }
    if (ferror(symbols)) status = 6;
    free(symbol);
    fclose(symbols);
    return status;
}

int main(int argc, char **argv) {
    if (argc < 2 || argc > 4) return 2;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) return 3;
    size_t checked = 0;
    int status = argc == 2 ? check_export(library, "statement_result")
                           : check_manifest(library, argv[argc - 1], &checked);
    if (dlclose(library) != 0 && status == 0) return 1;
    if (status || argc < 4) return status;
    FILE *metrics = fopen(argv[2], "w");
    if (!metrics) return 7;
    int written = fprintf(metrics, "{\"exports\":%zu}\n", checked);
    return fclose(metrics) != 0 || written < 0 ? 7 : 0;
}
