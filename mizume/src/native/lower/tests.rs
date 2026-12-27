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
        );
        assert!(
            ir.lines()
                .any(|line| line.contains(" = load i16, ptr ") && line.ends_with(", align 1"))
        );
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
        [
            crate::native::FILE_RUNTIME_SOURCE,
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
    struct bytes *range = mizume_bytes_range(NULL, descriptor, NULL, extent, 3, 4, 0);
    assert(range->len == 4 && memcmp(range->data, "load", 4) == 0);
    mizume_bytes_drop(range);
    mizume_range_close(descriptor);
}
"#,
        ]
        .concat(),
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
fn owned_arrays_reuse_disjoint_scopes_and_keep_live_storage() {
    let graph: Graph = serde_json::from_str(
        r#"{
          "format":1,"revision":1,"next_id":73,"entry":27,"nodes":{
            "1":{"kind":"parameter","name":"repeats","ty":"i32"},
            "2":{"kind":"i32","value":0},
            "3":{"kind":"let","name":"i","ty":"i32","value":2},
            "4":{"kind":"i32","value":0},
            "5":{"kind":"let","name":"total","ty":"i32","value":4},
            "6":{"kind":"read","binding":3},
            "7":{"kind":"read","binding":1},
            "8":{"kind":"binary","op":"less_than","left":6,"right":7},
            "9":{"kind":"i32","value":3},
            "10":{"kind":"array","name":"outer","ty":"i32","elements":[9],"repeat":2},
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
            "23":{"kind":"block","statements":[10,49,62,15,18,22]},
            "24":{"kind":"while","condition":8,"body":23},
            "25":{"kind":"block","statements":[3,5,72,24]},
            "26":{"kind":"read","binding":5},
            "27":{"kind":"function","name":"entry","params":[1],"body":25,"returns":"i32","result":26},
            "28":{"kind":"read","binding":3},
            "29":{"kind":"i32","value":0},
            "30":{"kind":"binary","op":"equal","left":28,"right":29},
            "31":{"kind":"i32","value":2},
            "32":{"kind":"read","binding":3},
            "33":{"kind":"i32","value":1},
            "34":{"kind":"binary","op":"equal","left":32,"right":33},
            "35":{"kind":"i32","value":4},
            "36":{"kind":"i32","value":1},
            "37":{"kind":"if_value","condition":34,"when_true":35,"when_false":36,"returns":"i32"},
            "38":{"kind":"if_value","condition":30,"when_true":31,"when_false":37,"returns":"i32"},
            "39":{"kind":"i32","value":4},
            "40":{"kind":"array","name":"first_inner","ty":"i32","elements":[39],"repeat":{"length":38,"max":4}},
            "41":{"kind":"read","binding":5},
            "42":{"kind":"i32","value":0},
            "43":{"kind":"load_element","array":40,"index":42},
            "44":{"kind":"binary","op":"add","left":41,"right":43},
            "45":{"kind":"set","binding":5,"value":44},
            "46":{"kind":"block","statements":[40,45]},
            "47":{"kind":"block","statements":[]},
            "48":{"kind":"bool","value":true},
            "49":{"kind":"if","condition":48,"then_block":46,"else_block":47},
            "50":{"kind":"i64","value":5},
            "51":{"kind":"array","name":"second_inner","ty":"i64","elements":[50]},
            "52":{"kind":"read","binding":5},
            "53":{"kind":"i32","value":0},
            "54":{"kind":"load_element","array":51,"index":53},
            "55":{"kind":"size_from_i64_bits","value":54},
            "56":{"kind":"size_low_i32","value":55},
            "57":{"kind":"binary","op":"add","left":52,"right":56},
            "58":{"kind":"set","binding":5,"value":57},
            "59":{"kind":"block","statements":[51,58]},
            "60":{"kind":"block","statements":[]},
            "61":{"kind":"bool","value":true},
            "62":{"kind":"if","condition":61,"then_block":59,"else_block":60},
            "63":{"kind":"record_type","name":"empty","fields":[]},
            "64":{"kind":"record_value","record":63,"fields":[]},
            "65":{"kind":"read","binding":1},
            "66":{"kind":"array","name":"zero_sized","ty":{"record":63},"elements":[64],
                "repeat":{"length":65,"max":4}},
            "67":{"kind":"i32","value":0},
            "68":{"kind":"read","binding":1},
            "69":{"kind":"binary","op":"less_than","left":67,"right":68},
            "70":{"kind":"block","statements":[66]},
            "71":{"kind":"block","statements":[]},
            "72":{"kind":"if","condition":69,"then_block":70,"else_block":71}
          }
        }"#,
    )
    .unwrap();
    let program = Buildable::new(&graph).unwrap();
    let dir = tempfile::tempdir().unwrap();
    let ir = dir.path().join("program.ll");
    let ffi = dir.path().join("allocator.c");
    let binary = dir.path().join("program");
    let (module, _) = llvm(&program, None, None, None, None, false);
    fs::write(
        &ir,
        module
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
    // A one-byte slot is reused at 8 bytes. The second slot later grows from 8 to 16.
    const size_t sizes[] = {1, 8, 8, 16};
    if (allocated >= 4 || bytes != sizes[allocated] || allocated - released >= 2) _Exit(68);
    const char *fail_at = getenv("MIZUME_TEST_OOM_AT");
    if (fail_at && allocated + 1 == atoi(fail_at)) return NULL;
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

    for (repeats, count, status) in [("0", "0", 0), ("3", "4", 36), ("3", "0", 67)] {
        assert_eq!(
            Command::new(&binary)
                .arg(repeats)
                .env_remove("MIZUME_TEST_OOM_AT")
                .env("MIZUME_TEST_ALLOCATION_COUNT", count)
                .status()
                .unwrap()
                .code(),
            Some(status)
        );
    }
    for attempt in ["1", "4"] {
        assert_eq!(
            Command::new(&binary)
                .arg("3")
                .env("MIZUME_TEST_OOM_AT", attempt)
                .status()
                .unwrap()
                .code(),
            Some(66)
        );
    }
}

#[test]
fn file_runtime_releases_descriptors_on_success_and_failure() {
    let dir = tempfile::tempdir().unwrap();
    let source = dir.path().join("tracked.c");
    let binary = dir.path().join("tracked");
    fs::write(
        &source,
        [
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
static int fail_truncate;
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
static int track_truncate(int fd, off_t length) {
    if (fail_truncate) {
        errno = EIO;
        return -1;
    }
    return ftruncate(fd, length);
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

#define open track_open
#define mkstemp track_temporary
#define close track_close
#define write track_write
#define fstat track_stat
#define ftruncate track_truncate
#define read track_read
#define _Exit track_exit
"#,
            crate::native::FILE_RUNTIME_SOURCE,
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

static int32_t sum_bytes(void *context, const unsigned char *input, size_t size) {
    uint32_t *sum = context;
    for (size_t i = 0; i < size; ++i) *sum += input[i];
    return 0;
}

static int32_t reject_append(void *context, unsigned char *output, size_t *written) {
    (void)context;
    (void)output;
    (void)written;
    return bad_data;
}

static void check_failed_append(void) {
    for (int rollback_fails = 0; rollback_fails < 2; ++rollback_fails) {
        char path[] = "spool.XXXXXX";
        const int fd = track_temporary(path);
        assert(fd >= 0 && unlink(path) == 0);
        FILE *spool = fdopen(dup(fd), "rb");
        assert(spool != NULL);
        struct scoped_artifact owner = {.output = {.fd = fd, .spool = spool}, .max_bytes = 16};
        mizume_artifact_append(&owner, (const unsigned char *)"H", 1);
        const struct fold_destination destination = {.artifact = &owner, .max_output = 8};
        const struct transform_plan plan = {
            .transform = copy_and_count, .bytes_per_step = 1,
            .finish = rollback_fails ? reject_append : NULL,
        };
        size_t count = 0;
        write_calls = 0;
        short_write = fail_after_short_write = !rollback_fails;
        fail_truncate = rollback_fails;
        assert(mizume_file_transform("input", NULL, NULL, &count, 4, &destination, &plan, 0)
            == (rollback_fails ? bad_data : io_error));
        struct stat info;
        assert(fstat(fd, &info) == 0 && info.st_size == (rollback_fails ? 9 : 1));
        write_calls = 0;
        short_write = fail_after_short_write = fail_truncate = 0;
        mizume_artifact_append(&owner, (const unsigned char *)"R", 1);
        uint64_t length = 0;
        int32_t status = 0;
        const int reader = mizume_artifact_finish(&owner, &length, &status);
        if (rollback_fails) {
            assert(status == io_error && reader < 0 && write_calls == 0);
        } else {
            char bytes[2];
            assert(status == 0 && length == 2 && pread(reader, bytes, 2, 0) == 2);
            assert(memcmp(bytes, "HR", 2) == 0);
        }
        assert(fclose(spool) == 0 && descriptors == 0);
    }
}

static void check_range_reader(void) {
    const int fd = track_open("input", O_RDONLY);
    assert(fd >= 0 && lseek(fd, 4, SEEK_SET) == 4);
    struct bytes *section = mizume_bytes_range(NULL, fd, NULL, 2, 1, 1, 2);
    assert(section->len == 1 && section->data[0] == 't');
    mizume_bytes_drop(section);
    struct fold_input_range range = {.fd = fd, .extent = 8, .offset = 1, .length = 3};
    uint64_t remaining = 6;
    struct read_budget budget = {.per_read = 3, .remaining = &remaining};
    for (int i = 0; i < 2; ++i) {
        uint32_t sum = 0;
        assert(mizume_file_fold_status(NULL, &budget, &range, &sum, sum_bytes, 2, NULL) == 0);
        assert(sum == 'o' + 'n' + 't' && remaining == (size_t)(3 - 3 * i));
    }
    uint32_t sum = 0;
    range.offset = 8;
    range.length = 0;
    assert(mizume_file_fold_status(NULL, &budget, &range, &sum, sum_bytes, 2, NULL) == 0);
    range.offset = 9;
    assert(mizume_file_fold_status(NULL, &budget, &range, &sum, sum_bytes, 2, NULL) == bad_data);
    range.offset = 0;
    range.extent = byte_limit + 1;
    range.length = range.extent;
    struct read_budget ceiling = {.per_read = byte_limit};
    assert(mizume_file_fold_status(NULL, &ceiling, &range, &sum, sum_bytes, 2, NULL) == bad_data);
    range.offset = 5;
    range.extent = 8;
    range.length = 3;
    assert(truncate("input", 7) == 0);
    remaining = 6;
    budget.per_read = 6;
    assert(mizume_file_fold_status(NULL, &budget, &range, &sum, sum_bytes, 2, NULL) == io_error);
    assert(remaining == 4 && lseek(fd, 0, SEEK_CUR) == 4 && descriptors == 1);
    assert(track_close(fd) == 0);
    const int restore = track_open("input", O_WRONLY);
    assert(restore >= 0 && pwrite(restore, "s", 1, 7) == 1 && track_close(restore) == 0);
}

int main(int argc, char **argv) {
    assert(argc == 2);
    const int range_reader = strcmp(argv[1], "range_reader") == 0;
    const int failed_append = strcmp(argv[1], "failed_append") == 0;
    if (range_reader) check_range_reader();
    if (failed_append) {
        check_failed_append();
        read_calls = 0;
    }
    if (range_reader || failed_append || strcmp(argv[1], "validated_transform") == 0) {
        size_t count = 0;
        const struct fold_destination destination = {.path = "output", .max_output = 8};
        const struct transform_plan plan = {
            .transform = copy_and_count, .bytes_per_step = 1,
        };
        assert(mizume_file_transform("input", NULL, NULL, &count, 4, &destination, &plan, 0) == 0);
        assert(count == 8 && descriptors == 0 && read_calls == 3);
        return 0;
    }
    fail_read = strcmp(argv[1], "read_failure") == 0;
    interrupt_read = strcmp(argv[1], "interrupted_read") == 0;
    short_read = strcmp(argv[1], "short_read") == 0;
    underreport_size = strcmp(argv[1], "size_underreported") == 0;
    if (underreport_size || strcmp(argv[1], "oversize") == 0) {
        expected_reads = underreport_size ? 1 : 0;
        struct read_budget budget = {.per_read = 2};
        mizume_bytes_drop(mizume_bytes_new(NULL, "input", &budget, NULL));
        return 1;
    }
    struct bytes *buffer = NULL;
    for (int i = 0; i != 1024; ++i) {
        buffer = mizume_bytes_new(buffer, "input", NULL, NULL);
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
        ]
        .concat(),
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
        ("range_reader", 0),
        ("failed_append", 0),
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
                assert_eq!(fs::read(&destination).unwrap(), b"contents");
            } else if existing {
                assert_eq!(fs::read(&destination).unwrap(), b"prior result");
            }
            assert_eq!(fs::read(run.path().join("input")).unwrap(), b"contents");
            let entries = if expected == 0 || existing { 2 } else { 1 };
            assert_eq!(fs::read_dir(run.path()).unwrap().count(), entries);
        }
    }
}
