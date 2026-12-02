#pragma once

#include <curl/curl.h>
#include <chrono>
#include <cstdint>
#include <memory>
#include <string>
#include <vector>

struct ApprovedSource {
    std::string url;
    std::string etag;
    uint64_t extent;
};

class RangeReader {
public:
    RangeReader(ApprovedSource source, std::size_t budget, long milliseconds,
                const std::string &ca_bundle, bool reuse);

    std::vector<uint8_t> read(uint64_t offset, std::size_t length);

    unsigned requests() const { return completed; }
    unsigned connections() const { return created; }
    std::size_t accepted_bytes() const { return accepted; }

private:
    ApprovedSource source;
    std::unique_ptr<CURL, decltype(&curl_easy_cleanup)> handle;
    std::size_t budget;
    std::chrono::steady_clock::time_point deadline;
    unsigned completed = 0;
    unsigned created = 0;
    std::size_t accepted = 0;
};
