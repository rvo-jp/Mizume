use std::{ffi::c_int, ptr::NonNull};

#[repr(C)]
struct RawConnection {
    _opaque: [u8; 0],
}

unsafe extern "C" {
    fn fixture_connection(mode: c_int) -> *mut RawConnection;
    fn fixture_try_close(connection: *mut RawConnection) -> c_int;
    fn fixture_defer_close(connection: *mut RawConnection) -> c_int;
    fn fixture_settle(connection: *mut RawConnection, mode: c_int) -> c_int;
    fn fixture_close_trace() -> c_int;
}

struct Connection(Option<NonNull<RawConnection>>);

impl Drop for Connection {
    fn drop(&mut self) {
        if let Some(connection) = self.0.take() {
            unsafe { fixture_defer_close(connection.as_ptr()) };
        }
    }
}

fn close_with(mode: c_int, retry: bool) -> c_int {
    let mut status = -77;
    if let Some(raw) = NonNull::new(unsafe { fixture_connection(mode) }) {
        let mut connection = Connection(Some(raw));
        status = unsafe { fixture_try_close(raw.as_ptr()) };
        if status == 5 && retry {
            unsafe { fixture_settle(raw.as_ptr(), mode) };
            status = unsafe { fixture_try_close(raw.as_ptr()) };
        }
        if status != 5 {
            connection.0 = None;
        }
    }
    status * 1000 + unsafe { fixture_close_trace() }
}

#[unsafe(no_mangle)]
pub extern "C" fn close_result(mode: c_int) -> c_int {
    close_with(mode, true)
}

#[unsafe(no_mangle)]
pub extern "C" fn defer_result(mode: c_int) -> c_int {
    close_with(mode, false)
}
