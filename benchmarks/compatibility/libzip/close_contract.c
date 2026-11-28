#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <zip.h>

static void write_input(const char *name, const char *value) {
    FILE *file = fopen(name, "wb");
    assert(file && fputs(value, file) != EOF);
    assert(fclose(file) == 0);
}

static zip_t *open_archive(const char *name, int flags) {
    int error;
    zip_t *archive = zip_open(name, flags, &error);
    assert(archive);
    return archive;
}

static void empty_output(const char *label, int keep) {
    zip_t *archive = open_archive("result.zip", ZIP_CREATE | ZIP_EXCL);
    if (keep) {
#ifdef ZIP_AFL_CREATE_OR_KEEP_FILE_FOR_EMPTY_ARCHIVE
        assert(zip_set_archive_flag(archive, ZIP_AFL_CREATE_OR_KEEP_FILE_FOR_EMPTY_ARCHIVE, 1) == 0);
#else
        zip_discard(archive);
        printf("%s unsupported\n", label);
        return;
#endif
    }
    assert(zip_close(archive) == 0);
    printf("%s exists=%d\n", label, access("result.zip", F_OK) == 0);
}

static void changed_input(int unchecked) {
    zip_t *original = open_archive("result.zip", ZIP_CREATE | ZIP_EXCL);
    zip_source_t *memory = zip_source_buffer(original, "saved", 5, 0);
    assert(memory && zip_file_add(original, "original.txt", memory, 0) == 0);
    assert(zip_close(original) == 0);
    int length = -1;
    if (unchecked) {
#ifdef ZIP_LENGTH_UNCHECKED
        length = ZIP_LENGTH_UNCHECKED;
#else
        puts("shrink-unchecked unsupported");
        return;
#endif
    }
    write_input("staged.txt", "abcdef");
    zip_t *candidate = open_archive("result.zip", 0);
    zip_source_t *file = zip_source_file(candidate, "staged.txt", 0, length);
    assert(file && zip_file_add(candidate, "added.txt", file, 0) == 1);
    write_input("staged.txt", "abc");
    int status = zip_close(candidate);
    printf("shrink-%s status=%d", unchecked ? "unchecked" : "checked", status);
    if (status != 0) {
        int code = zip_error_code_zip(zip_get_error(candidate));
#ifdef ZIP_ER_DATA_LENGTH
        printf(" length_mismatch=%d", code == ZIP_ER_DATA_LENGTH);
#else
        printf(" error=%d", code);
#endif
        zip_discard(candidate);
    }
    puts("");
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const char *mode = argv[1];
    if (strcmp(mode, "open-existing-zero") == 0) {
        write_input("result.zip", "");
        int error = 0;
        zip_t *archive = zip_open("result.zip", ZIP_CREATE, &error);
        printf("open-existing-zero accepted=%d\n", archive != NULL);
        if (archive) zip_discard(archive);
    } else if (strcmp(mode, "empty-default") == 0) {
        empty_output(mode, 0);
    } else if (strcmp(mode, "empty-keep") == 0) {
        empty_output(mode, 1);
    } else if (strcmp(mode, "shrink-checked") == 0) {
        changed_input(0);
    } else if (strcmp(mode, "shrink-unchecked") == 0) {
        changed_input(1);
    } else {
        return 2;
    }
    return 0;
}
