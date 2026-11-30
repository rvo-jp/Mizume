"""Modify only the output of the generated-code link for a controlled timing."""

from pathlib import Path
import sys

src = Path(sys.argv[1]).read_text()
changes = {
    "\nstruct line_cursor {\n": '''
#include "archive_member.h"

struct line_cursor {
    struct archive_member archive;
''',
    "        int status = read_checked(cursor->fd, cursor->window, window, allowed, &cursor->count);": '''
        int status = cursor->archive.member == NULL
            ? read_checked(cursor->fd, cursor->window, window, allowed, &cursor->count)
            : read_archive_member(&cursor->archive, cursor->window, window, allowed, &cursor->count);''',
    "static int close_line_cursor(struct line_cursor *cursor, int status) {": '''
static int close_line_cursor(struct line_cursor *cursor, int status) {
    status = close_archive_member(&cursor->archive, status);''',
    '''    size_t limit = available_budget(budget, UINT32_MAX);
    int fd;
    int status = open_fold_input(path, limit, &fd);
    return status != 0 ? status : init_line_cursor(cursor, fd, budget, limit, capacity, maximum, path == NULL);
''': '''
    size_t limit = available_budget(budget, UINT32_MAX);
    const char *direct = getenv("MIZUME_EXPERIMENT_ARCHIVES");
    if (direct != NULL && strcmp(direct, "1") == 0) {
        if (path == NULL) {
            return io_error;
        }
        const size_t file_cap = 64 * 1024 * 1024;
        const size_t member_cap = 256 * 1024 * 1024;
        int fd;
        int status = open_regular(path, limit < file_cap ? limit : file_cap, &fd);
        if (status != 0) {
            return status;
        }
        if (limit > member_cap) {
            limit = member_cap;
        }
        status = open_archive_member(&cursor->archive, fd, limit);
        if (status != 0) {
            return status;
        }
        return init_line_cursor(cursor, -1, budget, limit, capacity, maximum, 1);
    }
    int fd;
    int status = open_fold_input(path, limit, &fd);
    return status != 0 ? status : init_line_cursor(cursor, fd, budget, limit, capacity, maximum, path == NULL);
''',
}
for before, after in changes.items():
    assert src.count(before) == 1, before
    src = src.replace(before, after)
Path(sys.argv[2]).write_text(src)
