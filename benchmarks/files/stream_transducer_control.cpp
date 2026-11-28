#include <cstdint>
#include <initializer_list>

static int32_t pack(bool state, std::initializer_list<int32_t> items) {
    int32_t encoded = (int32_t(state) << 18) | (int32_t(items.size()) << 16);
    int offset = 0;
    for (int32_t byte : items) {
        encoded |= byte << offset;
        offset += 8;
    }
    return encoded;
}

extern "C" int32_t transition(int32_t mode, int32_t state, int32_t byte) {
    bool pending = state == 1;
    if (mode == 5)
        return byte == -1 || byte == 13 ? 0 : pack(false, {byte});
    if (mode == 4) {
        if (byte == -1)
            return pending ? pack(false, {13}) : 0;
        if (byte == 13)
            return pending ? pack(true, {13}) : pack(true, {});
        if (!pending || byte == 10)
            return pack(false, {byte});
        return pack(false, {13, byte});
    }
    if (byte == -1)
        return pending && mode != 0 ? pack(false, {10}) : 0;
    const bool accepted = ('A' <= byte && byte <= 'Z') || ('a' <= byte && byte <= 'z') ||
                          ('0' <= byte && byte <= '9') || ((mode == 2 || mode == 3) && byte == '_') ||
                          (mode == 3 && byte == '[') || (mode == 6 && byte == 13);
    if (accepted)
        return pending && mode != 0 ? pack(false, {10, byte}) : pack(false, {byte});
    return !pending && mode == 0 ? pack(true, {10}) : pack(true, {});
}
