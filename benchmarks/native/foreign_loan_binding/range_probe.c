#include "zones.h"
#include "zones_layout.h"
#include "zone_loan.h"

#include <stdio.h>
#include <string.h>

int main(void) {
    uint8_t storage[MZ_COUNTER_BYTES * 2];
    memset(storage, 0, MZ_COUNTER_BYTES);
    memset(storage + MZ_COUNTER_BYTES, 61, MZ_COUNTER_BYTES);
    struct mz_args_parquet_count_zone_batch args = {
        .arg_previous_counts = {storage, MZ_COUNTER_BYTES},
        .arg_next_counts = {storage, MZ_COUNTER_BYTES},
    };
    int32_t result = -99;
    if (mz_loan_parquet_count_zone_batch(&args, &result) || result != -99) return 1;
    args.arg_next_counts.ptr = storage + MZ_COUNTER_BYTES;
    args.arg_values.size = 1;
    if (mz_loan_parquet_count_zone_batch(&args, &result) || result != -99) return 2;
    args.arg_values = (struct mz_read_span){storage, MZ_MAX_BATCH * 4 + 1};
    if (mz_loan_parquet_count_zone_batch(&args, &result) || result != -99) return 3;
    for (size_t i = MZ_COUNTER_BYTES; i < sizeof(storage); ++i) if (storage[i] != 61) return 4;
    args.arg_values = (struct mz_read_span){0};
    if (!mz_loan_parquet_count_zone_batch(&args, &result) || result != 0) return 5;
    for (size_t i = 0; i < sizeof(storage); ++i) if (storage[i] != 0) return 6;
    puts("{\"range_checks\":4}");
    return 0;
}
