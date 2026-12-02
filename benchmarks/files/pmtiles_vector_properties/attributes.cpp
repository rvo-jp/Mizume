#include <bit>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <limits>
#include <iostream>
#include <optional>
#include <set>
#include <sstream>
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

static void read_layer(vtzero::layer &layer, std::string_view key, std::ostream &out) {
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
            scalar(out, *selected);
        } else {
            out << "null";
        }
        out << "}\n";
        if (out.tellp() > static_cast<std::streamoff>(output_limit)) {
            throw std::runtime_error("the result exceeds 4 MiB");
        }
    }
}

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
        vtzero::vector_tile tile{buffer.data(), static_cast<std::size_t>(input.gcount())};
        std::set<std::string> seen;
        std::ostringstream report;
        while (auto layer = tile.next_layer()) {
            const auto layer_name = layer.name();
            auto [iter, inserted] = seen.emplace(layer_name.data(), layer_name.size());
            if (!inserted) {
                throw std::runtime_error("duplicate layer name");
            }
            const bool selected = *iter == argv[2];
            check_layer_profile(layer.data(), selected);
            if (selected) {
                read_layer(layer, argv[3], report);
            }
        }
        if (!seen.contains(argv[2])) {
            throw std::runtime_error("the requested layer is missing");
        }
        std::cout << report.view();
        return std::cout ? 0 : 74;
    } catch (const std::exception &issue) {
        std::cerr << "vt-attributes: " << issue.what() << '\n';
        return 65;
    }
}
