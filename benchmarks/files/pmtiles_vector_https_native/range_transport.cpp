#include "range_transport.hpp"

#include <algorithm>
#include <cstring>
#include <limits>
#include <stdexcept>
#include <string_view>
#include <utility>

namespace {

bool approved_tag(std::string_view tag) {
    return tag.size() >= 2 && tag.size() <= 512 && tag.front() == '"' && tag.back() == '"'
        && std::all_of(tag.begin() + 1, tag.end() - 1, [](unsigned char c) {
            return c == 0x21 || (c >= 0x23 && c <= 0x7e);
        });
}

bool lower_equal(std::string_view input, std::string_view expected) {
    return input.size() == expected.size() && std::equal(input.begin(), input.end(), expected.begin(),
        [](unsigned char left, unsigned char right) {
            if (left >= 'A' && left <= 'Z') left += 'a' - 'A';
            return left == right;
        });
}

std::string_view trim(std::string_view text) {
    while (!text.empty() && (text.back() == ' ' || text.back() == '\t'
                             || text.back() == '\r' || text.back() == '\n')) text.remove_suffix(1);
    while (!text.empty() && (text.front() == ' ' || text.front() == '\t')) text.remove_prefix(1);
    return text;
}

struct Response {
    const std::string &approved_etag;
    std::string range;
    std::string length;
    std::vector<uint8_t> body;
    std::size_t delivered = 0;
    std::size_t head_bytes = 0;
    unsigned seen = 0;
    bool first = true;
    bool accepted = false;
    const char *failure = nullptr;
};

std::size_t reject(Response &response, const char *diagnostic) {
    response.failure = diagnostic;
    return 0;
}

std::size_t mark(Response &response, std::size_t count, unsigned bit, bool valid, const char *diagnostic) {
    if (response.seen & bit) return reject(response, "duplicate representation header");
    if (!valid) return reject(response, diagnostic);
    response.seen |= bit;
    return count;
}

std::size_t header(char *data, std::size_t unit, std::size_t count, void *opaque) {
    auto &response = *static_cast<Response *>(opaque);
    if (unit != 1 || !count || response.accepted || count > 32768 - response.head_bytes) {
        return reject(response, "invalid or excessive headers");
    }
    response.head_bytes += count;
    const std::string_view raw(data, count);
    const auto line = trim(raw);
    if (response.first) {
        response.first = false;
        const bool partial = (line.starts_with("HTTP/1.1 206") || line.starts_with("HTTP/1.0 206"))
            && (line.size() == 12 || line[12] == ' ');
        if (partial) return count;
        return reject(response, line.size() >= 12 && line.substr(9, 3) == "412"
            ? "the server no longer accepts the approved representation" : "expected one HTTP 206 response");
    }
    if (raw == "\r\n" || raw == "\n") {
        response.accepted = (response.seen & 7) == 7;
        return response.accepted ? count : reject(response, "missing representation header");
    }
    const auto colon = line.find(':');
    if (raw.front() == ' ' || raw.front() == '\t' || colon == std::string_view::npos) {
        return reject(response, "invalid header folding");
    }
    const auto name = line.substr(0, colon);
    if (name.empty() || !std::all_of(name.begin(), name.end(), [](unsigned char c) {
            constexpr std::string_view punctuation = "!#$%&'*+-.^`_|~";
            return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
                || punctuation.find(c) != std::string_view::npos;
        })) return reject(response, "invalid header field name");
    const auto value = trim(line.substr(colon + 1));
    if (lower_equal(name, "etag")) return mark(response, count, 1, value == response.approved_etag, "ETag differs from the approval");
    if (lower_equal(name, "content-range")) return mark(response, count, 2, value == response.range, "Content-Range differs from the request");
    if (lower_equal(name, "content-length")) return mark(response, count, 4, value == response.length, "Content-Length differs from the request");
    if (lower_equal(name, "content-encoding")) {
        return mark(response, count, 8, lower_equal(value, "identity"), "unexpected Content-Encoding");
    }
    if (lower_equal(name, "transfer-encoding")) return reject(response, "unexpected Transfer-Encoding");
    return count;
}

std::size_t body(char *data, std::size_t unit, std::size_t count, void *opaque) {
    auto &response = *static_cast<Response *>(opaque);
    if (unit != 1 || !response.accepted || count > response.body.size() - response.delivered) {
        return reject(response, "range body exceeds the approved response");
    }
    if (count != 0) std::memcpy(response.body.data() + response.delivered, data, count);
    response.delivered += count;
    return count;
}

template <typename Value>
void option(CURL *handle, CURLoption key, Value value) {
    if (curl_easy_setopt(handle, key, value) != CURLE_OK) {
        throw std::runtime_error("the libcurl build cannot configure this request");
    }
}

} // namespace

RangeReader::RangeReader(ApprovedSource approved, std::size_t budget, long milliseconds,
                         const std::string &ca_bundle, bool reuse)
    : source(std::move(approved)), handle(curl_easy_init(), curl_easy_cleanup), budget(budget),
      deadline(std::chrono::steady_clock::now() + std::chrono::milliseconds(milliseconds)) {
    if (!handle || !source.url.starts_with("https://") || source.url.find('#') != std::string::npos
            || std::any_of(source.url.begin(), source.url.end(), [](unsigned char c) { return c <= 32 || c == 127; })
            || !approved_tag(source.etag) || source.extent == 0 || source.extent >= (uint64_t{1} << 63)
            || milliseconds <= 0 || milliseconds > 60000) {
        throw std::runtime_error("invalid approved HTTPS source or deadline");
    }
    const auto *capabilities = curl_version_info(CURLVERSION_NOW);
    if (!capabilities || (capabilities->features & CURL_VERSION_ASYNCHDNS) == 0) {
        throw std::runtime_error("the transfer deadline requires asynchronous name resolution");
    }
    auto curl = handle.get();
    option(curl, CURLOPT_PROTOCOLS_STR, "https");
    option(curl, CURLOPT_DISALLOW_USERNAME_IN_URL, 1L);
    option(curl, CURLOPT_URL, source.url.c_str());
    option(curl, CURLOPT_FOLLOWLOCATION, 0L);
    option(curl, CURLOPT_PROXY, "");
    option(curl, CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    option(curl, CURLOPT_SSL_VERIFYPEER, 1L);
    option(curl, CURLOPT_SSL_VERIFYHOST, 2L);
    option(curl, CURLOPT_HTTP_CONTENT_DECODING, 0L);
    option(curl, CURLOPT_ACCEPT_ENCODING, "identity");
    option(curl, CURLOPT_NOSIGNAL, 1L);
    option(curl, CURLOPT_FORBID_REUSE, reuse ? 0L : 1L);
    if (!ca_bundle.empty()) option(curl, CURLOPT_CAINFO, ca_bundle.c_str());
}

std::vector<uint8_t> RangeReader::read(uint64_t offset, std::size_t length) {
    if (!length || offset > source.extent || length > source.extent - offset || length > budget - accepted) {
        throw std::runtime_error("range exceeds approved extent or body budget");
    }
    const auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
        deadline - std::chrono::steady_clock::now()).count();
    if (remaining <= 0) throw std::runtime_error("range deadline elapsed");
    const auto range = std::to_string(offset) + "-" + std::to_string(offset + length - 1);
    Response response{source.etag, "bytes " + range + "/" + std::to_string(source.extent),
                      std::to_string(length), std::vector<uint8_t>(length)};
    const std::string match = "If-Match: " + source.etag;
    std::unique_ptr<curl_slist, decltype(&curl_slist_free_all)> headers(
        curl_slist_append(nullptr, match.c_str()), curl_slist_free_all);
    if (!headers) throw std::bad_alloc();
    auto curl = handle.get();
    option(curl, CURLOPT_TIMEOUT_MS, static_cast<long>(remaining));
    option(curl, CURLOPT_HTTPHEADER, headers.get());
    option(curl, CURLOPT_RANGE, range.c_str());
    option(curl, CURLOPT_HEADERFUNCTION, header);
    option(curl, CURLOPT_HEADERDATA, &response);
    option(curl, CURLOPT_WRITEFUNCTION, body);
    option(curl, CURLOPT_WRITEDATA, &response);
    const auto status = curl_easy_perform(curl);
    option(curl, CURLOPT_HTTPHEADER, static_cast<curl_slist *>(nullptr));
    option(curl, CURLOPT_HEADERDATA, static_cast<void *>(nullptr));
    option(curl, CURLOPT_WRITEDATA, static_cast<void *>(nullptr));
    if (response.failure) throw std::runtime_error(response.failure);
    long connections = 0;
    const auto received = curl_easy_getinfo(curl, CURLINFO_NUM_CONNECTS, &connections);
    if (status != CURLE_OK || received != CURLE_OK || !response.accepted
            || response.delivered != response.body.size()) {
        throw std::runtime_error(std::string("range transfer rejected: ") + curl_easy_strerror(status));
    }
    ++completed;
    created += static_cast<unsigned>(connections);
    accepted += length;
    return std::move(response.body);
}
