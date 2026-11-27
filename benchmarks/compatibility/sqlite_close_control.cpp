#include <memory>
#include "sqlite_close_fixture.h"

static int close_with(int mode, bool retry) {
    int status = -77;
    {
        std::unique_ptr<sqlite3, decltype(&fixture_defer_close)> connection(fixture_connection(mode), fixture_defer_close);
        if (connection) {
            status = fixture_try_close(connection.get());
            if (status == SQLITE_BUSY && retry) {
                fixture_settle(connection.get(), mode);
                status = fixture_try_close(connection.get());
            }
            if (status != SQLITE_BUSY) connection.release();
        }
    }
    return status * 1000 + fixture_close_trace();
}

extern "C" int close_result(int mode) { return close_with(mode, true); }
extern "C" int defer_result(int mode) { return close_with(mode, false); }
