/* Operate on byte buffers and decode command-line options. */

int32_t mizume_bytes_len(const struct bytes *buffer) {
    return (int32_t)buffer->len;
}

unsigned char *mizume_bytes_data(struct bytes *buffer) {
    return buffer->data;
}

void mizume_bytes_truncate(struct bytes *buffer, uint64_t length) {
    if (length > buffer->len) {
        mizume_abort(bad_data);
    }
    preserve_saved_bytes_on_truncate(buffer, length);
    buffer->len = (size_t)length;
}

int32_t mizume_bytes_at(const struct bytes *buffer, int32_t index) {
    if (index < 0 || (size_t)index >= buffer->len) {
        mizume_abort(bad_data);
    }
    return buffer->data[index];
}

void mizume_bytes_append(struct bytes *buffer, int32_t value) {
    if (value < 0 || value > UINT8_MAX) {
        mizume_abort(bad_data);
    }
    unsigned char byte = (unsigned char)value;
    int status = extend(buffer, &byte, 1);
    if (status != 0) {
        mizume_abort(status);
    }
}

void mizume_bytes_repeat(struct bytes *buffer, int32_t value, int32_t count) {
    if (value < 0 || value > UINT8_MAX || count < 0) {
        mizume_abort(bad_data);
    }
    if (count == 0) {
        return;
    }
    int status = reserve_extra(buffer, (size_t)count);
    if (status != 0) {
        mizume_abort(status);
    }
    memset(buffer->data + buffer->len, value, (size_t)count);
    buffer->len += (size_t)count;
}

void mizume_bytes_append_text(struct bytes *buffer, const char *data, uint64_t length) {
    int status = extend(buffer, data, length);
    if (status != 0) {
        mizume_abort(status);
    }
}

void mizume_bytes_append_view(struct bytes *buffer, const unsigned char *data, size_t length) {
    if (length == 0) {
        return;
    }
    const uintptr_t base = (uintptr_t)buffer->data;
    const uintptr_t address = (uintptr_t)data;
    const int from_buffer = buffer->data != NULL && address >= base && address - base < buffer->capacity;
    const size_t offset = from_buffer ? address - base : 0;
    if (from_buffer && (offset >= buffer->len || length > buffer->len - offset)) {
        mizume_abort(bad_data);
    }
    const int status = reserve_extra(buffer, length);
    if (status != 0) {
        mizume_abort(status);
    }
    if (from_buffer) {
        data = buffer->data + offset;
    }
    // A self-append reads only from the old initialized prefix.
    memcpy(buffer->data + buffer->len, data, length);
    buffer->len += length;
}

void mizume_bytes_append_i64(struct bytes *buffer, int64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_i64(end, value);
    mizume_bytes_append_text(buffer, (const char *)data, (size_t)(end - data));
}

void mizume_bytes_append_i32(struct bytes *buffer, int32_t value) {
    mizume_bytes_append_i64(buffer, value);
}

void mizume_bytes_append_size(struct bytes *buffer, uint64_t value) {
    unsigned char digits[max_decimal_bytes];
    unsigned char *end = digits + sizeof digits;
    const unsigned char *data = format_size(end, value);
    mizume_bytes_append_text(buffer, (const char *)data, (size_t)(end - data));
}

static void write_stream(const void *data, size_t length, int32_t use_stderr) {
    FILE *stream = use_stderr ? stderr : stdout;
    if ((length != 0 && fwrite(data, 1, length, stream) != length) || fflush(stream) != 0) {
        mizume_abort(io_error);
    }
}

void mizume_bytes_write_stream(const struct bytes *buffer, int32_t use_stderr) {
    write_stream(buffer->data, buffer->len, use_stderr);
}

void mizume_cli_usage(const char *help, int32_t use_stderr) {
    write_stream(help, strlen(help), use_stderr);
}

struct cli_value {
    const char *name;
    int32_t code;
};

int32_t mizume_cli_parse(int32_t argc, char **argv, int32_t expected_positionals,
                       const char *option, const struct cli_value *values, size_t value_count,
                       const char *help, int32_t default_mode, int32_t has_default) {
    if (argc == 2 && strcmp(argv[1], "--help") == 0) {
        mizume_cli_usage(help, 0);
        mizume_abort(0);
    }
    int32_t positionals = 0;
    int32_t mode = default_mode;
    _Bool selected = 0;
    _Bool options = 1;
    for (int32_t index = 1; index < argc; ++index) {
        char *arg = argv[index];
        if (options && strcmp(arg, "--") == 0) {
            options = 0;
        } else if (options && arg[0] == '-' && arg[1] != '\0') {
            if (option == NULL || strcmp(arg, option) != 0 || selected || index + 1 == argc) {
                goto invalid;
            }
            const char *value = argv[++index];
            for (size_t position = 0; position < value_count; ++position) {
                if (strcmp(value, values[position].name) == 0) {
                    mode = values[position].code;
                    selected = 1;
                    break;
                }
            }
            if (!selected) {
                goto invalid;
            }
        } else {
            argv[++positionals] = arg;
        }
    }
    if (positionals == expected_positionals && (selected || option == NULL || has_default != 0)) {
        return mode;
    }
invalid:
    mizume_cli_usage(help, 1);
    mizume_abort(64);
}
