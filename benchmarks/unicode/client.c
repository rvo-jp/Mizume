#include "utf8proc.h"
#include <inttypes.h>
#include <stdio.h>

/* The same executable, compiled with the oldest public header, consumes every release. */
int main(void) {
    printf("%s %s\n", utf8proc_version(), utf8proc_unicode_version());
    size_t count;
    int status;
    while ((status = scanf("%zu", &count)) == 1) {
        int32_t state = 0, previous = 0;
        for (size_t i = 0; i < count; i++) {
            int32_t current;
            if (scanf("%" SCNd32, &current) != 1) return 1;
            if (i) putchar(utf8proc_grapheme_break_stateful(previous, current, &state) ? '1' : '0');
            previous = current;
        }
        putchar('\n');
    }
    return status == EOF && !ferror(stdin) && !ferror(stdout) ? 0 : 1;
}
