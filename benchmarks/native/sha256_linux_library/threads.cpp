#include "mizume_sha256.h"

#include <array>
#include <atomic>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <iostream>
#include <thread>
#include <sys/auxv.h>

static std::atomic<unsigned> queries{0};
static std::atomic<unsigned> native_calls{0};

extern "C" void mizume_probe_native_call(void) {
    native_calls.fetch_add(1, std::memory_order_relaxed);
}

extern "C" unsigned long __real_getauxval(unsigned long);

extern "C" unsigned long __wrap_getauxval(unsigned long key) {
    const auto capabilities = __real_getauxval(key);
    if (key != AT_HWCAP) {
        return capabilities;
    }
    queries.fetch_add(1, std::memory_order_relaxed);
    return std::getenv("MIZUME_PROBE_MASK_SHA") ? capabilities & ~64ul : capabilities;
}

int main() {
    std::array<uint8_t, 64> bytes{};
    for (size_t index = 0; index < bytes.size(); ++index) {
        bytes[index] = static_cast<uint8_t>(index);
    }
    std::array<uint8_t, 32> partial{};
    if (mizume_sha256_buffer(bytes.data(), 63, partial.data(), partial.size()) != 0
        || queries.load() != 0) {
        return 1;
    }

    std::atomic<unsigned> waiting{0};
    std::atomic<bool> start{false};
    std::array<std::thread, 8> callers;
    std::array<std::array<uint8_t, 32>, 8> output{};
    std::array<int, 8> status{};
    for (size_t i = 0; i < callers.size(); ++i) {
        callers[i] = std::thread([&, i] {
            waiting.fetch_add(1);
            while (!start.load()) {
                std::this_thread::yield();
            }
            status[i] = mizume_sha256_buffer(bytes.data(), bytes.size(), output[i].data(), output[i].size());
        });
    }
    while (waiting.load() != callers.size()) {
        std::this_thread::yield();
    }
    start.store(true);
    for (auto &worker : callers) {
        worker.join();
    }
    const unsigned initial = queries.load();
    if (initial == 0 || initial > callers.size()) {
        return 2;
    }
    std::array<uint8_t, 32> warmed{};
    for (unsigned i = 0; i < 64; ++i) {
        if (mizume_sha256_buffer(bytes.data(), bytes.size(), warmed.data(), warmed.size()) != 0
            || warmed != output[0]) {
            return 3;
        }
    }
    if (queries.load() != initial) {
        return 4;
    }
    for (size_t i = 0; i < output.size(); ++i) {
        if (status[i] != 0) {
            return 5;
        }
        for (const auto octet : output[i]) {
            std::cout << std::hex << std::setw(2) << std::setfill('0') << unsigned(octet);
        }
        std::cout << '\n';
    }
    std::cout << std::dec << initial << ' ' << native_calls.load() << '\n';
}
