use sha2::{Digest, Sha256};

/// The caller supplies live memory of the declared lengths. The output range
/// may overlap the input because the hash is finished before writing.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn mizume_sha256_buffer(
    input: *const u8,
    input_len: usize,
    output: *mut u8,
    output_len: usize,
) -> i32 {
    if output_len < 32 || input_len > (1 << 30) {
        return 65;
    }
    let digest = if input_len == 0 {
        Sha256::digest([])
    } else {
        let source = unsafe { std::slice::from_raw_parts(input, input_len) };
        Sha256::digest(source)
    };
    unsafe { std::ptr::copy_nonoverlapping(digest.as_ptr(), output, 32) };
    0
}
