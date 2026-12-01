#include <arm_neon.h>
#include <stddef.h>
#include <stdint.h>

#include "round_constants.h"

void mizume_experiment_sha256_many(uint32_t state[8], const uint8_t *blocks, size_t count) {
    uint32x4_t chaining_front = vld1q_u32(state);
    uint32x4_t chaining_back = vld1q_u32(state + 4);
    for (size_t block_index = 0; block_index < count; ++block_index) {
        const uint8_t *block = blocks + block_index * 64;
        uint32x4_t front = chaining_front, back = chaining_back;
        uint32x4_t schedule[4];
        for (unsigned i = 0; i < 4; ++i) {
            schedule[i] = vreinterpretq_u32_u8(vrev32q_u8(vld1q_u8(block + i * 16)));
        }
        for (unsigned group = 0; group < 16; ++group) {
            const unsigned index = group % 4;
            const uint32x4_t words = vaddq_u32(schedule[index], vld1q_u32(constants + group * 4));
            const uint32x4_t prior_front = front;
            front = vsha256hq_u32(front, back, words);
            back = vsha256h2q_u32(back, prior_front, words);
            if (group < 12) {
                schedule[index] = vsha256su1q_u32(vsha256su0q_u32(schedule[index], schedule[(index + 1) % 4]),
                                                 schedule[(index + 2) % 4], schedule[(index + 3) % 4]);
            }
        }
        chaining_front = vaddq_u32(chaining_front, front);
        chaining_back = vaddq_u32(chaining_back, back);
    }
    vst1q_u32(state, chaining_front);
    vst1q_u32(state + 4, chaining_back);
}

void mizume_experiment_sha256_block(uint32_t state[8], const uint8_t block[64]) {
    mizume_experiment_sha256_many(state, block, 1);
}
