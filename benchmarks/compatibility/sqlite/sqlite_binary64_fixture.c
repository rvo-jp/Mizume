#include "sqlite3.h"
#include <stdint.h>

sqlite3 *open_measurements(void) {
    sqlite3 *database = 0;
    if (sqlite3_open(":memory:", &database) == SQLITE_OK &&
        sqlite3_exec(database,
            "CREATE TABLE measurements (id INTEGER PRIMARY KEY, reading REAL);"
            "INSERT INTO measurements VALUES (0, 1.25), (1, -3.125), (2, NULL);",
            0, 0, 0) == SQLITE_OK)
        return database;
    sqlite3_close(database);
    return 0;
}

sqlite3_stmt *prepare_measurement(sqlite3 *database, int32_t id) {
    sqlite3_stmt *statement = 0;
    if (sqlite3_prepare_v2(database, "SELECT reading FROM measurements WHERE id=?1",
            -1, &statement, 0) == SQLITE_OK && sqlite3_bind_int(statement, 1, id) == SQLITE_OK)
        return statement;
    sqlite3_finalize(statement);
    return 0;
}
