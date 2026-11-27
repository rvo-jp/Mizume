#include <SQLiteCpp/SQLiteCpp.h>
#include <sqlite3.h>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>

int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const std::string_view mode = argv[1];
    if (mode == "version") {
        std::cout << sqlite3_libversion() << '\n';
        return 0;
    }
    if (argc < 5 || (mode != "reset" && mode != "native")) return 2;
    const bool reset = mode == "reset";
    SQLite::Database database(argv[2], SQLite::OPEN_READWRITE | SQLite::OPEN_CREATE);
    database.exec("CREATE TABLE jobs (id INTEGER PRIMARY KEY)");
    if (std::string_view(argv[3]) == "1") {
        database.exec("INSERT INTO jobs VALUES (1)");
    }

    SQLite::Statement statement(database, "INSERT INTO jobs VALUES (?)");
    for (int index = 4; index < argc; ++index) {
        int status = 0;
        try {
            statement.bind(1, std::stoi(argv[index]));
            if (statement.exec() != 1) throw std::logic_error("expected one inserted row");
        } catch (const SQLite::Exception& error) {
            status = error.getErrorCode() & 255;
        }
        if (reset) {
            const int completion = statement.tryReset();
            if (status == 0) status = completion & 255;
        }
        if (index > 4) std::cout << ',';
        std::cout << status;
    }
    std::cout << '\n';
}
