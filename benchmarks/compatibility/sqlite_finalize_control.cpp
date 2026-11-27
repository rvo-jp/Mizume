#include <memory>
#include "sqlite_finalize_fixture.h"

extern "C" int statement_result(int mode) {
    int result = -77;
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> statement(fixture_statement(mode), sqlite3_finalize);
    if (statement) {
        result = sqlite3_step(statement.get());
        int unlock = fixture_maybe_unlock(mode);
        int finish = sqlite3_finalize(statement.release());
        if (result == SQLITE_ROW) result = unlock != SQLITE_OK ? unlock : finish;
    }
    int cleanup = fixture_complete();
    return result == SQLITE_OK ? cleanup : result;
}
