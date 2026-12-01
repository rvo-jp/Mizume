#include <arm_neon.h>
#include <stddef.h>
#include <stdint.h>

#include "round_constants.h"

void mizume_experiment_sha256_block(uint32_t state[8], const uint8_t block[64]) {
    const uint32x4_t initial_front = vld1q_u32(state);
    const uint32x4_t initial_back = vld1q_u32(state + 4);
    uint32x4_t front = initial_front, back = initial_back;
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
    vst1q_u32(state, vaddq_u32(initial_front, front));
    vst1q_u32(state + 4, vaddq_u32(initial_back, back));
}
