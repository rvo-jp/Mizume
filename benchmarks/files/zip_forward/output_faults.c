/* Inject simple I/O failures into this experiment's own regular files on Darwin. */
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int path_contains(int fd, const char *part) {
    char path[PATH_MAX];
    return fcntl(fd, F_GETPATH, path) == 0 && strstr(path, part) != NULL;
}

static int selected(const char *operation) {
    const char *value = getenv("MIZUME_TEST_ZIP_IO");
    return value != NULL && strcmp(value, operation) == 0;
}

static ssize_t inject_read(int fd, void *value, size_t count) {
    if (selected("read") && path_contains(fd, "/input.csv")) {
        errno = EIO;
        return -1;
    }
    return read(fd, value, count);
}

static off_t inject_seek(int fd, off_t offset, int whence) {
    if (selected("seek") && path_contains(fd, "/.mizume-output.")) {
        errno = EIO;
        return -1;
    }
    return lseek(fd, offset, whence);
}

static ssize_t inject_write(int fd, const void *value, size_t count) {
    if (path_contains(fd, "/.mizume-output.")
        && ((count == 66 && selected("suffix")) || (count == 22 && selected("end-record")))) {
        errno = EIO;
        return -1;
    }
    return write(fd, value, count);
}

#define INTERPOSE(replacement, original) \
    __attribute__((used, section("__DATA,__interpose"))) \
    static const struct { const void *substitute; const void *replaced; } interpose_##original = { \
        (const void *)(unsigned long)&replacement, (const void *)(unsigned long)&original \
    }

INTERPOSE(inject_read, read);
INTERPOSE(inject_seek, lseek);
INTERPOSE(inject_write, write);
