use std::{
    ffi::{c_int, c_void},
    ptr::NonNull,
};

// This file is generated from the same installed header used by the C++ control.
include!("parameters.rs");

unsafe extern "C" {
    fn trial_decoder(mode: c_int) -> *mut c_void;
    fn trial_destroy(handle: *mut c_void);
    fn tj3DecompressHeader(handle: *mut c_void, data: *const u8, length: usize) -> c_int;
    fn tj3Get(handle: *mut c_void, parameter: c_int) -> c_int;
}

struct Decoder(NonNull<c_void>);

impl Drop for Decoder {
    fn drop(&mut self) {
        unsafe { trial_destroy(self.0.as_ptr()) };
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn image_dimension(data: *const u8, length: usize, axis: i32) -> i32 {
    let Some(decoder) = NonNull::new(unsafe { trial_decoder(TJINIT_DECOMPRESS) }).map(Decoder)
    else {
        return -1;
    };
    let handle = decoder.0.as_ptr();
    if unsafe { tj3DecompressHeader(handle, data, length) } != 0 {
        return -1;
    }
    let parameter = match axis {
        0 => TJPARAM_JPEGWIDTH,
        1 => TJPARAM_JPEGHEIGHT,
        _ => return -1,
    };
    unsafe { tj3Get(handle, parameter) }
}
