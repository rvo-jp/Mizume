fn pack(state: bool, items: &[i32]) -> i32 {
    let mut encoded = ((state as i32) << 18) | ((items.len() as i32) << 16);
    for (index, &byte) in items.iter().enumerate() {
        encoded |= byte << (8 * index);
    }
    encoded
}

#[unsafe(no_mangle)]
pub extern "C" fn transition(mode: i32, state: i32, byte: i32) -> i32 {
    let pending = state == 1;
    if mode == 5 {
        return if matches!(byte, -1 | 13) {
            0
        } else {
            pack(false, &[byte])
        };
    }
    if mode == 4 {
        return match (pending, byte) {
            (false, -1) => 0,
            (true, -1) => pack(false, &[13]),
            (true, 10) => pack(false, &[10]),
            (true, 13) => pack(true, &[13]),
            (false, 13) => pack(true, &[]),
            (true, _) => pack(false, &[13, byte]),
            (false, _) => pack(false, &[byte]),
        };
    }
    if byte == -1 {
        return if pending && mode != 0 {
            pack(false, &[10])
        } else {
            0
        };
    }
    let accepted = (byte as u8).is_ascii_alphanumeric()
        || (matches!(mode, 2 | 3) && byte == 95)
        || (mode == 3 && byte == 91)
        || (mode == 6 && byte == 13);
    if accepted {
        if pending && mode != 0 {
            pack(false, &[10, byte])
        } else {
            pack(false, &[byte])
        }
    } else if !pending && mode == 0 {
        pack(true, &[10])
    } else {
        pack(true, &[])
    }
}
