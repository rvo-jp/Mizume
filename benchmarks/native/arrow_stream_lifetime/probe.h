#pragma once

#include <arrow/c/abi.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct mz_arrow_probe {
    struct ArrowArrayStream *stream;
    uint32_t events[16];
    size_t event_count;
    uint32_t next_batch;
    bool stream_closed;
};
