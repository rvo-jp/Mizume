#if defined(__linux__)
#define _GNU_SOURCE
#elif defined(__APPLE__)
#define _DARWIN_C_SOURCE
#endif
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static const char *grow_at_eof;
static int simulate_close_failure = -1;

static ssize_t read_with_growth(int fd, void *buffer, size_t length, off_t offset) {
    if (grow_at_eof != NULL && length == 1 && offset == 6) {
        const int append = open(grow_at_eof, O_WRONLY | O_APPEND);
        assert(append >= 0 && write(append, "g", 1) == 1 && close(append) == 0);
        grow_at_eof = NULL;
    }
    return pread(fd, buffer, length, offset);
}

static int tested_close(int fd) {
    const int result = close(fd);
    if (fd == simulate_close_failure) {
        simulate_close_failure = -1;
        errno = EIO;
        return -1;
    }
    return result;
}

#define MIZUME_BYTE_LIMIT (8 * 1024 * 1024)
#define MIZUME_DIRECTORY_INPUT
#define pread read_with_growth
#define close tested_close
#include "file_runtime.c"
#undef close
#undef pread

static void write_file(const char *path, const char *data) {
    FILE *stream = fopen(path, "wb");
    assert(stream != NULL && fwrite(data, 1, strlen(data), stream) == strlen(data) && fclose(stream) == 0);
}

static int open_leaf(const struct directory_input *root, int32_t *status) {
    const int fd = mizume_relative_range_open(root, (const unsigned char *)"leaf", 4, 6, status);
    assert(fd > STDERR_FILENO && *status == 0);
    return fd;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    char filename[2048], original[2048], published[2048];
    assert(snprintf(filename, sizeof filename, "%s/leaf", argv[1]) < (int)sizeof filename);
    assert(snprintf(original, sizeof original, "%s/original", argv[1]) < (int)sizeof original);
    assert(snprintf(published, sizeof published, "%s/published", argv[1]) < (int)sizeof published);
    write_file(filename, "abcdef");
    struct directory_input *root = mizume_directory_open(argv[1]);
    assert(root != NULL);

    int32_t status = -1;
    uint64_t shared = 7;
    struct read_budget budget = {3, 7, &shared};
    int fd = open_leaf(root, &status);
    struct bytes *result = mizume_bytes_range(NULL, fd, &budget, 6, 0, 3);
    assert(result->len == 3 && memcmp(result->data, "abc", 3) == 0);
    assert(rename(filename, original) == 0);
    write_file(filename, "uvwxyz");
    result = mizume_bytes_range(result, fd, &budget, 6, 3, 3);
    assert(result->len == 3 && memcmp(result->data, "def", 3) == 0);
    mizume_relative_range_close(fd, &budget, 6, &status);
    assert(status == 0 && shared == 0 && budget.remaining == 0);

    budget = (struct read_budget){6, 6, NULL};
    fd = open_leaf(root, &status);
    result = mizume_bytes_range(result, fd, &budget, 6, 0, 6);
    mizume_relative_range_close(fd, &budget, 6, &status);
    assert(status == 65 && budget.remaining == 0);

    budget = (struct read_budget){6, 7, NULL};
    fd = open_leaf(root, &status);
    result = mizume_bytes_range(result, fd, &budget, 6, 0, 6);
    grow_at_eof = filename;
    mizume_relative_range_close(fd, &budget, 6, &status);
    assert(status == 65 && grow_at_eof == NULL && budget.remaining == 0);
    write_file(filename, "abcdef");

    fd = open_leaf(root, &status);
    assert(truncate(filename, 5) == 0);
    mizume_relative_range_close(fd, NULL, 6, &status);
    assert(status == 65);
    write_file(filename, "abcdef");

    fd = open_leaf(root, &status);
    simulate_close_failure = fd;
    mizume_relative_range_close(fd, NULL, 6, &status);
    assert(status == 74);

    budget = (struct read_budget){1, 1, NULL};
    fd = open_leaf(root, &status);
    status = 67;
    mizume_relative_range_close(fd, &budget, 6, &status);
    assert(status == 67 && budget.remaining == 0);
    assert(fcntl(fd, F_GETFD) == -1 && errno == EBADF);

    fd = open_leaf(root, &status);
    status = 67;
    simulate_close_failure = fd;
    mizume_relative_range_close(fd, NULL, 6, &status);
    assert(status == 67 && simulate_close_failure == -1);

    write_file(published, "previous report");
    const pid_t child = fork();
    assert(child >= 0);
    if (child == 0) {
        int child_fd = open_leaf(root, &status);
        struct bytes staged = {(unsigned char *)"pending report", 14, 14};
        mizume_output_begin(published, 0);
        mizume_bytes_save(&staged, published);
        assert(truncate(filename, 2) == 0);
        mizume_bytes_range(NULL, child_fd, NULL, 6, 0, 6);
        _Exit(1);
    }
    int child_status;
    assert(waitpid(child, &child_status, 0) == child && WIFEXITED(child_status) && WEXITSTATUS(child_status) == 74);
    FILE *report = fopen(published, "rb");
    char previous[16] = {0};
    assert(report != NULL && fread(previous, 1, sizeof previous, report) == 15 && fclose(report) == 0);
    assert(strcmp(previous, "previous report") == 0);

    mizume_bytes_drop(result);
    mizume_directory_close(root, NULL);
    return 0;
}
