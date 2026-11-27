//! Use the mature library through the same bounded file runtime as the experiment.

use std::{
    env,
    ffi::{CString, c_char, c_void},
    os::unix::ffi::OsStrExt,
    ptr,
};

#[repr(C)]
struct ReadBudget {
    per_read: u64,
    remaining: u64,
    shared_remaining: *mut u64,
}

unsafe extern "C" {
    fn crc32c_extend(state: u32, data: *const u8, count: usize) -> u32;
    fn mizume_file_fold(
        path: *const c_char,
        budget: *mut ReadBudget,
        state: *mut c_void,
        update: unsafe extern "C" fn(*mut c_void, *const u8, usize),
        capacity: u32,
        schedule: *const c_void,
    );
    fn mizume_bytes_new(
        previous: *mut c_void,
        path: *const c_char,
        budget: *mut ReadBudget,
    ) -> *mut c_void;
    fn mizume_bytes_append_i32(buffer: *mut c_void, value: i32);
    fn mizume_bytes_save(buffer: *const c_void, path: *const c_char);
    fn mizume_bytes_drop(buffer: *mut c_void);
}

unsafe extern "C" fn update(state: *mut c_void, data: *const u8, count: usize) {
    // The driver passes the live checksum and lends a readable chunk for this call.
    let checksum = unsafe { &mut *state.cast::<u32>() };
    *checksum = unsafe { crc32c_extend(*checksum, data, count) };
}

fn main() {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let [input, output] = args.as_slice() else {
        std::process::exit(64);
    };
    let paths = [input, output].map(|path| CString::new(path.as_bytes()).expect("OS argument"));
    let mut budget = ReadBudget {
        per_read: u64::MAX,
        remaining: u64::MAX,
        shared_remaining: ptr::null_mut(),
    };
    let mut state = 0u32;
    let capacity = env!("INPUT_BUFFER_BYTES")
        .parse()
        .expect("valid buffer capacity");
    // The file runtime owns the temporary output and finishes all work synchronously.
    unsafe {
        mizume_file_fold(
            paths[0].as_ptr(),
            &mut budget,
            ptr::from_mut(&mut state).cast(),
            update,
            capacity,
            ptr::null(),
        );
        let result = mizume_bytes_new(ptr::null_mut(), ptr::null(), ptr::null_mut());
        mizume_bytes_append_i32(result, state as i32);
        mizume_bytes_save(result, paths[1].as_ptr());
        mizume_bytes_drop(result);
    }
}
