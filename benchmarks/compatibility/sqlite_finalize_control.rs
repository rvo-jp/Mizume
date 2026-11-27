use std::{ffi::c_int, ptr::NonNull};

#[repr(C)]
struct RawStatement {
    _opaque: [u8; 0],
}

unsafe extern "C" {
    fn fixture_statement(mode: c_int) -> *mut RawStatement;
    fn fixture_maybe_unlock(mode: c_int) -> c_int;
    fn fixture_complete() -> c_int;
    fn sqlite3_step(statement: *mut RawStatement) -> c_int;
    fn sqlite3_finalize(statement: *mut RawStatement) -> c_int;
}

struct Statement(Option<NonNull<RawStatement>>);

impl Statement {
    fn finish(mut self) -> c_int {
        unsafe { sqlite3_finalize(self.0.take().expect("statement owned").as_ptr()) }
    }
}

impl Drop for Statement {
    fn drop(&mut self) {
        if let Some(handle) = self.0.take() {
            unsafe { sqlite3_finalize(handle.as_ptr()) };
        }
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn statement_result(mode: c_int) -> c_int {
    let mut result = -77;
    if let Some(raw) = NonNull::new(unsafe { fixture_statement(mode) }) {
        let statement = Statement(Some(raw));
        result = unsafe { sqlite3_step(raw.as_ptr()) };
        let unlock = unsafe { fixture_maybe_unlock(mode) };
        let finish = statement.finish();
        if result == 100 {
            result = if unlock != 0 { unlock } else { finish };
        }
    }
    let cleanup = unsafe { fixture_complete() };
    if result == 0 { cleanup } else { result }
}
