#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "sqlite3.h"

static int lookaside(sqlite3 *db, int *peak, int reset) {
    int live;
    assert(sqlite3_db_status(db, SQLITE_DBSTATUS_LOOKASIDE_USED, &live, peak, reset) == SQLITE_OK);
    return live;
}

static void exec(sqlite3 *db, const char *sql) {
    assert(sqlite3_exec(db, sql, NULL, NULL, NULL) == SQLITE_OK);
}

static int accept_row(void *result, int columns, char **values, char **names) {
    (void)names;
    assert(columns == 1 && values[0] != NULL && strcmp(values[0], "42") == 0);
    ++*(int *)result;
    return 0;
}

static void prepare(sqlite3 *db, const char *mode) {
    const char sql[] = "SELECT 42";
    uint16_t wide[sizeof(sql)];
    for (size_t i = 0; i < sizeof(sql); ++i) wide[i] = (unsigned char)sql[i];

    sqlite3_stmt *statement = NULL;
    int peak;
    int before = lookaside(db, &peak, 1);
    int code;
    if (strcmp(mode, "legacy") == 0) {
        code = sqlite3_prepare(db, sql, -1, &statement, NULL);
    } else if (strcmp(mode, "v2") == 0) {
        code = sqlite3_prepare_v2(db, sql, -1, &statement, NULL);
    } else if (strcmp(mode, "v2_wide") == 0) {
        code = sqlite3_prepare16_v2(db, wide, -1, &statement, NULL);
#if SQLITE_VERSION_NUMBER >= 3020000
    } else if (strcmp(mode, "v3_default") == 0) {
        code = sqlite3_prepare_v3(db, sql, -1, 0, &statement, NULL);
    } else if (strcmp(mode, "v3_persistent") == 0) {
        code = sqlite3_prepare_v3(db, sql, -1, SQLITE_PREPARE_PERSISTENT, &statement, NULL);
    } else if (strcmp(mode, "v3_wide_persistent") == 0) {
        code = sqlite3_prepare16_v3(db, wide, -1, SQLITE_PREPARE_PERSISTENT, &statement, NULL);
#endif
    } else {
        assert(!"unknown prepare mode");
        return;
    }
    assert(code == SQLITE_OK && statement != NULL);
    int live = lookaside(db, &peak, 0) - before;
    int kept_sql = sqlite3_sql(statement) != NULL;
    assert(sqlite3_step(statement) == SQLITE_ROW);
    int value = sqlite3_column_int(statement, 0);
    assert(sqlite3_step(statement) == SQLITE_DONE);
    assert(sqlite3_finalize(statement) == SQLITE_OK);
    assert(lookaside(db, &peak, 0) == before);
    printf("{\"value\":%d,\"held_lookaside_slots\":%d,\"kept_sql\":%d}\n", value, live, kept_sql);
}

static void workload(sqlite3 *db, const char *mode) {
    int peak;
    int before = lookaside(db, &peak, 1);
    if (strcmp(mode, "get_table") == 0) {
        char **table = NULL;
        int rows = 0, columns = 0;
        assert(sqlite3_get_table(db, "SELECT 42", &table, &rows, &columns, NULL) == SQLITE_OK);
        assert(rows == 1 && columns == 1 && strcmp(table[1], "42") == 0);
        sqlite3_free_table(table);
    } else {
        const char *query = "SELECT 42";
        if (strncmp(mode, "fts", 3) == 0) {
            const char *schema = mode[3] == '3'
                ? "CREATE VIRTUAL TABLE docs USING fts3(title)"
                : "CREATE VIRTUAL TABLE docs USING fts5(title)";
            exec(db, schema);
            exec(db, "INSERT INTO docs(rowid,title) VALUES(42,'sample'),(43,'other')");
            query = "SELECT rowid FROM docs WHERE docs MATCH 'sample'";
            if (strcmp(mode, "fts3_column") == 0) {
                query = "SELECT rowid FROM docs WHERE docs MATCH 'sample' AND title='sample'";
            } else if (strcmp(mode, "fts5_rank") == 0) {
                query = "SELECT rowid FROM docs WHERE docs MATCH 'sample' "
                        "AND rank MATCH 'bm25(2.0)' AND rank < 0 ORDER BY rank";
            } else if (strcmp(mode, "fts5_merge") == 0) {
                exec(db, "INSERT INTO docs(rowid,title) VALUES(44,'unrelated')");
                exec(db, "INSERT INTO docs(docs) VALUES('optimize')");
            }
        } else if (strcmp(mode, "rtree") == 0) {
            exec(db, "CREATE VIRTUAL TABLE boxes USING rtree(id,min_x,max_x,min_y,max_y)");
            exec(db, "INSERT INTO boxes VALUES(42,0,1,0,1),(43,2,3,2,3)");
            query = "SELECT id FROM boxes WHERE min_x<=0.5 AND max_x>=0.5";
        } else {
            assert(strcmp(mode, "exec") == 0);
        }
        int rows = 0;
        assert(sqlite3_exec(db, query, accept_row, &rows, NULL) == SQLITE_OK);
        assert(rows == 1);
    }
    lookaside(db, &peak, 0);
    printf("{\"value\":42,\"peak_lookaside_slots\":%d}\n", peak - before);
}

static void held_cursor(sqlite3 *db, const char *mode) {
    const char *query;
    if (strcmp(mode, "pragma_cursor") == 0) {
        exec(db, "CREATE TABLE example(id INTEGER)");
        query = "SELECT 42 FROM pragma_table_info('example') WHERE name='id'";
    } else {
        assert(strcmp(mode, "vocab_cursor") == 0);
        exec(db, "CREATE VIRTUAL TABLE docs USING fts5(title)");
        exec(db, "INSERT INTO docs VALUES('sample')");
        exec(db, "CREATE VIRTUAL TABLE vocab USING fts5vocab(docs, 'row')");
        query = "SELECT 42 FROM vocab WHERE term='sample'";
    }
    sqlite3_stmt *statement = NULL;
    int peak;
    int before = lookaside(db, &peak, 1);
    assert(sqlite3_prepare_v2(db, query, -1, &statement, NULL) == SQLITE_OK);
    int outer = lookaside(db, &peak, 0);
    sqlite3_int64 heap_before, heap_at_row, heap_peak;
    assert(sqlite3_status64(SQLITE_STATUS_MALLOC_COUNT, &heap_before, &heap_peak, 0) == SQLITE_OK);
    assert(sqlite3_step(statement) == SQLITE_ROW);
    int value = sqlite3_column_int(statement, 0);
    int inner = lookaside(db, &peak, 0) - outer;
    assert(sqlite3_status64(SQLITE_STATUS_MALLOC_COUNT, &heap_at_row, &heap_peak, 0) == SQLITE_OK);
    assert(sqlite3_step(statement) == SQLITE_DONE);
    assert(sqlite3_finalize(statement) == SQLITE_OK);
    int remaining = lookaside(db, &peak, 0) - before;
    printf("{\"value\":%d,\"lookaside_slots_added_at_row\":%d,"
           "\"heap_allocations_added_at_row\":%lld,\"lookaside_slots_remaining_after_finalize\":%d}\n",
           value, inner, (long long)(heap_at_row - heap_before), remaining);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    sqlite3 *db = NULL;
    assert(sqlite3_libversion_number() == SQLITE_VERSION_NUMBER);
    assert(sqlite3_open(":memory:", &db) == SQLITE_OK);
    assert(sqlite3_db_config(db, SQLITE_DBCONFIG_LOOKASIDE, NULL, 512, 64) == SQLITE_OK);
    exec(db, "SELECT 0");
    const char *mode = argv[1];
    if (strcmp(mode, "pragma_cursor") == 0 || strcmp(mode, "vocab_cursor") == 0) {
        held_cursor(db, mode);
    } else if (strcmp(mode, "legacy") == 0 || mode[0] == 'v') {
        prepare(db, mode);
    } else {
        workload(db, mode);
    }
    assert(sqlite3_close(db) == SQLITE_OK);
    return 0;
}
