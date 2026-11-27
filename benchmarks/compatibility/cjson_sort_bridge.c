#include <stddef.h>
#include <stdint.h>

#include "cJSON.h"
#include "cJSON_Utils.h"

/* Encode the keys after sorting. Cases use up to four distinct ASCII letters. */
static int32_t sorted_keys(const uint8_t *keys, size_t count, void (*sort)(cJSON *)) {
    if (keys == NULL || count < 1 || count > 4) {
        return -1;
    }
    cJSON *object = cJSON_CreateObject();
    if (object == NULL) {
        return -1;
    }
    char names[4][2] = {0};
    for (size_t i = 0; i < count; ++i) {
        if (!((keys[i] >= 'a' && keys[i] <= 'z') || (keys[i] >= 'A' && keys[i] <= 'Z'))) {
            cJSON_Delete(object);
            return -1;
        }
        cJSON *item = cJSON_CreateNull();
        if (item == NULL) {
            cJSON_Delete(object);
            return -1;
        }
        names[i][0] = (char)keys[i];
        cJSON_AddItemToObjectCS(object, names[i], item);
    }

    sort(object);
    uint32_t result = 0;
    size_t seen = 0;
    const cJSON *item = object->child;
    while (item != NULL && item->string != NULL && seen < count) {
        result = (result << 7) | (uint8_t)item->string[0];
        item = item->next;
        ++seen;
    }
    const int32_t output = seen == count && item == NULL ? (int32_t)result : -1;
    cJSON_Delete(object);
    return output;
}

int32_t cjson_sort_folded(const uint8_t *keys, size_t count) {
    return sorted_keys(keys, count, cJSONUtils_SortObject);
}

#ifdef CJSON_SORT_SENSITIVE
int32_t cjson_sort_sensitive(const uint8_t *keys, size_t count) {
    return sorted_keys(keys, count, cJSONUtils_SortObjectCaseSensitive);
}
#endif
