#include <inttypes.h>
#include <sqlite3.h>
#include <stdio.h>

int main(int argc, char **argv) {
    if (argc != 2) {
        return 64;
    }
    sqlite3 *db = 0;
    sqlite3_stmt *statement = 0;
    const int open_status = sqlite3_open_v2(argv[1], &db, SQLITE_OPEN_READONLY, 0);
    if (open_status != SQLITE_OK) {
        sqlite3_close(db);
        return 74;
    }
    int status = sqlite3_prepare_v2(db, "SELECT name, cents FROM ledger ORDER BY rowid",
                                   -1, &statement, 0);
    if (status == SQLITE_OK) {
        while ((status = sqlite3_step(statement)) == SQLITE_ROW) {
            const char *name = (const char *)sqlite3_column_text(statement, 0);
            const int type = sqlite3_column_type(statement, 1);
            if (type == SQLITE_INTEGER) {
                const int64_t exact = (int64_t)sqlite3_column_int64(statement, 1);
                const int truncated = sqlite3_column_int(statement, 1);
                printf("%s\t%d\t%" PRId64 "\t%d\n", name, type, exact, truncated);
            } else {
                printf("%s\t%d\trejected\n", name, type);
            }
        }
    }
    const int finalized = sqlite3_finalize(statement);
    const int closed = sqlite3_close(db);
    return status == SQLITE_DONE && finalized == SQLITE_OK && closed == SQLITE_OK ? 0 : 74;
}
