//! Reuse exact SMT obligations from a proof run approved by the host.
use crate::digest::sha256_hex;
use crate::{
    digest::read_sha256,
    kernel::{Outcome, failure},
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    cell::RefCell,
    collections::BTreeSet,
    env,
    fs::File,
    io::{self, Read},
    path::Path,
};

const MAX_OBLIGATIONS: usize = 16_384;
const MAX_RECEIPT_BYTES: u64 = 2 * 1024 * 1024;
const MAX_REQUEST_PROOFS: usize = 256;
type RequestKeys = BTreeSet<[u8; 32]>;

thread_local! {
    static PROOFS: RefCell<Option<Run>> = const { RefCell::new(None) };
    static REQUEST_PROOFS: RefCell<Option<RequestKeys>> = const { RefCell::new(None) };
}

pub(crate) struct RequestScope(Option<RequestKeys>);

impl Drop for RequestScope {
    fn drop(&mut self) {
        REQUEST_PROOFS.with(|slot| slot.replace(self.0.take()));
    }
}

pub(crate) fn request_scope() -> RequestScope {
    RequestScope(REQUEST_PROOFS.with(|slot| slot.replace(Some(BTreeSet::new()))))
}

pub(super) fn request_obligation(query: &str) -> Option<([u8; 32], bool)> {
    REQUEST_PROOFS.with(|slot| {
        let state = slot.borrow();
        let proofs = state.as_ref()?;
        let key = Sha256::digest(query.as_bytes()).into();
        Some((key, proofs.contains(&key)))
    })
}

pub(super) fn remember_request_proof(key: [u8; 32]) {
    REQUEST_PROOFS.with(|slot| {
        let mut state = slot.borrow_mut();
        if let Some(proofs) = state.as_mut()
            && proofs.len() < MAX_REQUEST_PROOFS
        {
            proofs.insert(key);
        }
    });
}

struct Run {
    receipt: Receipt,
    approved_sha256: Option<String>,
    hits: usize,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Receipt {
    format: u32,
    processor_sha256: String,
    solver_sha256: String,
    discharged: BTreeSet<String>,
}

pub(crate) fn load() -> Outcome<()> {
    let (path, pinned) = match (
        env::var_os("MIZUME_APPROVED_PROOF_RECEIPT"),
        env::var_os("MIZUME_APPROVED_PROOF_RECEIPT_SHA256"),
    ) {
        (None, None) => return Ok(()),
        (Some(path), Some(pinned)) => (path, pinned),
        _ => {
            return Err(invalid(
                "configure both the proof receipt file and its approved SHA-256",
            ));
        }
    };
    let path = Path::new(&path);
    if !path.is_absolute() {
        return Err(invalid(
            "select an absolute path to the approved proof receipt",
        ));
    }
    let mut bytes = Vec::new();
    regular_file(path)?
        .take(MAX_RECEIPT_BYTES + 1)
        .read_to_end(&mut bytes)
        .map_err(io_error)?;
    let approved_sha256 = digest(&bytes);
    if bytes.len() as u64 > MAX_RECEIPT_BYTES || pinned != approved_sha256.as_str() {
        return Err(invalid(
            "the receipt must fit in 2 MiB and match its approved SHA-256",
        ));
    }
    let receipt: Receipt =
        serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))?;
    let (processor, solver) = toolchain()?;
    if receipt.format != 1
        || receipt.processor_sha256 != processor
        || receipt.solver_sha256 != solver
        || receipt.discharged.len() > MAX_OBLIGATIONS
        || receipt
            .discharged
            .iter()
            .any(|key| key.len() != 64 || key.bytes().any(|byte| !byte.is_ascii_hexdigit()))
    {
        return Err(invalid(
            "the receipt must use format 1 and the same Mizume and solver binaries",
        ));
    }
    PROOFS.with(|slot| {
        *slot.borrow_mut() = Some(Run {
            receipt,
            approved_sha256: Some(approved_sha256),
            hits: 0,
        });
    });
    Ok(())
}

pub(crate) fn record(check: impl FnOnce() -> Outcome<()>) -> Outcome<Receipt> {
    let (processor_sha256, solver_sha256) = toolchain()?;
    PROOFS.with(|slot| {
        *slot.borrow_mut() = Some(Run {
            receipt: Receipt {
                format: 1,
                processor_sha256,
                solver_sha256,
                discharged: BTreeSet::new(),
            },
            approved_sha256: None,
            hits: 0,
        });
    });
    let result = check();
    let run = PROOFS.with(|slot| slot.borrow_mut().take().expect("active proof capture"));
    result?;
    Ok(run.receipt)
}

pub(crate) fn is_active() -> bool {
    PROOFS.with(|slot| slot.borrow().is_some())
}

pub(crate) fn hits() -> usize {
    PROOFS.with(|slot| slot.borrow().as_ref().map_or(0, |run| run.hits))
}

pub(crate) fn approval() -> Option<String> {
    PROOFS.with(|slot| slot.borrow().as_ref()?.approved_sha256.clone())
}

pub(super) fn lookup(query: &str) -> (bool, Option<String>) {
    PROOFS.with(|slot| {
        let mut state = slot.borrow_mut();
        let Some(run) = state.as_mut() else {
            return (false, None);
        };
        let key = digest(query.as_bytes());
        if run.approved_sha256.is_none() {
            return (false, Some(key));
        }
        let reused = run.receipt.discharged.contains(&key);
        run.hits = run.hits.saturating_add(usize::from(reused));
        (reused, None)
    })
}

pub(super) fn discharged(key: String) {
    PROOFS.with(|slot| {
        let mut state = slot.borrow_mut();
        let run = state.as_mut().expect("active proof capture");
        if run.receipt.discharged.len() < MAX_OBLIGATIONS {
            run.receipt.discharged.insert(key);
        }
    });
}

fn toolchain() -> Outcome<(String, String)> {
    let processor = env::current_exe().map_err(io_error)?;
    let solver = env::var_os("MIZUME_Z3")
        .filter(|path| Path::new(path).is_absolute())
        .ok_or_else(|| invalid("set MIZUME_Z3 to the absolute path of the approved solver"))?;
    Ok((file_digest(&processor)?, file_digest(Path::new(&solver))?))
}

fn regular_file(path: &Path) -> Outcome<File> {
    if !path.metadata().map_err(io_error)?.is_file() {
        return Err(invalid("select a regular file"));
    }
    File::open(path).map_err(io_error)
}

fn file_digest(path: &Path) -> Outcome<String> {
    read_sha256(regular_file(path)?).map_err(io_error)
}

fn digest(bytes: &[u8]) -> String {
    sha256_hex(bytes)
}

fn io_error(error: io::Error) -> crate::kernel::Failure {
    invalid(error.to_string())
}

fn invalid(message: impl Into<String>) -> crate::kernel::Failure {
    failure("invalid_proof_receipt", None, message)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn request_proofs_do_not_escape_their_request() {
        assert!(request_obligation("first").is_none());
        {
            let _request = request_scope();
            let (key, false) = request_obligation("first").unwrap() else {
                panic!("the request reused another request's proof");
            };
            remember_request_proof(key);
            assert_eq!(request_obligation("first"), Some((key, true)));
            assert!(matches!(request_obligation("changed"), Some((_, false))));
            {
                let _nested = request_scope();
                assert_eq!(request_obligation("first"), Some((key, false)));
            }
            assert_eq!(request_obligation("first"), Some((key, true)));
        }
        assert!(request_obligation("first").is_none());
    }
}
