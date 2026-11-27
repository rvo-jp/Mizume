#include <SQLiteCpp/SQLiteCpp.h>
#include <sqlite3.h>

#include <cstdlib>
#include <iostream>
#include <stdexcept>
#include <string_view>

static void returning(const char* path, bool locked, bool observe_completion) {
    SQLite::Database writer(path, SQLite::OPEN_READWRITE | SQLite::OPEN_CREATE);
    writer.exec("PRAGMA journal_mode=DELETE; CREATE TABLE jobs(id INTEGER PRIMARY KEY); INSERT INTO jobs VALUES (1)");
    SQLite::Database reader(path, SQLite::OPEN_READONLY);
    SQLite::Statement reading(reader, "SELECT id FROM jobs");
    if (locked && (!reading.executeStep() || reading.getColumn(0).getInt() != 1))
        throw std::runtime_error("expected a row to hold the reader lock");

    int id;
    int status = SQLITE_OK;
    {
        SQLite::Statement insert(writer, "INSERT INTO jobs VALUES (2) RETURNING id");
        if (!insert.executeStep()) throw std::runtime_error("expected a RETURNING row");
        id = insert.getColumn(0).getInt();
        if (observe_completion) status = insert.tryReset();
    }
    std::cout << id << ' ' << status << '\n';
}

static void retry_close() {
    sqlite3_initialize();
    const auto before = sqlite3_memory_used();
    int first, value;
    {
        SQLite::Database connection(":memory:", SQLite::OPEN_READWRITE | SQLite::OPEN_CREATE);
        sqlite3* raw = connection.getHandle();
        sqlite3_stmt* pending = nullptr;
        if (sqlite3_prepare_v2(raw, "SELECT 7", -1, &pending, nullptr) != SQLITE_OK)
            throw std::runtime_error("could not prepare an external statement");
        first = sqlite3_close(raw);
        if (first != SQLITE_BUSY) std::abort();
        if (sqlite3_step(pending) != SQLITE_ROW) std::abort();
        value = sqlite3_column_int(pending, 0);
        if (sqlite3_finalize(pending) != SQLITE_OK) std::abort();
    }
    if (sqlite3_memory_used() != before) throw std::runtime_error("the connection retained SQLite allocations");
    std::cout << first << ' ' << value << " 0\n";
}

int main(int argc, char** argv) {
    if (argc < 3 || std::string_view(argv[1]) != sqlite3_libversion()) return 2;
    if (std::string_view(argv[2]) == "retry" && argc == 3) {
        retry_close();
    } else if (argc == 5) {
        returning(argv[2], std::string_view(argv[3]) == "lock", std::string_view(argv[4]) == "complete");
    } else {
        return 2;
    }
}
