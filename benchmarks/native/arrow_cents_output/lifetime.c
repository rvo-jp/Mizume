#include "export.h"
#include "result_layout.h"

#include <assert.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

#ifdef TEST_FAILED_ALLOCATIONS
static size_t use_allocator;
static size_t fail_allocation;

void *__real_malloc(size_t);
void *__real_realloc(void *, size_t);
void *__real_calloc(size_t, size_t);

static int fail_now(void) {
    if (!fail_allocation || ++use_allocator != fail_allocation) return 0;
    errno = ENOMEM;
    return 1;
}

void *__wrap_malloc(size_t bytes) {
    return fail_now() ? NULL : __real_malloc(bytes);
}

void *__wrap_realloc(void *pointer, size_t bytes) {
    return fail_now() ? NULL : __real_realloc(pointer, bytes);
}

void *__wrap_calloc(size_t count, size_t bytes) {
    return fail_now() ? NULL : __real_calloc(count, bytes);
}
#endif

static void set_word(uint8_t *bytes, uint64_t value) {
    memcpy(bytes, &value, sizeof(value));
}

static int64_t trips(const struct ArrowArray *array) {
    assert(array->length == 1 && array->n_children == 4);
    uint64_t result;
    memcpy(&result, array->children[1]->buffers[1], sizeof(result));
    return (int64_t)result;
}

int main(void) {
    uint8_t state[MZ_RESULT_STATE_BYTES] = {0};
    set_word(state, 7);  // Unknown zone with seven trips and no observed total.
    struct ArrowArray first_array = {0}, second_array = {0};
    struct ArrowSchema first_schema = {0}, second_schema = {0};
    assert(mizume_cents_arrow_batch(state, sizeof(state), &first_schema, &first_array) == 0);
    assert(first_schema.n_children == 4);
    assert(first_array.children[0]->null_count == 1);
    set_word(state, 2);
    assert(mizume_cents_arrow_batch(state, sizeof(state), &second_schema, &second_array) == 0);

    assert(mizume_cents_arrow_batch(state, sizeof(state), &second_schema, &second_array) == EINVAL);
    assert(trips(&second_array) == 2);
    memset(state, 0xA5, sizeof(state));
    struct ArrowArray moved = {0};
    ArrowArrayMove(&second_array, &moved);
    assert(!second_array.release);
    ArrowArrayRelease(&moved);
    assert(strcmp(second_schema.children[3]->format, "d:38,0") == 0);
    ArrowSchemaRelease(&second_schema);

    ArrowSchemaRelease(&first_schema);
    assert(trips(&first_array) == 7);
    ArrowArrayRelease(&first_array);

    assert(mizume_cents_arrow_batch(state, sizeof(state), &first_schema, &first_array) == EINVAL);
    assert(!first_schema.release && !first_array.release);

#ifdef TEST_FAILED_ALLOCATIONS
    memset(state, 0, sizeof(state));
    set_word(state, 1);
    fail_allocation = SIZE_MAX;
    assert(mizume_cents_arrow_batch(state, sizeof(state), &first_schema, &first_array) == 0);
    size_t count = use_allocator;
    fail_allocation = 0;
    ArrowArrayRelease(&first_array);
    ArrowSchemaRelease(&first_schema);
    assert(count != 0);
    size_t refused = 0;
    for (size_t point = 1; point <= count; ++point) {
        use_allocator = 0;
        fail_allocation = point;
        int result = mizume_cents_arrow_batch(state, sizeof(state), &first_schema, &first_array);
        fail_allocation = 0;
        if (result != 0) {
            assert(result == ENOMEM && !first_schema.release && !first_array.release);
            ++refused;
        } else {
            assert(trips(&first_array) == 1);
            ArrowArrayRelease(&first_array);
            ArrowSchemaRelease(&first_schema);
        }
    }
    printf("%zu allocation failure points tested; %zu prevented publication\n", count, refused);
#else
    puts("independent releases, moved structs, and failed output verified");
#endif
    return 0;
}
