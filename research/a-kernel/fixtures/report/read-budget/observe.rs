use report::{
    scheduled,
    source::{Charge, ReadFailure, ReadScope, take_reads},
};

fn main() {
    let mut scope = ReadScope::metered(1, Charge::Attempt);
    assert_eq!(scheduled(0, &mut scope), Err(ReadFailure::Exhausted));
    assert_eq!(take_reads(), [0]);

    let mut scope = ReadScope::metered(2, Charge::Attempt);
    assert_eq!(scheduled(0, &mut scope), Ok(7));
    assert_eq!(take_reads(), [0, 1]);

    let mut scope = ReadScope::metered(1, Charge::Attempt);
    assert_eq!(scheduled(2, &mut scope), Err(ReadFailure::Exhausted));
    assert_eq!(take_reads(), [2]);

    let mut scope = ReadScope::metered(1, Charge::Success);
    assert_eq!(scheduled(2, &mut scope), Ok(1));
    assert_eq!(take_reads(), [2, 0]);

    for key in u8::MIN..=u8::MAX {
        for limit in 0..=3 {
            for charge in [Charge::Attempt, Charge::Success] {
                let mut scope = ReadScope::metered(limit, charge);
                println!(
                    "{key} {limit}: {:?} {:?}",
                    scheduled(key, &mut scope),
                    take_reads()
                );
            }
        }
    }
}
