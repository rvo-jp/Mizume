use std::ptr::NonNull;

const ENCODER_POLICY: u8 = env!("MIZUME_BENCHMARK_JPEG_POLICY").as_bytes()[0] - b'0';

#[repr(C)]
struct Encoder {
    _opaque: [u8; 0],
}

unsafe extern "C" {
    fn image_encoder_open() -> *mut Encoder;
    fn image_encoder_close(encoder: *mut Encoder);
    fn image_encoder_step(
        encoder: *mut Encoder,
        step: i32,
        lossless: i32,
        width: i32,
        height: i32,
        rgb: *const u8,
        length: usize,
        output: *mut u8,
        capacity: usize,
    ) -> i32;
}

struct Owned(NonNull<Encoder>);

impl Drop for Owned {
    fn drop(&mut self) {
        unsafe { image_encoder_close(self.0.as_ptr()) };
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn encode_series(
    count: i32,
    first: i32,
    second: i32,
    third: i32,
    fourth: i32,
    width: i32,
    height: i32,
    rgb: *const u8,
    length: usize,
    output: *mut u8,
    capacity: usize,
) -> i32 {
    let modes = [first, second, third, fourth];
    if count < 0 || count as usize > modes.len() {
        return -9;
    }
    let count = count as usize;
    let mut cursor = 0;
    while cursor < count {
        let mut end = cursor + 1;
        while end < count
            && (ENCODER_POLICY == 0
                || modes[end] == modes[end - 1]
                || ENCODER_POLICY == 1 && modes[end] == 1)
        {
            end += 1;
        }
        let Some(encoder) = NonNull::new(unsafe { image_encoder_open() }).map(Owned) else {
            return -1;
        };
        while cursor < end {
            let status = unsafe {
                image_encoder_step(
                    encoder.0.as_ptr(),
                    cursor as i32,
                    modes[cursor],
                    width,
                    height,
                    rgb,
                    length,
                    output,
                    capacity,
                )
            };
            if status != 0 {
                return status;
            }
            cursor += 1;
        }
    }
    0
}
