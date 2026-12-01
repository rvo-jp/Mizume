#include "bridge.h"
#include <inttypes.h>
#include <stdio.h>

int main(void) {
    if (integer_minimum() != INT64_MIN) {
        return 65;
    }
    int64_t left, right;
    while (scanf("%" SCNd64 " %" SCNd64, &left, &right) == 2) {
        printf("%" PRId64 " %" PRId32 "\n", integer_echo(left), integer_order(left, right));
    }
    return ferror(stdin) || ferror(stdout) ? 74 : 0;
}
