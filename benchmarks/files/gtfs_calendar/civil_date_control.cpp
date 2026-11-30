#include <chrono>
#include <cstddef>

#include "imports.h"

extern "C" std::size_t civil_day_ordinal(const void *buffer, std::size_t bytes) {
    if (bytes != 8) return 0;
    auto input = static_cast<const char *>(buffer);
    unsigned values[3] = {0, 0, 0};
    for (std::size_t i = 0; i < bytes; ++i) {
        const unsigned digit = static_cast<unsigned>(input[i] - '0');
        if (digit > 9) return 0;
        auto &value = values[(i < 4) ? 0 : (i < 6) ? 1 : 2];
        value = value * 10 + digit;
    }
    using namespace std::chrono;
    if (values[0] == 0) return 0;
    const year_month_day civil{year{static_cast<int>(values[0])}, month{values[1]}, day{values[2]}};
    if (!civil.ok()) return 0;
    auto delta = sys_days(civil) - sys_days(year(1)/January/1);
    return static_cast<std::size_t>(delta.count() + 1);
}
