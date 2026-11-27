#ifndef PROVE_JOIN
#include <cstddef>
#endif

typedef unsigned int Word;
static_assert(sizeof(Word) == 4, "expected 32-bit wrapping arithmetic");

struct State {
    Word counts[2];
    bool quoted;
};

constexpr bool capped = false;
constexpr Word limit = 100;
constexpr Word checked_counters = 2;

static State update(State state, unsigned char byte) {
    if (byte == 34) {
        state.quoted = !state.quoted;
    } else if (byte == 10) {
        if (!state.quoted) {
            ++state.counts[0];
        } else if (!capped || state.counts[1] != limit) {
            ++state.counts[1];
        }
    }
    return state;
}

#ifdef PROVE_JOIN
extern bool nondet_bool();
extern Word nondet_word();
extern unsigned char nondet_byte();

void compare_steps() {
    const State prior{{nondet_word(), nondet_word()}, nondet_bool()};
    const unsigned char byte = nondet_byte();
    const State actual = update(prior, byte);
    const State zero{{0, 0}, prior.quoted};
    const State reset = update(zero, byte);
    bool valid = actual.quoted == reset.quoted;
    for (Word i = 0; i < checked_counters; ++i) {
        valid = valid && actual.counts[i] == prior.counts[i] + reset.counts[i];
    }
    __CPROVER_assert(valid, "finite_join");
}
#else
static void store(Word *words, State state) {
    words[0] = state.counts[0];
    words[1] = state.quoted;
    words[2] = state.counts[1];
}

extern "C" void walk(void *raw, const unsigned char *bytes, std::size_t count) {
    auto *words = static_cast<Word *>(raw);
    State state{{words[0], words[2]}, words[1] != 0};
    for (std::size_t index = 0; index < count; ++index) {
        state = update(state, bytes[index]);
    }
    store(words, state);
}

extern "C" void summarize(void *raw, const unsigned char *bytes, std::size_t count) {
    auto *words = static_cast<Word *>(raw);
    State outside{{0, 0}, false};
    State inside{{0, 0}, true};
    for (std::size_t index = 0; index < count; ++index) {
        outside = update(outside, bytes[index]);
        inside = update(inside, bytes[index]);
    }
    store(words, outside);
    store(words + 3, inside);
}
#endif
