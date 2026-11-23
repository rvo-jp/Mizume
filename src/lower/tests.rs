use super::llvm;
use crate::{check::Buildable, model::Graph};
use std::{fs, process::Command};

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
        llvm(&program)
            .replace("@malloc(", "@coctra_test_malloc(")
            .replace("@free(", "@coctra_test_free("),
    )
    .unwrap();
    fs::write(
        &ffi,
        r#"
#include <stdint.h>
#include <stdlib.h>

static int allocated;
static int released;

void *coctra_test_malloc(size_t bytes) {
    if (getenv("COCTRA_TEST_OOM")) return NULL;
    if (bytes != sizeof(int32_t)) _Exit(68);
    ++allocated;
    return malloc(bytes);
}

void coctra_test_free(void *data) {
    if (data) ++released;
    free(data);
}

__attribute__((destructor)) static void check_allocations(void) {
    const char *expected = getenv("COCTRA_TEST_ALLOCATION_COUNT");
    if (!expected || allocated != atoi(expected) || released != allocated) _Exit(67);
}
"#,
    )
    .unwrap();
    let output = Command::new("clang")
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
                .env_remove("COCTRA_TEST_OOM")
                .env("COCTRA_TEST_ALLOCATION_COUNT", count)
                .status()
                .unwrap()
                .code(),
            Some(status)
        );
    }
    assert_eq!(
        Command::new(&binary)
            .arg("3")
            .env("COCTRA_TEST_OOM", "1")
            .env("COCTRA_TEST_ALLOCATION_COUNT", "0")
            .status()
            .unwrap()
            .code(),
        Some(66)
    );
}
