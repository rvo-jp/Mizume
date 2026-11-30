// Included by the research client after fixture and C ABI helpers.
using Name = std::optional<Bytes>;

class SqliteCatalog {
    std::unique_ptr<sqlite3, decltype(&sqlite3_close)> database_{nullptr, sqlite3_close};
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> search_{nullptr, sqlite3_finalize};

    void check(int code) const {
        if (code != SQLITE_OK) throw std::runtime_error(sqlite3_errmsg(database_.get()));
    }

public:
    explicit SqliteCatalog(const char* uri) {
        sqlite3* db = nullptr;
        int status = sqlite3_open_v2(uri, &db, SQLITE_OPEN_READONLY | SQLITE_OPEN_URI | SQLITE_OPEN_NOMUTEX,
                                    nullptr);
        database_.reset(db);
        if (!db) throw std::runtime_error("could not allocate SQLite connection");
        check(status);
        check(sqlite3_exec(db, "PRAGMA mmap_size=8388608", nullptr, nullptr, nullptr));
        sqlite3_stmt* stmt = nullptr;
        status = sqlite3_prepare_v3(db, "SELECT name FROM stops WHERE id=?1", -1,
                                    SQLITE_PREPARE_PERSISTENT, &stmt, nullptr);
        search_.reset(stmt);
        check(status);
    }

    // The returned row lives until the next query against this handle.
    Name find(Bytes key) const {
        auto* stmt = search_.get();
        check(sqlite3_reset(stmt));
        check(sqlite3_bind_blob64(stmt, 1, key.data(), key.size(), SQLITE_STATIC));
        const int status = sqlite3_step(stmt);
        if (status == SQLITE_DONE) return {};
        if (status != SQLITE_ROW) check(status);
        require(sqlite3_column_type(stmt, 0) == SQLITE_BLOB, "SQLite column is not a BLOB");
        const auto* value = static_cast<const char*>(sqlite3_column_blob(stmt, 0));
        const auto length = sqlite3_column_bytes(stmt, 0);
        if (length == 0) return Bytes{};
        require(value != nullptr, "invalid SQLite BLOB pointer");
        return Bytes(value, size_t(length));
    }
};

Name mz_name(Bytes image, Bytes key) {
    const size_t answer = mizume_lookup(image, key);
    if (answer == missing) return {};
    require(answer != invalid, "invalid Mizume query");
    const size_t start = answer >> 32;
    const size_t length = answer & UINT32_MAX;
    require(start <= image.size() && length <= image.size() - start, "invalid Mizume range");
    return image.substr(start, length);
}

void match_name(const Expected& expected, const Name& result) {
    require(expected.present == result.has_value(), "result presence differs");
    if (result) require(*result == expected.name, "result name differs");
}

size_t hash_result(size_t state, const Name& value) {
    state = (state ^ value.has_value()) * size_t(1099511628211);
    if (value) {
        state = (state ^ value->size()) * size_t(1099511628211);
        for (unsigned char byte : *value) state = (state ^ byte) * size_t(1099511628211);
    }
    return state;
}

template <class Old, class New>
Measurement consume(Old&& old, New&& next, const std::vector<Case>& cases, int rounds) {
    size_t checksum = 0;
    const auto start = Clock::now();
    for (int i = 0; i < rounds; ++i) {
        for (const auto& item : cases) {
            checksum = hash_result(checksum, old(item.key));
            checksum = hash_result(checksum, next(item.key));
        }
    }
    const auto elapsed = Clock::now() - start;
    return {std::chrono::duration<double, std::nano>(elapsed).count() / (2 * rounds * cases.size()), checksum};
}

template <class Stored, class Old, class New>
Measurement retain(Old&& old, New&& next, const std::vector<Case>& cases) {
    std::vector<std::optional<Stored>> previous;
    previous.reserve(cases.size());
    const auto start = Clock::now();
    for (const auto& item : cases) {
        const Name value = old(item.key);
        if (value) previous.emplace_back(std::in_place, *value);
        else previous.emplace_back(std::nullopt);
    }
    size_t checksum = 0;
    for (const auto& item : cases) checksum = hash_result(checksum, next(item.key));
    for (const auto& value : previous) {
        checksum = hash_result(checksum, value ? Name(Bytes(*value)) : std::nullopt);
    }
    const auto elapsed = Clock::now() - start;
    return {std::chrono::duration<double, std::nano>(elapsed).count() / (2 * cases.size()), checksum};
}

void sqlite_comparison(Bytes previous, Bytes next, const std::vector<Case>& cases) {
    const SqliteCatalog before_db("file:old.sqlite3?immutable=1");
    const SqliteCatalog next_db("file:next.sqlite3?immutable=1");
    auto before_sql = [&](Bytes key) { return before_db.find(key); };
    auto next_sql = [&](Bytes key) { return next_db.find(key); };
    auto before_mz = [&](Bytes key) { return mz_name(previous, key); };
    auto next_mz = [&](Bytes key) { return mz_name(next, key); };

    size_t names_retained = 0;
    size_t bytes_retained = 0;
    std::vector<Name> old_views;
    for (const auto& item : cases) {
        match_name(item.previous, before_sql(item.key));
        match_name(item.next, next_sql(item.key));
        old_views.push_back(before_mz(item.key));
        if (old_views.back()) {
            ++names_retained;
            bytes_retained += old_views.back()->size();
        }
    }
    for (size_t i = 0; i < cases.size(); ++i) {
        match_name(cases[i].next, next_mz(cases[i].key));
        match_name(cases[i].previous, old_views[i]);
    }
    require(consume(before_mz, next_mz, cases, 1).checksum == consume(before_sql, next_sql, cases, 1).checksum,
            "warm results differ");
    constexpr int rounds = 8;
    std::cout << std::fixed << std::setprecision(3)
              << "{\"sqlite_version\":\"" << sqlite3_libversion() << "\",\"cases\":" << cases.size()
              << ",\"names_retained\":" << names_retained << ",\"name_bytes_retained\":" << bytes_retained
              << ",\"queries_per_immediate_trial\":" << 2 * rounds * cases.size()
              << ",\"queries_per_retention_trial\":" << 2 * cases.size() << ",\"samples\":[\n";
    for (int i = 0; i < trials; ++i) {
        Measurement mz_now, sql_now, mz_later, sql_later;
        if (i % 2 == 0) {
            mz_now = consume(before_mz, next_mz, cases, rounds);
            sql_now = consume(before_sql, next_sql, cases, rounds);
            mz_later = retain<Bytes>(before_mz, next_mz, cases);
            sql_later = retain<std::string>(before_sql, next_sql, cases);
        } else {
            sql_now = consume(before_sql, next_sql, cases, rounds);
            mz_now = consume(before_mz, next_mz, cases, rounds);
            sql_later = retain<std::string>(before_sql, next_sql, cases);
            mz_later = retain<Bytes>(before_mz, next_mz, cases);
        }
        require(mz_now.checksum == sql_now.checksum, "consumed results differ");
        require(mz_later.checksum == sql_later.checksum, "retained names differ");
        if (i) std::cout << ",\n";
        std::cout << "{\"mizume_immediate_ns\":" << mz_now.ns << ",\"sqlite_immediate_ns\":" << sql_now.ns
                  << ",\"mizume_retained_ns\":" << mz_later.ns << ",\"sqlite_retained_ns\":" << sql_later.ns
                  << ",\"immediate_checksum\":\"" << mz_now.checksum << "\",\"retained_checksum\":\""
                  << mz_later.checksum << "\"}";
    }
    std::cout << "\n]}\n";
}
