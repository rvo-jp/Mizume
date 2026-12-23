use std::collections::{BTreeMap, BTreeSet};

trait Slots {
    fn capacity(&mut self) -> u8;
    fn free(&mut self) -> u8;
}

type Client = fn(&mut dyn Slots) -> Option<u8>;

fn occupied_for_closeout(slots: &mut dyn Slots) -> Option<u8> {
    let capacity = slots.capacity();
    if capacity == 0 {
        return Some(0);
    }
    capacity.checked_sub(slots.free())
}

fn free_for_picker(slots: &mut dyn Slots) -> Option<u8> {
    Some(slots.free())
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum Read {
    Capacity(u8),
    Free(u8),
}

#[derive(Clone, Copy, Eq, Ord, PartialEq, PartialOrd)]
struct Replies {
    capacity: u8,
    free: u8,
}

struct Probe {
    replies: Replies,
    reads: Vec<Read>,
}

impl Slots for Probe {
    fn capacity(&mut self) -> u8 {
        let value = self.replies.capacity;
        self.reads.push(Read::Capacity(value));
        value
    }

    fn free(&mut self) -> u8 {
        let value = self.replies.free;
        self.reads.push(Read::Free(value));
        value
    }
}

fn rejected_traces(client: Client) -> BTreeMap<Replies, Vec<Read>> {
    let mut rejected = BTreeMap::new();
    for capacity in 0..=u8::MAX {
        for free in 0..=u8::MAX {
            let mut probe = Probe {
                replies: Replies { capacity, free },
                reads: Vec::new(),
            };
            if client(&mut probe).is_none() {
                rejected.insert(probe.replies, probe.reads);
            }
        }
    }
    rejected
}

// In this provider model, the pair fixes replies for the duration of an invocation.
fn witness<'a>(
    rejected: &'a BTreeMap<Replies, Vec<Read>>,
    provider: &[Replies],
) -> Option<&'a [Read]> {
    provider
        .iter()
        .find_map(|replies| rejected.get(replies))
        .map(Vec::as_slice)
}

#[test]
fn changing_pairings_affects_only_the_client_that_needs_the_relation() {
    let small = Replies {
        capacity: 4,
        free: 3,
    };
    let large = Replies {
        capacity: 10,
        free: 6,
    };
    let old = [small, large];
    let mixed = [
        Replies {
            free: large.free,
            ..small
        },
        Replies {
            free: small.free,
            ..large
        },
    ];
    for field in [
        (|r: &Replies| r.capacity) as fn(&Replies) -> u8,
        |r: &Replies| r.free,
    ] {
        assert_eq!(
            old.iter().map(field).collect::<BTreeSet<_>>(),
            mixed.iter().map(field).collect::<BTreeSet<_>>()
        );
    }

    let mut combined = rejected_traces(occupied_for_closeout);
    let picker = rejected_traces(free_for_picker);
    combined.extend(picker.clone());
    assert_eq!(witness(&combined, &old), None);
    assert_eq!(witness(&picker, &mixed), None);
    assert_eq!(
        witness(&combined, &mixed),
        Some(&[Read::Capacity(4), Read::Free(6)][..])
    );
}

#[test]
fn demand_allows_an_unseen_pair_and_respects_the_early_return() {
    let rejected = rejected_traces(occupied_for_closeout);
    for capacity in 0..=u8::MAX {
        for free in 0..=u8::MAX {
            let pair = Replies { capacity, free };
            assert_eq!(
                witness(&rejected, &[pair]).is_some(),
                capacity != 0 && free > capacity
            );
        }
    }
    let mut probe = Probe {
        replies: Replies {
            capacity: 0,
            free: 6,
        },
        reads: Vec::new(),
    };
    assert_eq!(occupied_for_closeout(&mut probe), Some(0));
    assert_eq!(probe.reads, [Read::Capacity(0)]);

    let unseen_but_valid = [Replies {
        capacity: 10,
        free: 3,
    }];
    assert_eq!(witness(&rejected, &unseen_but_valid), None);
}
