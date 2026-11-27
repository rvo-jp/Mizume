#[derive(Clone, Copy)]
struct State {
    counts: [u32; 2],
    quoted: bool,
}

const CAPPED: bool = false;
const LIMIT: u32 = 100;

fn update(mut state: State, byte: u8) -> State {
    if byte == 34 {
        state.quoted = !state.quoted;
    } else if byte == 10 {
        if !state.quoted {
            state.counts[0] = state.counts[0].wrapping_add(1);
        } else if !CAPPED || state.counts[1] != LIMIT {
            state.counts[1] = state.counts[1].wrapping_add(1);
        }
    }
    state
}

#[cfg(kani)]
const CHECKED_COUNTERS: usize = 2;

#[cfg(kani)]
#[kani::proof]
#[kani::unwind(3)]
fn compare_steps() {
    let prior = State {
        counts: kani::any(),
        quoted: kani::any(),
    };
    let byte: u8 = kani::any();
    let actual = update(prior, byte);
    let reset = update(
        State {
            counts: [0; 2],
            ..prior
        },
        byte,
    );
    let mut valid = actual.quoted == reset.quoted;
    for index in 0..CHECKED_COUNTERS {
        valid &= actual.counts[index] == prior.counts[index].wrapping_add(reset.counts[index]);
    }
    assert!(valid, "finite_join");
}

#[cfg(not(kani))]
fn store(words: &mut [u32], state: State) {
    words.copy_from_slice(&[state.counts[0], u32::from(state.quoted), state.counts[1]]);
}

#[cfg(not(kani))]
#[unsafe(no_mangle)]
unsafe extern "C" fn walk(raw: *mut u32, bytes: *const u8, count: usize) {
    // The driver provides a three-word state and a readable, open input window.
    let words = unsafe { std::slice::from_raw_parts_mut(raw, 3) };
    let bytes = unsafe { std::slice::from_raw_parts(bytes, count) };
    let mut state = State {
        counts: [words[0], words[2]],
        quoted: words[1] != 0,
    };
    for &byte in bytes {
        state = update(state, byte);
    }
    store(words, state);
}

#[cfg(not(kani))]
#[unsafe(no_mangle)]
unsafe extern "C" fn summarize(raw: *mut u32, bytes: *const u8, count: usize) {
    // Every worker receives a distinct six-word output.
    let words = unsafe { std::slice::from_raw_parts_mut(raw, 6) };
    let bytes = unsafe { std::slice::from_raw_parts(bytes, count) };
    let mut outside = State {
        counts: [0; 2],
        quoted: false,
    };
    let mut inside = State {
        counts: [0; 2],
        quoted: true,
    };
    for &byte in bytes {
        outside = update(outside, byte);
        inside = update(inside, byte);
    }
    let (outside_words, inside_words) = words.split_at_mut(3);
    store(outside_words, outside);
    store(inside_words, inside);
}
