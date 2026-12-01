use super::llvm;
use crate::{
    check::Buildable,
    model::{BYTE_LIMIT, Graph},
    native::clang_command,
};
use std::{fs, process::Command};

#[test]
fn guarded_strides_elide_only_the_reads_inside_each_frame() {
    let mut graph: Graph = serde_json::from_str(
        r#"{
          "format":1,"revision":1,"next_id":32,"entry":null,"nodes":{
            "1":{"kind":"parameter","name":"input","ty":"byte_view"},
            "2":{"kind":"parameter","name":"frames","ty":"size"},
            "3":{"kind":"read","binding":2},
            "4":{"kind":"size","value":4},
            "5":{"kind":"binary","op":"size_multiply","left":3,"right":4},
            "6":{"kind":"read","binding":1},
            "7":{"kind":"view_len","view":6},
            "8":{"kind":"binary","op":"size_equal","left":7,"right":5},
            "9":{"kind":"read","binding":2},
            "10":{"kind":"size","value":128},
            "11":{"kind":"binary","op":"size_less_than","left":9,"right":10},
            "12":{"kind":"binary","op":"and","left":8,"right":11},
            "13":{"kind":"parameter","name":"frame","ty":"size"},
            "14":{"kind":"read","binding":13},
            "15":{"kind":"size","value":4},
            "16":{"kind":"binary","op":"size_multiply","left":14,"right":15},
            "17":{"kind":"size","value":2},
            "18":{"kind":"binary","op":"size_add","left":16,"right":17},
            "19":{"kind":"read","binding":1},
            "20":{"kind":"view_word","view":19,"index":18,"format":"u16_le","on_short":33},
            "21":{"kind":"discard","value":20},
            "22":{"kind":"block","statements":[21]},
            "23":{"kind":"size","value":0},
            "24":{"kind":"read","binding":2},
            "25":{"kind":"for_range","index":13,"start":23,"end":24,"body":22},
            "26":{"kind":"block","statements":[25]},
            "27":{"kind":"block","statements":[]},
            "28":{"kind":"if","condition":12,"then_block":26,"else_block":27},
            "29":{"kind":"block","statements":[28]},
            "30":{"kind":"i32","value":0},
            "31":{"kind":"function","name":"scan","params":[1,2],"body":29,"returns":"i32","result":30}
          }
        }"#,
    )
    .unwrap();
    for (lane, proved_in_bounds) in [(2, true), (3, false)] {
        graph.nodes.insert(
            crate::model::Id(17),
            crate::model::Node::Size { value: lane },
        );
        crate::check::CheckedGraph::new(&graph).unwrap();
        let mut ir = String::new();
        super::functions(
            &graph,
            graph.nodes.iter(),
            graph.nodes.iter(),
            &mut ir,
            None,
            Default::default(),
            None,
        );
        assert!(ir.contains("load i16, ptr %addr_20, align 1"));
        assert_eq!(ir.contains("label %absent_20"), !proved_in_bounds);
    }
}

#[test]
fn named_range_input_does_not_replace_closed_stdin() {
    let directory = tempfile::tempdir().unwrap();
    let source = directory.path().join("range.c");
    let binary = directory.path().join("range");
    fs::write(directory.path().join("input"), b"payload").unwrap();
    fs::write(
        &source,
        concat!(
            include_str!("../file_runtime.c"),
            r#"
#include <assert.h>

int main(void) {
    // Close stdin after the loader has started, including under user-mode translation.
    assert(close(STDIN_FILENO) == 0 || errno == EBADF);
    uint64_t extent;
    const int descriptor = mizume_range_open("input", &extent);
    assert(descriptor > STDERR_FILENO && extent == 7);
    int stdin_copy;
    assert(open_fold_input(NULL, 1, &stdin_copy) == io_error);
    struct bytes *range = mizume_bytes_range(NULL, descriptor, NULL, extent, 3, 4);
    assert(range->len == 4 && memcmp(range->data, "load", 4) == 0);
    mizume_bytes_drop(range);
    mizume_range_close(descriptor);
}
"#,
        ),
    )
    .unwrap();
    let compiled = clang_command()
        .args(["-std=c17", "-O2"])
        .arg(format!("-DMIZUME_BYTE_LIMIT={BYTE_LIMIT}"))
        .arg(&source)
        .arg("-o")
        .arg(&binary)
        .output()
        .unwrap();
    assert!(
        compiled.status.success(),
        "{}",
        String::from_utf8_lossy(&compiled.stderr)
    );
    assert!(
        Command::new(binary)
            .current_dir(directory.path())
            .status()
            .unwrap()
            .success()
    );
}

#[test]
fn owned_array_reuses_its_allocation_and_releases_it_on_return() {
    let graph: Graph = serde_json::from_str(
        r#"{
          "format":1,"revision":1,"next_id":28,"entry":27,"nodes":{
            "1":{"kind":"parameter","name":"repeats","ty":"i32"},
            "2":{"kind":"i32","value":0},
            "3":{"kind":"let","name":"i","ty":"i32","value":2},
            "4":{"kind":"i32","value":0},
            "5":{"kind":"let","name":"total","ty":"i32","value":4},
            "6":{"kind":"read","binding":3},
            "7":{"kind":"read","binding":1},
            "8":{"kind":"binary","op":"less_than","left":6,"right":7},
            "9":{"kind":"i32","value":3},
            "10":{"kind":"array","name":"scratch","ty":"i32","elements":[9]},
            "11":{"kind":"read","binding":5},
            "12":{"kind":"i32","value":0},
            "13":{"kind":"load_element","array":10,"index":12},
            "14":{"kind":"binary","op":"add","left":11,"right":13},
            "15":{"kind":"set","binding":5,"value":14},
            "16":{"kind":"i32","value":0},
            "17":{"kind":"i32","value":99},
            "18":{"kind":"store_element","array":10,"index":16,"value":17},
            "19":{"kind":"read","binding":3},
            "20":{"kind":"i32","value":1},
            "21":{"kind":"binary","op":"add","left":19,"right":20},
            "22":{"kind":"set","binding":3,"value":21},
            "23":{"kind":"block","statements":[10,15,18,22]},
            "24":{"kind":"while","condition":8,"body":23},
            "25":{"kind":"block","statements":[3,5,24]},
            "26":{"kind":"read","binding":5},
            "27":{"kind":"function","name":"entry","params":[1],"body":25,"returns":"i32","result":26}
          }
        }"#,
    )
    .unwrap();
    let program = Buildable::new(&graph).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let ir = dir.path().join("program.ll");
    let ffi = dir.path().join("allocator.c");
    let binary = dir.path().join("program");
    fs::write(
        &ir,
        llvm(&program, None, None)
            .replace("@malloc(", "@mizume_test_malloc(")
            .replace("@free(", "@mizume_test_free("),
    )
    .unwrap();
    fs::write(
        &ffi,
        r#"
#include <stdint.h>
#include <stdlib.h>

static int allocated;
static int released;

void *mizume_test_malloc(size_t bytes) {
    if (getenv("MIZUME_TEST_OOM")) return NULL;
    if (bytes != sizeof(int32_t)) _Exit(68);
    ++allocated;
    return malloc(bytes);
}

void mizume_test_free(void *data) {
    if (data) ++released;
    free(data);
}

__attribute__((destructor)) static void check_allocations(void) {
    const char *expected = getenv("MIZUME_TEST_ALLOCATION_COUNT");
    if (!expected || allocated != atoi(expected) || released != allocated) _Exit(67);
}
"#,
    )
    .unwrap();
    let output = clang_command()
        .args(["-O2", "-Wno-override-module"])
        .arg(&ir)
        .arg(&ffi)
        .arg("-o")
        .arg(&binary)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );

    for (repeats, count, status) in [("0", "0", 0), ("3", "1", 9), ("3", "0", 67)] {
        assert_eq!(
            Command::new(&binary)
                .arg(repeats)
                .env_remove("MIZUME_TEST_OOM")
                .env("MIZUME_TEST_ALLOCATION_COUNT", count)
                .status()
                .unwrap()
                .code(),
            Some(status)
        );
    }
    assert_eq!(
        Command::new(&binary)
            .arg("3")
            .env("MIZUME_TEST_OOM", "1")
            .env("MIZUME_TEST_ALLOCATION_COUNT", "0")
            .status()
            .unwrap()
            .code(),
        Some(66)
    );
}

#[test]
fn file_runtime_releases_descriptors_on_success_and_failure() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("tracked.c");
    let binary = dir.path().join("tracked");
    fs::write(
        &source,
        concat!(
            r#"
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int descriptors;
static int fail_write;
static int interrupt_write;
static int fail_after_short_write;
static int write_calls;
static int fail_read;
static int interrupt_read;
static int short_read;
static int short_write;
static int fail_close;
static int fail_seek;
static int underreport_size;
static int read_calls;
static int expected_reads = -1;

static int track_open(const char *path, int flags) {
    int fd = open(path, flags);
    if (fd >= 0) ++descriptors;
    return fd;
}
static int track_temporary(char *path) {
    int fd = mkstemp(path);
    if (fd >= 0) ++descriptors;
    return fd;
}
static int track_close(int fd) {
    --descriptors;
    int status = close(fd);
    return fail_close ? -1 : status;
}
static ssize_t track_write(int fd, const void *data, size_t count) {
    ++write_calls;
    if (fail_write || (fail_after_short_write && write_calls > 1)) {
        errno = EIO;
        return -1;
    }
    if (interrupt_write && write_calls == 1) {
        errno = EINTR;
        return -1;
    }
    if (short_write && count > 2) count = 2;
    return write(fd, data, count);
}
static int track_stat(int fd, struct stat *info) {
    int status = fstat(fd, info);
    if (status == 0 && underreport_size) info->st_size = 0;
    return status;
}
static ssize_t track_read(int fd, void *data, size_t count) {
    ++read_calls;
    if (fail_read) {
        errno = EIO;
        return -1;
    }
    if (interrupt_read && read_calls == 1) {
        errno = EINTR;
        return -1;
    }
    if (short_read && count > 2) count = 2;
    if (underreport_size) assert(count == 3);
    ssize_t result = read(fd, data, count);
    if (underreport_size) assert(result == 3 && lseek(fd, 0, SEEK_CUR) == 3);
    return result;
}
static _Noreturn void track_exit(int status) {
    assert(descriptors == 0);
    assert(expected_reads < 0 || read_calls == expected_reads);
    _Exit(status);
}

static off_t track_seek(int fd, off_t position, int where) {
    if (fail_seek) {
        errno = EIO;
        return -1;
    }
    return lseek(fd, position, where);
}

#define open track_open
#define mkstemp track_temporary
#define close track_close
#define write track_write
#define fstat track_stat
#define read track_read
#define lseek track_seek
#define _Exit track_exit
"#,
            include_str!("../file_runtime.c"),
            r#"

static int32_t copy_and_count(void *context, const unsigned char *input, size_t size,
                              unsigned char *output, size_t *written) {
    size_t *count = context;
    assert(*count + size <= 8);
    assert(memcmp(input, &"contents"[*count], size) == 0);
    *count += size;
    memcpy(output, input, size);
    *written = size;
    return 0;
}

static int32_t tally(void *state, const unsigned char *bytes, size_t length, int32_t complete) {
    (void)bytes;
    (void)complete;
    *(size_t *)state += length;
    return 0;
}

static int32_t finalize_header(void *state, unsigned char *prefix, unsigned char *suffix,
                               unsigned char *ending, size_t *length) {
    assert(*(size_t *)state == 8);
    assert(prefix[0] == 'x');
    prefix[0] = 'W';
    assert(suffix[0] == '.');
    suffix[0] = ':';
    ending[0] = '!';
    *length = 1;
    return 0;
}

int main(int argc, char **argv) {
    assert(argc == 2);
    if (strncmp(argv[1], "prefix_", 7) == 0) {
        size_t count = 0;
        unsigned char initial[] = "xAVE";
        struct bytes prefix = {initial, 4, 4};
        unsigned char terminator[] = ".";
        const struct bytes suffix = {terminator, 1, 1};
        const char *destination = "output";
        const struct block_copy_plan plan = {
            .finish = finalize_header, .max_output = 14, .prefix_patch_bytes = 1, .suffix_patch_bytes = 1, .end_capacity = 1
        };
        fail_seek = strcmp(argv[1], "prefix_seek_failure") == 0;
        mizume_output_begin(destination, 0);
        int status = mizume_file_blocks("input", NULL, &count, tally, 4, 2, 0, 0,
                                        destination, &plan, NULL, &prefix, &suffix);
        assert(descriptors == 0 && count == 8 && memcmp(initial, "xAVE", 4) == 0 && terminator[0] == '.');
        if (strcmp(argv[1], "prefix_late_rejection") == 0) {
            assert(status == 0);
            status = 65;
        }
        mizume_output_finish(status);
        return status;
    }
    if (strcmp(argv[1], "validated_transform") == 0) {
        size_t count = 0;
        struct transform_plan plan = {copy_and_count, NULL, 8, 1, 0};
        assert(mizume_file_transform("input", NULL, &count, 4, "output", &plan, 0) == 0);
        assert(count == 8 && descriptors == 0 && read_calls == 3);
        return 0;
    }
    fail_read = strcmp(argv[1], "read_failure") == 0;
    interrupt_read = strcmp(argv[1], "interrupted_read") == 0;
    short_read = strcmp(argv[1], "short_read") == 0;
    underreport_size = strcmp(argv[1], "size_underreported") == 0;
    if (underreport_size || strcmp(argv[1], "oversize") == 0) {
        expected_reads = underreport_size ? 1 : 0;
        struct read_budget budget = {2, UINT64_MAX, NULL};
        mizume_bytes_drop(mizume_bytes_new(NULL, "input", &budget));
        return 1;
    }
    struct bytes *buffer = NULL;
    for (int i = 0; i != 1024; ++i) {
        buffer = mizume_bytes_new(buffer, "input", NULL);
        assert(descriptors == 0);
    }
    fail_write = strcmp(argv[1], "write_failure") == 0;
    interrupt_write = strcmp(argv[1], "interrupted_write") == 0;
    fail_after_short_write = strcmp(argv[1], "short_write_then_failure") == 0;
    short_write = fail_after_short_write || strcmp(argv[1], "short_write") == 0;
    fail_close = strcmp(argv[1], "close_failure") == 0;
    mizume_bytes_save(buffer, "output");
    assert(descriptors == 0);
    mizume_bytes_drop(buffer);
    return 0;
}
"#,
        ),
    )
    .unwrap();
    let compilation = clang_command()
        .args(["-std=c17", "-Wall", "-Wextra", "-Werror"])
        .arg(format!("-DMIZUME_BYTE_LIMIT={}", crate::model::BYTE_LIMIT))
        .arg(&source)
        .arg("-o")
        .arg(&binary)
        .output()
        .unwrap();
    assert!(
        compilation.status.success(),
        "{}",
        String::from_utf8_lossy(&compilation.stderr)
    );
    for (phase, expected) in [
        ("success", 0),
        ("validated_transform", 0),
        ("prefix_patched", 0),
        ("prefix_seek_failure", 74),
        ("prefix_late_rejection", 65),
        ("interrupted_read", 0),
        ("short_read", 0),
        ("read_failure", 74),
        ("oversize", 65),
        ("size_underreported", 65),
        ("write_failure", 74),
        ("short_write", 0),
        ("interrupted_write", 0),
        ("short_write_then_failure", 74),
        ("close_failure", 74),
    ] {
        for existing in [false, true] {
            let run = tempfile::tempdir_in(dir.path()).unwrap();
            let destination = run.path().join("output");
            fs::write(run.path().join("input"), b"contents").unwrap();
            if existing {
                fs::write(&destination, b"prior result").unwrap();
            }
            assert_eq!(
                Command::new(&binary)
                    .arg(phase)
                    .current_dir(run.path())
                    .status()
                    .unwrap()
                    .code(),
                Some(expected),
                "{phase}, existing={existing}"
            );
            if expected == 0 {
                let wanted: &[u8] = if phase == "prefix_patched" {
                    b"WAVEcontents:!"
                } else {
                    b"contents"
                };
                assert_eq!(fs::read(&destination).unwrap(), wanted);
            } else if existing {
                assert_eq!(fs::read(&destination).unwrap(), b"prior result");
            }
            assert_eq!(fs::read(run.path().join("input")).unwrap(), b"contents");
            let entries = if expected == 0 || existing { 2 } else { 1 };
            assert_eq!(fs::read_dir(run.path()).unwrap().count(), entries);
        }
    }
}
