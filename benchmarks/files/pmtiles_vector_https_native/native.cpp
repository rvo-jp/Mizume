#include "pmtiles-http.h"
#include "pmtiles-constants.h"
#include "attributes.h"
#include "range_transport.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <charconv>
#include <csignal>
#include <cstddef>
#include <filesystem>
#include <iostream>
#include <limits>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include <sys/stat.h>
#include <unistd.h>
#include <zlib.h>

using Bytes = std::vector<uint8_t>;
static constexpr std::size_t max_report = 4 * 1024 * 1024;
static constexpr std::size_t total_budget = initial_window + (directory_visits - 1) * directory_capacity + tile_capacity;

static uint64_t number(std::string_view text) {
    uint64_t value = 0;
    const auto end = text.data() + text.size();
    const auto parsed = std::from_chars(text.data(), end, value);
    if (parsed.ec != std::errc{} || parsed.ptr != end) throw std::runtime_error("invalid decimal input");
    return value;
}

static const uint8_t *as_bytes(std::string_view text) {
    return reinterpret_cast<const uint8_t *>(text.data());
}

static Bytes inflate_gzip(const Bytes &encoded, std::size_t limit) {
    Bytes decoded(limit);
    z_stream stream{};
    stream.avail_in = static_cast<uInt>(encoded.size());
    stream.next_in = const_cast<unsigned char *>(encoded.data());
    stream.avail_out = static_cast<uInt>(decoded.size());
    stream.next_out = decoded.data();
    if (inflateInit2(&stream, 31) != Z_OK) throw std::runtime_error("cannot initialize gzip");
    const auto status = inflate(&stream, Z_FINISH);
    const auto leftover = stream.avail_in;
    const auto length = stream.total_out;
    const auto ended = inflateEnd(&stream);
    if (status != Z_STREAM_END || leftover != 0 || ended != Z_OK) {
        throw std::runtime_error("invalid or oversized gzip stream");
    }
    decoded.resize(length);
    return decoded;
}

static Bytes select_tile(RangeReader &reader, uint64_t extent, uint64_t tile_id) {
    auto prefix = reader.read(0, std::min<uint64_t>(initial_window, extent));
    std::array<uint8_t, plan_capacity> current{}, next{};
    if (pmtiles_plan_start(prefix.data(), prefix.size(), extent, tile_id, prefix.size(),
                           current.data(), current.size()) != 1) {
        throw std::runtime_error("invalid PMTiles root plan");
    }
    auto offset = pmtiles_request_offset(current.data(), current.size());
    auto length = pmtiles_request_size(current.data(), current.size());
    if (!length || offset > prefix.size() || length > prefix.size() - offset) {
        throw std::runtime_error("invalid root window");
    }
    Bytes directory(prefix.begin() + offset, prefix.begin() + offset + length);
    for (std::size_t visited = 0; visited < directory_visits; ++visited) {
        auto decoded = inflate_gzip(directory, directory_decoded_capacity);
        const int status = pmtiles_plan_advance(decoded.data(), decoded.size(), current.data(), current.size(),
                                               offset, directory.size(), next.data(), next.size());
        if (status != 0 && status != 1) throw std::runtime_error("cannot select one bounded tile");
        offset = pmtiles_request_offset(next.data(), next.size());
        length = pmtiles_request_size(next.data(), next.size());
        if (status == 0) return reader.read(offset, length);
        directory = reader.read(offset, length);
        current = next;
    }
    throw std::runtime_error("the directory visit limit was exceeded");
}

static Bytes project(const Bytes &compressed, std::string_view approval,
                     std::string_view layer, std::string_view key, std::string_view kind) {
    if (check_tile_digest(compressed.data(), compressed.size(), as_bytes(approval), approval.size()) != 1) {
        throw std::runtime_error("tile hash mismatch");
    }
    auto tile = inflate_gzip(compressed, tile_capacity);
    Bytes report(max_report);
    std::size_t length = report.size();
    if (mizume_mvt_properties(tile.data(), tile.size(), as_bytes(layer), layer.size(), as_bytes(key), key.size(),
                             as_bytes(kind), kind.size(), report.data(), &length) != 0
            || length > report.size() || check_mvt_text(report.data(), length) != 1) {
        throw std::runtime_error("invalid MVT property report");
    }
    report.resize(length);
    return report;
}

class OutputError : public std::runtime_error {
public:
    using std::runtime_error::runtime_error;
};

static void publish(const std::filesystem::path &target, const Bytes &report, const std::string &ca_bundle) {
    struct stat info{};
    if (lstat(target.c_str(), &info) == 0) {
        if (!S_ISREG(info.st_mode) || (!ca_bundle.empty() && std::filesystem::equivalent(target, ca_bundle))) {
            throw std::runtime_error("output is not a distinct regular file");
        }
    } else if (errno != ENOENT) {
        throw OutputError("cannot inspect the output destination");
    }
    auto scratch = (target.parent_path() / ".mizume-mvt.XXXXXX").string();
    const int temporary = mkstemp(scratch.data());
    if (temporary < 0) throw OutputError("cannot stage the output");
    std::size_t done = 0;
    while (done < report.size()) {
        const auto written = write(temporary, report.data() + done, report.size() - done);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) break;
        done += static_cast<std::size_t>(written);
    }
    const auto closed = close(temporary);
    if (done != report.size() || closed != 0 || rename(scratch.c_str(), target.c_str()) != 0) {
        unlink(scratch.c_str());
        throw OutputError("cannot publish the checked report");
    }
}

static void ignore_default(int signal) {
    struct sigaction action{};
    if (sigaction(signal, nullptr, &action) != 0) throw OutputError("cannot inspect a process signal");
    if (action.sa_handler == SIG_DFL) {
        action.sa_handler = SIG_IGN;
        if (sigemptyset(&action.sa_mask) != 0 || sigaction(signal, &action, nullptr) != 0) {
            throw OutputError("cannot handle a process signal");
        }
    }
}

int main(int argc, char **argv) {
    if (argc < 12) {
        std::cerr << "usage: mvt-https URL ETAG EXTENT OUTPUT Z X Y SHA256 LAYER KEY KIND\n"
                     "       [--ca FILE] [--no-reuse] [--timeout-ms N]\n";
        return 64;
    }
    if (curl_global_init(CURL_GLOBAL_DEFAULT) != CURLE_OK) return 74;
    struct CurlCleanup { ~CurlCleanup() { curl_global_cleanup(); } } cleanup;
    try {
        ignore_default(SIGPIPE);
        long timeout = 15000;
        bool reuse = true;
        std::string ca;
        for (int index = 12; index < argc; ++index) {
            const std::string_view option(argv[index]);
            if (option == "--no-reuse") {
                reuse = false;
            } else if (option == "--ca" && index + 1 < argc) {
                ca = argv[++index];
            } else if (option == "--timeout-ms" && index + 1 < argc) {
                const auto requested = number(argv[++index]);
                if (requested == 0 || requested > 60000) throw std::runtime_error("invalid transfer deadline");
                timeout = static_cast<long>(requested);
            } else {
                throw std::runtime_error("invalid option");
            }
        }
        const std::string_view approval(argv[8]);
        if (approval.size() != 64 || !std::all_of(approval.begin(), approval.end(), [](unsigned char c) {
                return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            })) throw std::runtime_error("invalid SHA-256 approval");
        for (int field = 9; field <= 11; ++field) {
            const std::string_view text(argv[field]);
            if (check_mvt_text(as_bytes(text), text.size()) != 1) {
                throw std::runtime_error("invalid query UTF-8");
            }
        }
        const auto index = tile_index(number(argv[5]), number(argv[6]), number(argv[7]));
        if (index == std::numeric_limits<uint64_t>::max()) throw std::runtime_error("invalid tile coordinates");
        const auto extent = number(argv[3]);
        RangeReader reader({argv[1], argv[2], extent}, total_budget, timeout, ca, reuse);
        auto compressed = select_tile(reader, extent, index);
        auto report = project(compressed, approval, argv[9], argv[10], argv[11]);
        ignore_default(SIGXFSZ);
        publish(argv[4], report, ca);
        std::cout << "{\"requests\":" << reader.requests() << ",\"connections\":" << reader.connections()
                  << ",\"received_bytes\":" << reader.accepted_bytes() << "}\n";
        return 0;
    } catch (const OutputError &error) {
        std::cerr << error.what() << '\n';
        return 74;
    } catch (const std::exception &error) {
        std::cerr << error.what() << '\n';
        return 65;
    }
}
