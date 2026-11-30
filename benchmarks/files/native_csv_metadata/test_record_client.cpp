#include "mizume_csv_record.h"
#include <cassert>
#include <cstdint>
#include <initializer_list>
#include <string_view>
#include <type_traits>

static_assert(std::is_standard_layout_v<mizume_csv_result>);

mizume_csv_result get(std::string_view row, std::size_t first, std::size_t second, int header = 0) {
    return mizume_csv_columns_record(reinterpret_cast<const std::uint8_t *>(row.data()),
                                     row.size(), header, first, second);
}

int main() {
    const std::string_view row = "\xEF\xBB\xBF\"stop_id\",stop_name\r";
    const auto fields = get(row, 1, 2, 1);
    assert(fields.status == 0 && fields.columns == 2);
    assert(fields.first_start == 3 && fields.first_end == 12);
    assert(fields.second_start == 13 && fields.second_end == 22);
    assert(row.substr(fields.first_start, fields.first_end - fields.first_start) == "\"stop_id\"");
    assert(row.substr(fields.second_start, fields.second_end - fields.second_start) == "stop_name");
    for (const auto failed : {get("a,\"b", 1, 2), get("a,b", 1, 3), get("a,b", 1, 2, 3)}) {
        assert(failed.status != 0);
        assert(failed.columns == 0 && failed.first_start == 0 && failed.first_end == 0);
        assert(failed.second_start == 0 && failed.second_end == 0);
    }
    const auto same = get("left,\"two,here\"", 2, 2);
    assert(same.status == 0 && same.columns == 2);
    assert(same.first_start == same.second_start && same.first_end == same.second_end);
}
