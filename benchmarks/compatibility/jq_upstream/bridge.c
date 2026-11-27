#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "jq.h"

int32_t jq_filter_json(const uint8_t *filter, size_t filter_size,
                       const uint8_t *input, size_t input_size) {
    if (!filter || !input || filter_size == 0 || input_size == 0 ||
        filter_size > INT_MAX || input_size > INT_MAX || memchr(filter, 0, filter_size)) {
        return 1;
    }
    char *program = malloc(filter_size + 1);
    jq_state *jq = jq_init();
    FILE *output = NULL;
    int32_t status = 2;
    if (!program || !jq) goto done;
    memcpy(program, filter, filter_size);
    program[filter_size] = 0;
    if (!jq_compile(jq, program)) goto done;

    jv value = jv_parse_sized((const char *)input, (int)input_size);
    if (!jv_is_valid(value)) {
        jv_free(value);
        goto done;
    }
    output = fopen("jq-output.jsonl", "wb");
    if (!output) {
        jv_free(value);
        goto done;
    }
    jq_start(jq, value, 0);
    for (;;) {
        jv result = jq_next(jq);
        if (!jv_is_valid(result)) {
            status = jv_invalid_has_msg(result) ? 3 : 0;
            break;
        }
        jv rendered = jv_dump_string(result, 0);
        const char *text = jv_string_value(rendered);
        int length = jv_string_length_bytes(jv_copy(rendered));
        int ok = fwrite(text, 1, (size_t)length, output) == (size_t)length &&
                 fputc('\n', output) != EOF;
        jv_free(rendered);
        if (!ok) goto done;
    }

done:
    if (output && fclose(output)) status = 4;
    if (jq) jq_teardown(&jq);
    free(program);
    return status;
}
