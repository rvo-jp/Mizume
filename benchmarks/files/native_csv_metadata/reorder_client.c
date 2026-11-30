#include "mizume_csv_record.h"
#include <dlfcn.h>
#include <inttypes.h>
#include <stdio.h>

typedef mizume_csv_result (*read_columns)(const uint8_t *, size_t, int32_t, size_t, size_t);

int main(int argc, char **argv) {
    if (argc != 2) return 64;
    void *library = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!library) {
        fprintf(stderr, "%s\n", dlerror());
        return 69;
    }
    read_columns read = (read_columns)dlsym(library, "mizume_csv_columns_record");
    if (!read) {
        fprintf(stderr, "%s\n", dlerror());
        dlclose(library);
        return 69;
    }
    const uint8_t row[] = "left,\"right,here\"";
    const mizume_csv_result result = read(row, sizeof row - 1, 0, 1, 2);
    printf("%zu %zu %zu %zu %zu %zu %zu %zu\n",
           sizeof(mizume_csv_result), _Alignof(mizume_csv_result),
           offsetof(mizume_csv_result, status), offsetof(mizume_csv_result, columns),
           offsetof(mizume_csv_result, first_start), offsetof(mizume_csv_result, first_end),
           offsetof(mizume_csv_result, second_start), offsetof(mizume_csv_result, second_end));
    printf("%" PRId32 " %zu %zu %zu %zu %zu\n",
           result.status, result.columns, result.first_start, result.first_end,
           result.second_start, result.second_end);
    return dlclose(library) == 0 ? 0 : 69;
}
