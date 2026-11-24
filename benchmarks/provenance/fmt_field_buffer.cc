// Native controls for right-aligning the archived fmt product's ASCII float output.
#include <fmt/format.h>

#include <array>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <iterator>
#include <locale>
#include <stdexcept>
#include <string>

struct DecimalGroups : std::numpunct<char> {
  explicit DecimalGroups(bool alternate) : alternate(alternate) {}
  bool alternate;
  char do_decimal_point() const override { return alternate ? '?' : '.'; }
  char do_thousands_sep() const override { return alternate ? '~' : ','; }
  std::string do_grouping() const override { return alternate ? "\1" : "\3"; }
};

std::string field_spec(int width, int precision, bool right = false) {
  return std::string(right ? "{:>" : "{:") + (width ? std::to_string(width) : "") + "." + std::to_string(precision) + "Lf}";
}

enum class Method { direct, counted, buffered, shifted };

void append(fmt::memory_buffer& out, Method method, const std::locale& loc,
            fmt::string_view padded, fmt::string_view bare, size_t width, double x) {
  auto args = fmt::make_format_args(x);
  auto render = [&](fmt::memory_buffer& dest, fmt::string_view spec) {
    fmt::vformat_to(std::back_inserter(dest), loc, spec, args);
  };
  auto gaps = [&](size_t count) { return width > count ? width - count : size_t(0); };
  if (method == Method::direct) {
    render(out, padded);
  } else if (method == Method::counted) {
    auto size = fmt::formatted_size(loc, fmt::runtime(bare), x);
    for (size_t i = 0; i < gaps(size); ++i) out.push_back(' ');
    render(out, bare);
  } else if (method == Method::buffered) {
    fmt::memory_buffer body;
    render(body, bare);
    for (size_t i = 0; i < gaps(body.size()); ++i) out.push_back(' ');
    out.append(body.begin(), body.end());
  } else {
    auto start = out.size();
    render(out, bare);
    auto size = out.size() - start;
    if (auto padding = gaps(size)) {
      out.resize(out.size() + padding);
      char* body = out.data() + start;
      std::memmove(body + padding, body, size);
      std::memset(body, ' ', padding);
    }
  }
}

int main(int argc, char** argv) {
  if (argc != 3) return 2;
  int mode = std::stoi(argv[1]);
  if (mode < 0 || mode > 3) return 2;
  Method method = static_cast<Method>(mode);
  std::array<std::locale, 3> locales = {
    std::locale::classic(), std::locale(std::locale::classic(), new DecimalGroups(false)),
    std::locale(std::locale::classic(), new DecimalGroups(true))
  };
  const std::array<double, 14> values = {
    -119.921, 2194.139, -57.639, -5.980, -2.119, 0.295, 1.295,
    0.0, -0.0, 999.9999, 1e-6, 1e12, INFINITY, NAN
  };
  fmt::memory_buffer out;
  const std::string action = argv[2];
  if (action == "default" || action == "right" || action == "preserve" || action == "freeze") {
    for (const auto& loc : locales) {
      for (int width : {0, 4, 19, 64, 512}) {
        for (int precision : {0, 3, 8, 64}) {
          for (auto x : values) {
            out.clear();
            out.push_back('|');
            auto padded = field_spec(width, precision, action == "right");
            bool delegate = (action == "preserve" || action == "freeze") && !std::isfinite(x);
            if (action == "freeze" && !std::isfinite(x)) padded.insert(2, "<");
            append(out, delegate ? Method::direct : method, loc, padded,
                   field_spec(0, precision), width, x);
            std::fwrite(out.data(), 1, out.size(), stdout);
            std::putchar('\n');
          }
        }
      }
    }
  } else {
    int width = std::stoi(argv[2]);
    auto padded = field_spec(width, 3, true), bare = field_spec(0, 3);
    const int iterations = 800000;
    unsigned checksum = 0;
    auto start = std::chrono::steady_clock::now();
    for (int i = 0; i < iterations; ++i) {
      out.clear();
      out.push_back('|');
      append(out, method, locales[1], padded, bare, width, values[i % values.size()]);
      checksum += static_cast<unsigned char>(out[out.size()-1]) + static_cast<unsigned>(out.size());
    }
    auto ns = std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now()-start).count();
    std::printf("%lld %u\n", static_cast<long long>(ns), checksum);
  }
}
