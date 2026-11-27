#[derive(Clone, Copy)]
struct State {
    count: u32,
    quoted: bool,
}

const COUNTER_DEPENDENT: bool = false;
const EXCEPTION_COUNT: u32 = 1_374_245;
const EXCEPTION_BYTE: u8 = 83;

fn update(mut state: State, byte: u8) -> State {
    if byte == 34 {
        state.quoted = !state.quoted;
    } else if byte == 10 && !state.quoted {
        state.count = state.count.wrapping_add(1);
    }
    if COUNTER_DEPENDENT && state.count == EXCEPTION_COUNT && byte == EXCEPTION_BYTE {
        state.quoted = true;
    }
    state
}

#[cfg(kani)]
#[kani::proof]
fn compare_steps() {
    let prior = State {
        count: kani::any(),
        quoted: kani::any(),
    };
    let byte: u8 = kani::any();
    let actual = update(prior, byte);
    let reset = update(State { count: 0, ..prior }, byte);
    assert!(
        actual.quoted == reset.quoted && actual.count == prior.count.wrapping_add(reset.count),
        "finite_join"
    );
}

#[cfg(not(kani))]
#[unsafe(no_mangle)]
unsafe extern "C" fn walk(raw: *mut u32, bytes: *const u8, count: usize) {
    // The driver supplies a two-word state and lends the initialized input slice.
    let words = unsafe { std::slice::from_raw_parts_mut(raw, 2) };
    let bytes = unsafe { std::slice::from_raw_parts(bytes, count) };
    let mut state = State {
        count: words[0],
        quoted: words[1] != 0,
    };
    for &byte in bytes {
        state = update(state, byte);
    }
    words.copy_from_slice(&[state.count, u32::from(state.quoted)]);
}

#[cfg(not(kani))]
#[unsafe(no_mangle)]
unsafe extern "C" fn summarize(raw: *mut u32, bytes: *const u8, count: usize) {
    // Each worker has its own four-word output and a shared read-only input slice.
    let words = unsafe { std::slice::from_raw_parts_mut(raw, 4) };
    let bytes = unsafe { std::slice::from_raw_parts(bytes, count) };
    let mut outside = State {
        count: 0,
        quoted: false,
    };
    let mut inside = State {
        count: 0,
        quoted: true,
    };
    for &byte in bytes {
        outside = update(outside, byte);
        inside = update(inside, byte);
    }
    words.copy_from_slice(&[
        outside.count,
        u32::from(outside.quoted),
        inside.count,
        u32::from(inside.quoted),
    ]);
}
