#pragma once

#include <arrow/c/abi.h>
#include <stddef.h>
#include <stdint.h>
#include "zones_layout.h"
#include "stream_layout.h"

// A host-owned context, valid throughout one synchronous graph call.
struct mz_parquet_source {
    struct ArrowArrayStream *stream;
    void *reader;
    int32_t (*close_reader)(void *);
    uint8_t counts[2][MZ_COUNTER_BYTES];
    char error[512];
};

