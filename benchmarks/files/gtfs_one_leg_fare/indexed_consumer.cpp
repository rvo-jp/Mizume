#include "fare_wire.hpp"
#include <sqlite3.h>

#include <array>
#include <charconv>
#include <cstdint>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

using Bytes = std::vector<uint8_t>;
using Names = std::map<uint64_t, std::string>;
using Database = std::unique_ptr<sqlite3, decltype(&sqlite3_close)>;

static std::runtime_error problem(sqlite3 *db) {
    return std::runtime_error(sqlite3_errmsg(db));
}

static Database open_database(const char *path) {
    sqlite3 *raw = nullptr;
    int status = sqlite3_open_v2(path, &raw, SQLITE_OPEN_READONLY | SQLITE_OPEN_NOMUTEX, nullptr);
    Database db(raw, sqlite3_close);
    if (status != SQLITE_OK) {
        if (!db) {
            throw std::runtime_error("could not allocate a SQLite connection");
        }
        throw problem(db.get());
    }
    return db;
}

class Query {
public:
    Query(sqlite3 *db, const char *sql) : db(db), statement(nullptr, sqlite3_finalize) {
        sqlite3_stmt *raw = nullptr;
        int status = sqlite3_prepare_v2(db, sql, -1, &raw, nullptr);
        statement.reset(raw);
        if (status != SQLITE_OK) {
            throw problem(db);
        }
    }

    void bind(int position, std::string_view value) {
        if (sqlite3_bind_text(statement.get(), position, value.data(), static_cast<int>(value.size()),
                              SQLITE_TRANSIENT) != SQLITE_OK) {
            throw problem(db);
        }
    }

    void bind(int position, int64_t value) {
        if (sqlite3_bind_int64(statement.get(), position, value) != SQLITE_OK) {
            throw problem(db);
        }
    }

    void reset() {
        if (sqlite3_reset(statement.get()) != SQLITE_OK || sqlite3_clear_bindings(statement.get()) != SQLITE_OK) {
            throw problem(db);
        }
    }

    bool next() {
        switch (sqlite3_step(statement.get())) {
        case SQLITE_ROW: return true;
        case SQLITE_DONE: return false;
        default: throw problem(db);
        }
    }

    int64_t integer(int column) const {
        return sqlite3_column_int64(statement.get(), column);
    }

    int64_t integer(std::string_view field) const {
        const int columns = sqlite3_column_count(statement.get());
        for (int column = 0; column < columns; ++column) {
            const char *name = sqlite3_column_name(statement.get(), column);
            if (name && field == name) {
                return integer(column);
            }
        }
        throw std::runtime_error("the catalog query lacks a named wire field");
    }

    std::string text(int column) const {
        const unsigned char *value = sqlite3_column_text(statement.get(), column);
        if (!value) {
            throw problem(db);
        }
        return {reinterpret_cast<const char *>(value),
                static_cast<std::size_t>(sqlite3_column_bytes(statement.get(), column))};
    }

private:
    sqlite3 *db;
    std::unique_ptr<sqlite3_stmt, decltype(&sqlite3_finalize)> statement;
};

static const char *leg_query = R"(
WITH a AS (
    SELECT MIN(sequence) AS sequence FROM boarding
    WHERE trip=?1 AND stop=?2 HAVING COUNT(*)=1 AND MIN(pickup)=1
), b AS (
    SELECT MIN(sequence) AS sequence FROM boarding
    WHERE trip=?1 AND stop=?3 HAVING COUNT(*)=1 AND MIN(dropoff)=1
)
SELECT route.network,
       COALESCE((SELECT SUM(1 << area) FROM membership WHERE stop=?2),0),
       COALESCE((SELECT SUM(1 << area) FROM membership WHERE stop=?3),0)
FROM trip JOIN route ON route.id=trip.route, a, b
WHERE trip.id=?1 AND a.sequence<b.sequence
)";

static uint32_t checked_word(int64_t value) {
    if (value < 0 || value > std::numeric_limits<uint32_t>::max()) {
        throw std::runtime_error("catalog word is outside the wire format");
    }
    return static_cast<uint32_t>(value);
}

static Names names(sqlite3 *db, const char *sql) {
    Query records(db, sql);
    Names result;
    while (records.next()) {
        std::string name = records.text(1);
        if (name.find_first_of("\t\r\n") != std::string::npos) {
            throw std::runtime_error("catalog identifier is not a TSV field");
        }
        result.emplace(records.integer(0), std::move(name));
    }
    return result;
}

static const char *quote_query = R"(
SELECT DISTINCT product.name, leg_group.name, offer.amount
FROM rule JOIN offer ON offer.product=rule.product
JOIN product ON product.id=rule.product
JOIN leg_group ON leg_group.id=rule.leg_group
WHERE rule.network=?1 AND offer.medium=?4
AND ((rule.origin=0 AND rule.destination=0 AND ?2=0 AND ?3=0)
  OR (rule.origin>0 AND rule.destination>0
      AND (?2 & (1 << rule.origin))!=0 AND (?3 & (1 << rule.destination))!=0))
)";

static std::string price_in_cents(std::string price) {
    const auto point = price.find('.');
    if (point == std::string::npos) {
        price += "00";
    } else {
        const auto fractional = price.size() - point - 1;
        if (point == 0 || fractional == 0 || fractional > 2) {
            throw std::runtime_error("unrecognized amount");
        }
        price.erase(point, 1);
        price.append(2 - fractional, '0');
    }
    uint64_t value = 0;
    const auto end = price.data() + price.size();
    auto parsed = std::from_chars(price.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end) {
        throw std::runtime_error("unrecognized amount");
    }
    return std::to_string(value);
}

static void sqlite_quote(Query &query, const std::string &network, int64_t origin,
                         int64_t destination, int64_t cash) {
    query.reset();
    query.bind(1, network);
    query.bind(2, origin);
    query.bind(3, destination);
    query.bind(4, cash);
    if (!query.next()) {
        std::cout << "error\t67\n";
        return;
    }
    const auto product = query.text(0);
    const auto group = query.text(1);
    const auto amount = query.text(2);
    if (query.next()) {
        std::cout << "error\t68\n";
        return;
    }
    const auto cents = price_in_cents(amount);
    std::cout << "fare\t" << product << '\t' << group << '\t' << cents << '\n';
}

static int serve(sqlite3 *db, std::string_view expected_sha, std::string_view expected_day, bool sql_control) {
    // Establish one snapshot before reading the catalog identity, rules, or dimensions.
    if (sqlite3_exec(db, "BEGIN", nullptr, nullptr, nullptr) != SQLITE_OK) {
        throw problem(db);
    }
    Query schema(db, "PRAGMA user_version");
    if (!schema.next() || schema.integer(0) != 1) {
        throw std::runtime_error("unsupported fare catalog schema");
    }
    Query feed(db, "SELECT archive_sha, service_day, cash FROM feed");
    if (!feed.next() || feed.text(0) != expected_sha || feed.text(1) != expected_day) {
        throw std::runtime_error("the catalog comes from a different approved feed or day");
    }
    const auto cash = feed.integer(2);
    if (cash <= 0 || feed.next()) {
        throw std::runtime_error("invalid feed identity");
    }

    Names products, groups;
    std::map<std::string, Bytes> networks;
    Bytes offer_rows, amounts;
    if (!sql_control) {
        products = names(db, "SELECT id,name FROM product");
        groups = names(db, "SELECT id,name FROM leg_group");
        Query rules(db, "SELECT network,origin AS from_area,destination AS to_area,product AS fare_product,leg_group FROM rule");
        while (rules.next()) {
            fare_wire::Rule row{};
            row.from_area = checked_word(rules.integer("from_area"));
            row.to_area = checked_word(rules.integer("to_area"));
            row.fare_product = checked_word(rules.integer("fare_product"));
            row.leg_group = checked_word(rules.integer("leg_group"));
            fare_wire::encode(networks[rules.text(0)], row);
        }
        Query offers(db, "SELECT amount,medium AS offer_media,product AS offer_product FROM offer");
        while (offers.next()) {
            const auto amount = offers.text(0);
            fare_wire::Offer row{};
            row.offer_product = checked_word(offers.integer("offer_product"));
            row.offer_media = checked_word(offers.integer("offer_media"));
            row.amount_start = checked_word(amounts.size());
            row.amount_length = checked_word(amount.size());
            fare_wire::encode(offer_rows, row);
            amounts.insert(amounts.end(), amount.begin(), amount.end());
        }
    }
    auto reference = sql_control ? std::make_unique<Query>(db, quote_query) : nullptr;
    Query leg(db, leg_query);

    std::array<char, 1024> buffer{};
    while (std::cin.getline(buffer.data(), buffer.size())) {
        if (std::cin.eof()) return 64;
        const std::string_view line(buffer.data(), std::cin.gcount() - 1);
        const auto first = line.find('\t');
        const auto second = first == std::string_view::npos ? first : line.find('\t', first + 1);
        if (first == std::string_view::npos || second == std::string_view::npos
                || line.find('\t', second + 1) != std::string_view::npos
                || first == 0 || second == first + 1 || second + 1 == line.size()) {
            std::cout << "error\tinvalid_query\n" << std::flush;
            continue;
        }
        leg.reset();
        leg.bind(1, line.substr(0, first));
        leg.bind(2, line.substr(first + 1, second - first - 1));
        leg.bind(3, line.substr(second + 1));
        if (!leg.next()) {
            std::cout << "error\tno_leg\n" << std::flush;
            continue;
        }
        const auto network = leg.text(0);
        const auto origin = leg.integer(1);
        const auto destination = leg.integer(2);
        if (reference) {
            sqlite_quote(*reference, network, origin, destination, cash);
            std::cout.flush();
            continue;
        }
        const auto &data = networks.at(network);
        std::array<uint8_t, fare_wire::quote_bytes> result{};
        int status = fare_wire::quote(data.data(), data.size(), offer_rows.data(), offer_rows.size(),
                                      amounts.data(), amounts.size(), origin, destination, cash,
                                      result.data(), result.size());
        if (status == 0) {
            const auto resolved = fare_wire::decode(result.data());
            const auto &product = products.at(resolved.product);
            const auto &group = groups.at(resolved.leg_group);
            std::cout << "fare\t" << product << '\t' << group << '\t' << resolved.cents << '\n';
        } else {
            std::cout << "error\t" << status << '\n';
        }
        std::cout.flush();
    }
    if (!std::cout) return 74;
    if (!std::cin.eof() || std::cin.gcount() != 0) return 64;
    return 0;
}

int main(int argc, char **argv) {
    const bool sql_control = argc == 5 && std::string_view(argv[4]) == "--sqlite-control";
    if (argc != 4 && !sql_control) {
        std::cerr << "usage: indexed-fare CATALOG APPROVED_ARCHIVE_SHA256 YYYYMMDD [--sqlite-control]\n";
        return 64;
    }
    try {
        auto database = open_database(argv[1]);
        return serve(database.get(), argv[2], argv[3], sql_control);
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 65;
    }
}
