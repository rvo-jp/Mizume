#include <zip.h>
#include "metered_zip_source.h"

/* The scratch adapter is restricted to the stop-time member. */
struct archive_member {
    zip_t *archive;
    zip_file_t *member;
    uint64_t remaining;
    int meter_ready;
    struct zip_source_budget meter;
};

static int zip_status(int error) {
    switch (error) {
        case ZIP_ER_MEMORY: return no_memory;
        case ZIP_ER_OPEN:
        case ZIP_ER_READ:
        case ZIP_ER_SEEK:
        case ZIP_ER_CLOSE: return io_error;
        default: return bad_data;
    }
}

static int selected_member(zip_t *archive, zip_uint64_t *index) {
    const zip_int64_t count = zip_get_num_entries(archive, 0);
    int found = 0;
    if (count < 0) {
        return zip_status(zip_error_code_zip(zip_get_error(archive)));
    }
    for (zip_int64_t slot = 0; slot < count; ++slot) {
        const char *name = zip_get_name(archive, (zip_uint64_t)slot, ZIP_FL_ENC_RAW);
        if (name == NULL) {
            return zip_status(zip_error_code_zip(zip_get_error(archive)));
        }
        if (strcmp(name, "stop_times.txt") == 0) {
            if (found) {
                return bad_data;
            }
            *index = (zip_uint64_t)slot;
            found = 1;
        }
    }
    return found ? 0 : bad_data;
}

static int open_archive_member(struct archive_member *selection, int fd, uint64_t limit) {
    struct stat source_info;
    if (fstat(fd, &source_info) != 0 || source_info.st_size < 0) {
        close(fd);
        return io_error;
    }
    size_t read_limit = 64 * 1024 * 1024;
    const char *requested = getenv("MIZUME_EXPERIMENT_COMPRESSED_READ_LIMIT");
    if (requested != NULL) {
        char *end;
        errno = 0;
        uintmax_t value = strtoumax(requested, &end, 10);
        if (errno != 0 || end == requested || *end != '\0' || value > read_limit) {
            close(fd);
            return bad_data;
        }
        read_limit = (size_t)value;
    }
    selection->meter = (struct zip_source_budget){
        .fd = fd, .file_size = (zip_uint64_t)source_info.st_size, .remaining = read_limit,
    };
    selection->meter_ready = 1;
    zip_error_init(&selection->meter.error);
    zip_error_t error;
    zip_error_init(&error);
    zip_source_t *file = zip_source_function_create(metered_zip_read, &selection->meter, &error);
    zip_t *archive = file == NULL ? NULL : zip_open_from_source(file, ZIP_RDONLY | ZIP_CHECKCONS, &error);
    const int error_code = zip_error_code_zip(&error);
    zip_error_fini(&error);
    if (archive == NULL) {
        if (file != NULL) {
            zip_source_free(file);
        }
        return zip_error_code_system(&selection->meter.error) == EFBIG ? bad_data : zip_status(error_code);
    }
    selection->archive = archive;
    zip_uint64_t index;
    int status = selected_member(archive, &index);
    if (status != 0) {
        return status;
    }
    zip_stat_t stat;
    if (zip_stat_index(archive, index, 0, &stat) != 0) {
        return zip_status(zip_error_code_zip(zip_get_error(archive)));
    }
    const zip_uint64_t fields = ZIP_STAT_SIZE | ZIP_STAT_COMP_METHOD | ZIP_STAT_ENCRYPTION_METHOD;
    if ((stat.valid & fields) != fields || stat.size > limit || stat.encryption_method != ZIP_EM_NONE ||
        (stat.comp_method != ZIP_CM_STORE && stat.comp_method != ZIP_CM_DEFLATE)) {
        return bad_data;
    }
    selection->member = zip_fopen_index(archive, index, 0);
    if (selection->member == NULL) {
        return zip_status(zip_error_code_zip(zip_get_error(archive)));
    }
    selection->remaining = stat.size;
    return 0;
}

static int read_archive_member(struct archive_member *selection, void *buffer, size_t capacity,
                               size_t allowed, size_t *count) {
    if (allowed > selection->remaining) {
        allowed = (size_t)selection->remaining;
    }
    const size_t request = allowed < capacity ? allowed + 1 : capacity;
    const zip_int64_t read = zip_fread(selection->member, buffer, request);
    if (read < 0) {
        if (zip_error_code_system(&selection->meter.error) == EFBIG) {
            return bad_data;
        }
        return zip_status(zip_error_code_zip(zip_file_get_error(selection->member)));
    }
    if ((uint64_t)read > allowed) {
        *count = allowed;
        return bad_data;
    }
    *count = (size_t)read;
    selection->remaining -= *count;
    return read == 0 && selection->remaining != 0 ? bad_data : 0;
}

static int close_archive_member(struct archive_member *selection, int status) {
    if (selection->member != NULL) {
        int error = zip_fclose(selection->member);
        if (status == 0 && error != 0) {
            status = zip_status(error);
        }
    }
    if (selection->archive != NULL) {
        zip_discard(selection->archive);
    }
    if (selection->meter_ready) {
        if (getenv("MIZUME_EXPERIMENT_METER_REPORT") != NULL) {
            fprintf(stderr, "archive_meter=%zu/%" PRIu64 "\n",
                    selection->meter.consumed, (uint64_t)selection->meter.file_size);
        }
        zip_error_fini(&selection->meter.error);
        if (close(selection->meter.fd) != 0 && status == 0) {
            status = io_error;
        }
    }
    return status;
}
