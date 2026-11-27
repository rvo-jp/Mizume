#pragma once
#include <stdint.h>
#include "sqlite3.h"

#ifdef __cplusplus
extern "C" {
#endif

sqlite3 *fixture_open_database(int32_t available);
sqlite3_stmt *fixture_prepare_statement(uint32_t flags, sqlite3 *database);
int32_t fixture_step_statement(sqlite3_stmt *statement);
int32_t fixture_occupied_slots(sqlite3 *database);

#ifdef __cplusplus
}
#endif
