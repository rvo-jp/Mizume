#include "sqlite_close_fixture.h"

static sqlite3 *owned;
static sqlite3_stmt *pending;
static sqlite3_int64 baseline;
static int attempts, recovered, deferred, fault;

sqlite3 *fixture_connection(int mode) {
    if (owned || pending || sqlite3_initialize() != SQLITE_OK) return 0;
    baseline = sqlite3_memory_used();
    attempts = recovered = deferred = fault = 0;
    if (mode < 0 || mode > 2) return 0;
    if (sqlite3_open(":memory:", &owned) == SQLITE_OK &&
        (mode == 0 || sqlite3_prepare_v2(owned, "SELECT 7", -1, &pending, 0) == SQLITE_OK))
        return owned;
    sqlite3_finalize(pending);
    sqlite3_close(owned);
    owned = 0;
    pending = 0;
    return 0;
}

int fixture_try_close(sqlite3 *connection) {
    ++attempts;
    if (!owned || connection != owned) return fault = SQLITE_MISUSE;
    int result = sqlite3_close(connection);
    if (result == SQLITE_OK) owned = 0;
    return result;
}

int fixture_defer_close(sqlite3 *connection) {
    ++deferred;
    if (!owned || connection != owned) return fault = SQLITE_MISUSE;
    int result = sqlite3_close_v2(connection);
    if (result == SQLITE_OK) owned = 0;
    return result;
}

int fixture_settle(sqlite3 *connection, int mode) {
    ++recovered;
    if (!owned || connection != owned || !pending) return fault = SQLITE_MISUSE;
    if (mode != 1) return SQLITE_OK;
    if (sqlite3_step(pending) != SQLITE_ROW || sqlite3_column_int(pending, 0) != 7) {
        fault = SQLITE_ERROR;
    }
    int status = sqlite3_finalize(pending);
    pending = 0;
    return fault ? fault : status;
}

int fixture_close_trace(void) {
    int delayed = pending != 0 && sqlite3_memory_used() > baseline;
    int completion = sqlite3_finalize(pending);
    pending = 0;
    if (owned) {
        sqlite3_close_v2(owned);
        owned = 0;
        return -95;
    }
    if (fault || completion || sqlite3_memory_used() != baseline || (deferred && !delayed)) return -96;
    return 100 * attempts + 10 * recovered + deferred;
}
