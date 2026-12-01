#include <sqlite3.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

struct catalog_transaction {
    sqlite3 *database;
    int begin_status;
};

static int pragma_equals(sqlite3 *database, const char *pragma, const char *expected) {
    sqlite3_stmt *statement = NULL;
    int result = sqlite3_prepare_v2(database, pragma, -1, &statement, NULL);
    if (result == SQLITE_OK) {
        result = sqlite3_step(statement);
        const unsigned char *mode = result == SQLITE_ROW ? sqlite3_column_text(statement, 0) : NULL;
        result = mode != NULL && strcmp((const char *)mode, expected) == 0 ? SQLITE_OK : SQLITE_ERROR;
    }
    const int finalized = sqlite3_finalize(statement);
    return result == SQLITE_OK ? finalized : result;
}

sqlite3 *open_catalog(const char *path, size_t length) {
    if (length == 0 || length > 4096 || memchr(path, 0, length) != NULL ||
        (length >= 5 && memcmp(path, "file:", 5) == 0) ||
        (length == 8 && memcmp(path, ":memory:", 8) == 0)) {
        return NULL;
    }
    char filename[4097];
    memcpy(filename, path, length);
    filename[length] = 0;
    sqlite3 *database = NULL;
    const int flags = SQLITE_OPEN_READWRITE | SQLITE_OPEN_NOFOLLOW | SQLITE_OPEN_PRIVATECACHE;
    int result = sqlite3_open_v2(filename, &database, flags, NULL);
    if (result == SQLITE_OK) result = pragma_equals(database, "PRAGMA journal_mode", "wal");
    if (result == SQLITE_OK) result = pragma_equals(database, "PRAGMA encoding", "UTF-8");
    if (result == SQLITE_OK) {
        result = sqlite3_exec(database, "PRAGMA synchronous=FULL; PRAGMA foreign_keys=ON",
                              NULL, NULL, NULL);
    }
    if (result != SQLITE_OK) {
        sqlite3_close(database);
        return NULL;
    }
    return database;
}

struct catalog_transaction *begin_catalog(sqlite3 *database) {
    struct catalog_transaction *transaction = malloc(sizeof(*transaction));
    if (transaction == NULL) return NULL;
    transaction->database = database;
    transaction->begin_status = sqlite3_exec(database, "BEGIN IMMEDIATE", NULL, NULL, NULL);
    return transaction;
}

int32_t catalog_begin_status(struct catalog_transaction *transaction) {
    return transaction->begin_status;
}

int32_t catalog_execute(struct catalog_transaction *transaction, const char *sql, size_t length) {
    if (length == 0 || length > 1024 || memchr(sql, 0, length) != NULL) return SQLITE_MISUSE;
    char statement[1025];
    memcpy(statement, sql, length);
    statement[length] = 0;
    return sqlite3_exec(transaction->database, statement, NULL, NULL, NULL);
}

int32_t end_catalog(struct catalog_transaction *transaction) {
    int result = SQLITE_OK;
    sqlite3 *database = transaction->database;
    if (transaction->begin_status == SQLITE_OK && !sqlite3_get_autocommit(database)) {
        result = sqlite3_exec(database, "ROLLBACK", NULL, NULL, NULL);
    }
    free(transaction);
    return result;
}

sqlite3_stmt *prepare_catalog(struct catalog_transaction *transaction, const char *sql, size_t length) {
    if (length == 0 || length > 1024 || memchr(sql, 0, length) != NULL) return NULL;
    sqlite3_stmt *statement = NULL;
    const char *tail = NULL;
    if (sqlite3_prepare_v2(transaction->database, sql, (int)length, &statement, &tail) != SQLITE_OK ||
        tail != sql + length) {
        sqlite3_finalize(statement);
        return NULL;
    }
    return statement;
}

int32_t catalog_bind(sqlite3_stmt *statement, int32_t position, const char *value, size_t length) {
    if (length > (2u << 20)) return SQLITE_TOOBIG;
    const char *text = length == 0 ? "" : value;
    return sqlite3_bind_text(statement, position, text, (int)length, SQLITE_TRANSIENT);
}

#ifdef CATALOG_TEST_CHECKPOINT
#include <errno.h>
#include <unistd.h>

int32_t catalog_test_checkpoint(struct catalog_transaction *transaction) {
    if (sqlite3_get_autocommit(transaction->database)) return SQLITE_ERROR;
    const int flush = sqlite3_db_cacheflush(transaction->database);
    if (flush != SQLITE_OK) return flush;
    if (write(STDOUT_FILENO, "ready-to-commit\n", 16) != 16) return SQLITE_IOERR;
    char decision = 0;
    ssize_t count;
    do {
        count = read(STDIN_FILENO, &decision, 1);
    } while (count < 0 && errno == EINTR);
    return count == 1 && decision == 'y' ? SQLITE_OK : SQLITE_ABORT;
}
#endif
