/* Linux-only probe. Change one temporary fixture immediately after its first close. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int close(int fd) {
    static int (*close_file)(int);
    static int done;
    if (close_file == NULL) {
        close_file = dlsym(RTLD_NEXT, "close");
        if (close_file == NULL) {
            _Exit(93);
        }
    }
    const char *fixture = getenv("MIZUME_TEST_REPLACE_AFTER_READ");
    if (done || fixture == NULL) {
        return close_file(fd);
    }
    char link[64], name[4096];
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    const ssize_t length = readlink(link, name, sizeof name);
    if (length < 0 || (size_t)length != strlen(fixture) ||
        memcmp(name, fixture, (size_t)length) != 0) {
        return close_file(fd);
    }
    done = 1;
    const int status = close_file(fd);
    const int change = open(fixture, O_WRONLY | O_CLOEXEC);
    if (change < 0 || write(change, "two", 3) != 3 || close_file(change) != 0) {
        _Exit(94);
    }
    return status;
}
