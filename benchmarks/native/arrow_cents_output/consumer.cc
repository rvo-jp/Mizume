#include "export.h"
#include "result_layout.h"

#include <arrow/api.h>
#include <arrow/c/bridge.h>
#include <array>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <iostream>

static std::shared_ptr<arrow::RecordBatch> import(const char *file) {
    std::array<uint8_t, MZ_RESULT_STATE_BYTES> state{};
    std::ifstream input(file, std::ios::binary);
    if (!input.read(reinterpret_cast<char *>(state.data()), state.size()) || input.get() != EOF) {
        throw std::runtime_error("unexpected aggregate length");
    }
    ArrowSchema schema{};
    ArrowArray array{};
    if (mizume_cents_arrow_batch(state.data(), state.size(), &schema, &array) != 0) {
        throw std::runtime_error("projection failed");
    }
    std::memset(state.data(), 0xA5, state.size());
    // Arrow takes ownership and can retain the result after this stack frame.
    return arrow::ImportRecordBatch(&array, &schema).ValueOrDie();
}

static void write(const arrow::RecordBatch &batch, const char *name) {
    if (!batch.ValidateFull().ok()) throw std::runtime_error("invalid Arrow batch");
    std::ofstream output(name, std::ios::binary);
    output << "location_id,trips,known_totals,total_cents\n";
    for (int64_t row = 0; row < batch.num_rows(); ++row) {
        for (int col = 0; col < batch.num_columns(); ++col) {
            if (col) output << ',';
            auto scalar = batch.column(col)->GetScalar(row).ValueOrDie();
            output << (scalar->is_valid ? scalar->ToString() : "NULL");
        }
        output << '\n';
    }
    output.close();
    if (!output) throw std::runtime_error("could not write report");
}

int main(int argc, char **argv) {
    if (argc != 5) return 64;
    try {
        auto first = import(argv[1]);
        auto second = import(argv[2]);
        write(*second, argv[4]);
        second.reset();
        write(*first, argv[3]);
    } catch (const std::exception &failure) {
        std::cerr << failure.what() << '\n';
        return 1;
    }
    return 0;
}
