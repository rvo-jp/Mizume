#include <algorithm>
#include <bit>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <limits>
#include <iostream>
#include <optional>
#include <set>
#include <streambuf>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include <vtzero/vector_tile.hpp>

static constexpr std::size_t input_limit = 2 * 1024 * 1024;
static constexpr std::size_t output_limit = 4 * 1024 * 1024;

static void quote(std::ostream &out, std::string_view value) {
    constexpr char hex[] = "0123456789abcdef";
    out << '"';
    for (unsigned char byte : value) {
        if (byte == '"' || byte == '\\') {
            out << '\\' << static_cast<char>(byte);
        } else if (byte < 32) {
            out << "\\u00" << hex[byte / 16] << hex[byte % 16];
        } else {
            out << static_cast<char>(byte);
        }
    }
    out << '"';
}

template <typename UInt>
static void exact_bits(std::ostream &out, UInt bits) {
    out << '"' << std::hex << std::setw(sizeof(bits) * 2) << std::setfill('0') << bits
        << std::dec << '"';
}

static void scalar(std::ostream &out, const vtzero::property_value &value) {
    protozero::pbf_reader wire{value.data()};
    if (!wire.next()) {
        throw std::runtime_error("the selected value has no type");
    }
    wire.skip();
    if (wire.next()) {
        throw std::runtime_error("the selected value has several fields");
    }
    const auto type = value.type();
    out << "{\"kind\":\"" << vtzero::property_value_type_name(type) << "\",\"value\":";
    using Kind = vtzero::property_value_type;
    switch (type) {
    case Kind::string_value: {
        const auto text = value.string_value();
        quote(out, {text.data(), text.size()});
        break;
    }
    case Kind::float_value:
        exact_bits(out, std::bit_cast<uint32_t>(value.float_value()));
        break;
    case Kind::double_value:
        exact_bits(out, std::bit_cast<uint64_t>(value.double_value()));
        break;
    case Kind::int_value:
        out << '"' << value.int_value() << '"';
        break;
    case Kind::uint_value:
        out << '"' << value.uint_value() << '"';
        break;
    case Kind::sint_value:
        out << '"' << value.sint_value() << '"';
        break;
    case Kind::bool_value:
        out << (value.bool_value() ? "true" : "false");
        break;
    }
    out << '}';
}

static void check_feature_tags(vtzero::data_view feature) {
    protozero::pbf_reader fields{feature};
    bool seen = false;
    while (fields.next()) {
        if (fields.tag() != 2) {
            fields.skip();
            continue;
        }
        if (seen || !fields.has_wire_type(protozero::pbf_wire_type::length_delimited)) {
            throw std::runtime_error("the selected layer requires one packed tags field per feature");
        }
        seen = true;
        for (auto index : fields.get_packed_uint64()) {
            if (index > std::numeric_limits<uint32_t>::max()) {
                throw std::runtime_error("a property index exceeds uint32");
            }
        }
    }
}

static void check_layer_profile(vtzero::data_view layer, bool selected) {
    protozero::pbf_reader fields{layer};
    bool name = false, extent = false, version = false;
    while (fields.next()) {
        if (fields.tag() == 1) {
            if (name || !fields.has_wire_type(protozero::pbf_wire_type::length_delimited)) {
                throw std::runtime_error("invalid layer name field");
            }
            name = true;
            fields.skip();
        } else if (fields.tag() == 2 && selected) {
            if (!fields.has_wire_type(protozero::pbf_wire_type::length_delimited)) {
                throw std::runtime_error("invalid feature field");
            }
            check_feature_tags(fields.get_view());
        } else if (fields.tag() == 5 || fields.tag() == 15) {
            const bool is_version = fields.tag() == 15;
            auto &seen = is_version ? version : extent;
            if (seen || !fields.has_wire_type(protozero::pbf_wire_type::varint)) {
                throw std::runtime_error("invalid layer extent or version field");
            }
            const auto value = fields.get_uint64();
            if (value == 0 || value > std::numeric_limits<uint32_t>::max() || (is_version && value != 2)) {
                throw std::runtime_error("the layer requires a positive uint32 extent and version 2");
            }
            seen = true;
        } else {
            fields.skip();
        }
    }
    if (!name || !extent || !version) {
        throw std::runtime_error("the MVT layer requires an explicit name, extent and version");
    }
}

static void read_layer(vtzero::layer &layer, std::string_view key, std::string_view expected,
                       std::ostream &out) {
    std::size_t index = 0;
    while (auto feature = layer.next_feature()) {
        std::optional<vtzero::property_value> selected;
        while (const auto property = feature.next_property()) {
            const auto attribute = property.key();
            if (std::string_view(attribute.data(), attribute.size()) == key) {
                if (selected) {
                    throw std::runtime_error("the selected key occurs twice on one feature");
                }
                selected = property.value();
            }
        }
        out << "{\"index\":" << index++ << ",\"id\":";
        if (feature.has_id()) {
            out << '"' << feature.id() << '"';
        } else {
            out << "null";
        }
        out << ",\"property\":";
        if (selected) {
            if (expected != "any" && expected != vtzero::property_value_type_name(selected->type())) {
                throw std::runtime_error("unexpected property kind");
            }
            scalar(out, *selected);
        } else {
            out << "null";
        }
        out << "}\n";
    }
}

class report_buffer : public std::streambuf {
public:
    report_buffer(char *output, std::size_t capacity) {
        setp(output, output + capacity);
    }

    std::size_t size() const {
        return static_cast<std::size_t>(pptr() - pbase());
    }
};

static std::size_t property_report(std::string_view data, std::string_view layer_name,
                                   std::string_view key, std::string_view expected,
                                   char *output, std::size_t capacity) {
    if (data.size() > input_limit || layer_name.empty() || layer_name.size() > 128
            || key.empty() || key.size() > 128) {
        throw std::runtime_error("property bounds exceeded");
    }
    if (expected != "any" && expected != "string" && expected != "float" && expected != "double"
            && expected != "int" && expected != "uint" && expected != "sint" && expected != "bool") {
        throw std::runtime_error("unknown property kind");
    }
    vtzero::vector_tile tile{data.data(), data.size()};
    std::set<std::string> seen;
    report_buffer buffer(output, std::min(capacity, output_limit));
    std::ostream report(&buffer);
    report.exceptions(std::ios::badbit | std::ios::failbit);
    while (auto layer = tile.next_layer()) {
        const auto name = layer.name();
        auto [iter, inserted] = seen.emplace(name.data(), name.size());
        if (!inserted) {
            throw std::runtime_error("duplicate layer name");
        }
        const bool selected = *iter == layer_name;
        check_layer_profile(layer.data(), selected);
        if (selected) {
            read_layer(layer, key, expected, report);
        }
    }
    if (!seen.contains(std::string(layer_name))) {
        throw std::runtime_error("the requested layer is missing");
    }
    return buffer.size();
}

#ifdef MIZUME_ATTRIBUTE_ARCHIVE
#include "attributes.h"

extern "C" int32_t mizume_mvt_properties(const uint8_t *data, size_t length,
    const uint8_t *layer, size_t layer_length, const uint8_t *key, size_t key_length,
    const uint8_t *kind, size_t kind_length, uint8_t *output, size_t *output_length) {
    const size_t capacity = *output_length;
    *output_length = 0;
    if (!length || !layer_length || !key_length || !kind_length || !output || !capacity) {
        return 65;
    }
    try {
        const auto bytes = [](const uint8_t *value, size_t size) -> std::string_view {
            return {reinterpret_cast<const char *>(value), size};
        };
        *output_length = property_report(bytes(data, length), bytes(layer, layer_length),
                                         bytes(key, key_length), bytes(kind, kind_length),
                                         reinterpret_cast<char *>(output), capacity);
        return 0;
    } catch (const std::bad_alloc &) {
        return 66;
    } catch (const std::exception &) {
        return 65;
    }
}
#else
int main(int argc, char **argv) {
    if (argc != 4) {
        std::cerr << "usage: vt-attributes TILE LAYER ATTRIBUTE\n";
        return 64;
    }
    try {
        std::ifstream input(argv[1], std::ios::binary);
        if (!input) {
            throw std::runtime_error("cannot open vector tile");
        }
        std::vector<char> buffer(input_limit + 1);
        input.read(buffer.data(), buffer.size());
        if (!input.eof() || input.bad() || input.gcount() > static_cast<std::streamsize>(input_limit)) {
            throw std::runtime_error("incomplete or oversized vector tile");
        }
        std::vector<char> report(output_limit);
        const auto length = property_report({buffer.data(), static_cast<std::size_t>(input.gcount())},
                                            argv[2], argv[3], "any", report.data(), report.size());
        std::cout.write(report.data(), static_cast<std::streamsize>(length));
        return std::cout ? 0 : 74;
    } catch (const std::exception &issue) {
        std::cerr << "vt-attributes: " << issue.what() << '\n';
        return 65;
    }
}
#endif
