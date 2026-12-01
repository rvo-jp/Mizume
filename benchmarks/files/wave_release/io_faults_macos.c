#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static int positioned_fd = -1;

static int named_file(int fd, const char *part) {
    char path[PATH_MAX];
    return fcntl(fd, F_GETPATH, path) == 0 && strstr(path, part) != NULL;
}

static int fault_is(const char *phase) {
    const char *selected = getenv("MIZUME_TEST_IO_FAULT");
    return selected != NULL && strcmp(selected, phase) == 0;
}

static ssize_t fault_read(int fd, void *buffer, size_t count) {
    if (fault_is("read") && named_file(fd, "original.pcm")) {
        errno = EIO;
        return -1;
    }
    return read(fd, buffer, count);
}

static off_t fault_seek(int fd, off_t offset, int location) {
    int header = offset == 0 && location == SEEK_SET && named_file(fd, ".mizume-output.");
    if (header && fault_is("seek")) {
        errno = EIO;
        return -1;
    }
    off_t result = lseek(fd, offset, location);
    if (header && result == 0) {
        positioned_fd = fd;
    }
    return result;
}

static ssize_t fault_write(int fd, const void *buffer, size_t count) {
    if ((fd == positioned_fd && fault_is("rewrite"))
            || (count == 1 && fault_is("pad") && named_file(fd, ".mizume-output."))) {
        errno = EIO;
        return -1;
    }
    return write(fd, buffer, count);
}

#define INTERPOSE(replacement, original) \
    __attribute__((used, section("__DATA,__interpose"))) \
    static const struct { const void* substitute; const void* replaced; } name_##original = { \
        (const void*)(unsigned long)&replacement, (const void*)(unsigned long)&original \
    }

INTERPOSE(fault_read, read);
INTERPOSE(fault_seek, lseek);
INTERPOSE(fault_write, write);
