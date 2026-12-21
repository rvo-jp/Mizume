use sha2::{Digest, Sha256};
use std::{fmt::Write, ops::Range};

#[derive(Debug, PartialEq, Eq)]
pub(super) struct Challenge {
    pub(super) offset: usize,
    pub(super) approve_all: String,
}

pub(super) struct Scope(Sha256);

impl Scope {
    pub(super) fn new(source: &str, policy: &str, declaration: &Range<usize>) -> Self {
        let mut snapshot = Sha256::new();
        snapshot.update(b"row-limit/approve-all/v1");
        for file in [source, policy] {
            snapshot.update((file.len() as u64).to_be_bytes());
            snapshot.update(file.as_bytes());
        }
        add_range(&mut snapshot, declaration);
        Self(snapshot)
    }

    pub(super) fn challenge(&self, site: &Range<usize>) -> Challenge {
        let mut binding = self.0.clone();
        add_range(&mut binding, site);
        let mut approve_all = String::with_capacity(64);
        for byte in binding.finalize() {
            write!(approve_all, "{byte:02x}").unwrap();
        }
        Challenge {
            offset: site.start,
            approve_all,
        }
    }
}

fn add_range(binding: &mut Sha256, range: &Range<usize>) {
    binding.update((range.start as u64).to_be_bytes());
    binding.update((range.end as u64).to_be_bytes());
}
