mod closed_report;

use sha2::{Digest, Sha256};
use std::{fmt::Write, ops::Range};

#[derive(Debug, PartialEq, Eq)]
pub(super) struct Challenge {
    pub(super) offset: usize,
    pub(super) approve_all: String,
    pub(super) basis: &'static str,
}

pub(super) struct Scope {
    binding: Sha256,
    basis: &'static str,
}

impl Scope {
    pub(super) fn new(source: &str, policy: &str, declaration: &Range<usize>) -> Self {
        let (domain, basis, policy) = match closed_report::provider(source, policy) {
            Some(provider) => (
                b"row-limit/approve-all/closed-report/v1".as_slice(),
                "closed report",
                provider,
            ),
            None => (
                b"row-limit/approve-all/v1".as_slice(),
                "exact source snapshot",
                policy,
            ),
        };
        let mut snapshot = Sha256::new();
        snapshot.update(domain);
        for file in [source, policy] {
            snapshot.update((file.len() as u64).to_be_bytes());
            snapshot.update(file.as_bytes());
        }
        add_range(&mut snapshot, declaration);
        Self {
            binding: snapshot,
            basis,
        }
    }

    pub(super) fn challenge(&self, site: &Range<usize>) -> Challenge {
        let mut binding = self.binding.clone();
        add_range(&mut binding, site);
        Challenge {
            offset: site.start,
            approve_all: hex(&binding.finalize()),
            basis: self.basis,
        }
    }
}

fn hex(bytes: &[u8]) -> String {
    let mut encoded = String::with_capacity(bytes.len() * 2);
    for byte in bytes {
        write!(encoded, "{byte:02x}").unwrap();
    }
    encoded
}

fn add_range(binding: &mut Sha256, range: &Range<usize>) {
    binding.update((range.start as u64).to_be_bytes());
    binding.update((range.end as u64).to_be_bytes());
}
