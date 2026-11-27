#pragma once
#include "sqlite3.h"

#ifdef __cplusplus
extern "C" {
#endif
sqlite3_stmt *fixture_statement(int mode);
int fixture_maybe_unlock(int mode);
int fixture_complete(void);
#ifdef __cplusplus
}
#endif
