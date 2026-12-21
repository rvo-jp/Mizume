#[derive(Clone, Copy)]
pub enum RowLimit {
    AtMost(u32),
    All,
}

pub fn rows(limit: RowLimit) -> Vec<u32> {
    let rows = 1..=4;
    match limit {
        RowLimit::AtMost(maximum) => rows.take(maximum as usize).collect(),
        RowLimit::All => rows.collect(),
    }
}
