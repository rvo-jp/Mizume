//! Keep completed observations between queries on an unchanged Git comparison.
use super::prior::Row;
use crate::model::{Graph, Id, Node};
use crate::native::crc32;
use serde::Serialize;
use std::{cell::RefCell, collections::BTreeMap};

const MAX_OBSERVATIONS: usize = 4096;

#[derive(Default, Serialize)]
pub(super) struct ReusedExamples {
    pub(super) baseline: usize,
    pub(super) candidate: usize,
    #[serde(skip)]
    pub(super) shared_functions: usize,
    #[serde(skip)]
    pub(super) recorded_baseline: usize,
}

#[derive(Default)]
pub(super) struct Observations {
    stored: RefCell<Option<Stored>>,
}

struct Stored {
    eligible: bool,
    rows: BTreeMap<Id, Row>,
}

impl Observations {
    pub(super) fn replay<'a>(
        &self,
        graph: &Graph,
        reuse: bool,
        examples: &[(Id, &'a Node)],
        run: impl FnOnce(&[(Id, &'a Node)]) -> Vec<Row>,
    ) -> (Vec<Row>, usize) {
        let mut stored = self.stored.borrow_mut();
        if !reuse {
            stored.take();
            return (run(examples), 0);
        }
        let stored = stored.get_or_insert_with(|| Stored {
            eligible: !graph.has_native_imports()
                && !graph.uses_zip_line_inputs()
                && !crc32::may_select(graph),
            rows: BTreeMap::new(),
        });
        if !stored.eligible {
            return (run(examples), 0);
        }
        let mut rows = Vec::with_capacity(examples.len());
        let mut remaining = Vec::new();
        for &example @ (id, _) in examples {
            if let Some(known) = stored.rows.get(&id) {
                rows.push(known.clone());
            } else {
                remaining.push(example);
            }
        }
        let reused = rows.len();
        if !remaining.is_empty() {
            let observed = run(&remaining);
            let capacity = MAX_OBSERVATIONS - stored.rows.len();
            stored.rows.extend(
                observed
                    .iter()
                    .filter(|row| row.completed())
                    .take(capacity)
                    .map(|row| (row.id, row.clone())),
            );
            rows.extend(observed);
        }
        rows.sort_by_key(|row| row.id);
        (rows, reused)
    }
}
