#pragma once
#include "sqlite3.h"

#ifdef __cplusplus
extern "C" {
#endif
sqlite3 *fixture_connection(int mode);
int fixture_try_close(sqlite3 *connection);
int fixture_defer_close(sqlite3 *connection);
int fixture_settle(sqlite3 *connection, int mode);
int fixture_close_trace(void);
#ifdef __cplusplus
}
#endif
