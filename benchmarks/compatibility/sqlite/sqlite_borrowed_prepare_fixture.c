#include <stddef.h>
#include "sqlite_borrowed_prepare_fixture.h"

sqlite3 *fixture_open_database(int32_t available) {
    if (!available) return NULL;
    sqlite3 *database = NULL;
    if (sqlite3_open(":memory:", &database) == SQLITE_OK &&
        sqlite3_db_config(database, SQLITE_DBCONFIG_LOOKASIDE, NULL, 512, 64) == SQLITE_OK &&
        sqlite3_exec(database, "SELECT 0", NULL, NULL, NULL) == SQLITE_OK)
        return database;
    sqlite3_close(database);
    return NULL;
}

sqlite3_stmt *fixture_prepare_statement(uint32_t flags, sqlite3 *database) {
    sqlite3_stmt *statement = NULL;
    if (flags > SQLITE_PREPARE_PERSISTENT) return NULL;
    if (sqlite3_prepare_v3(database, "SELECT 42", -1, flags, &statement, NULL) == SQLITE_OK)
        return statement;
    sqlite3_finalize(statement);
    return NULL;
}

int32_t fixture_occupied_slots(sqlite3 *database) {
    int current, peak;
    if (sqlite3_db_status(database, SQLITE_DBSTATUS_LOOKASIDE_USED, &current, &peak, 0) != SQLITE_OK)
        return -99;
    return current;
}

int32_t fixture_step_statement(sqlite3_stmt *statement) {
    int slots = fixture_occupied_slots(sqlite3_db_handle(statement));
    if (slots < 0 || sqlite3_step(statement) != SQLITE_ROW) return -98;
    int value = sqlite3_column_int(statement, 0);
    if (sqlite3_step(statement) != SQLITE_DONE || sqlite3_reset(statement) != SQLITE_OK)
        return -97;
    return value + (slots == 0 ? 0 : 100);
}
