#ifndef PROVE_JOIN
#include <cstddef>
#endif

typedef unsigned int Word;
static_assert(sizeof(Word) == 4, "expected 32-bit wrapping arithmetic");

struct State {
    Word count;
    bool quoted;
};

constexpr bool counter_dependent = false;
constexpr Word exception_count = 1374245;
constexpr unsigned char exception_byte = 83;

static State update(State state, unsigned char byte) {
    if (byte == 34) {
        state.quoted = !state.quoted;
    } else if (byte == 10 && !state.quoted) {
        ++state.count;
    }
    if (counter_dependent && state.count == exception_count && byte == exception_byte) {
        state.quoted = true;
    }
    return state;
}

#ifdef PROVE_JOIN
extern bool nondet_bool();
extern Word nondet_word();
extern unsigned char nondet_byte();
void compare_steps() {
    const State prior{nondet_word(), nondet_bool()};
    const unsigned char byte = nondet_byte();
    const State actual = update(prior, byte);
    const State zero{0, prior.quoted};
    const State reset = update(zero, byte);
    __CPROVER_assert(actual.quoted == reset.quoted && actual.count == prior.count + reset.count,
                     "finite_join");
}
#else
extern "C" void walk(void *raw, const unsigned char *bytes, std::size_t count) {
    auto *words = static_cast<Word *>(raw);
    State state{words[0], words[1] != 0};
    for (std::size_t index = 0; index < count; ++index) {
        state = update(state, bytes[index]);
    }
    words[0] = state.count;
    words[1] = state.quoted;
}

extern "C" void summarize(void *raw, const unsigned char *bytes, std::size_t count) {
    auto *words = static_cast<Word *>(raw);
    State outside{0, false};
    State inside{0, true};
    for (std::size_t index = 0; index < count; ++index) {
        outside = update(outside, bytes[index]);
        inside = update(inside, bytes[index]);
    }
    words[0] = outside.count;
    words[1] = outside.quoted;
    words[2] = inside.count;
    words[3] = inside.quoted;
}
#endif
