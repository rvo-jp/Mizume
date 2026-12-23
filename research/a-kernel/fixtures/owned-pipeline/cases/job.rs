pub struct Job {
    raw: RawRows,
    index: Index,
    style: Style,
}

pub struct RawRows(Vec<u8>);
pub struct Index(u8);
pub struct Style(char);
pub struct Layout(char, u8);
pub struct Rows(Vec<u8>);
pub struct Manifest(usize);
pub struct Report(String);
pub struct Unused(pub u16);

fn layout(style: Style, index: Index) -> Layout {
    Layout(style.0, index.0)
}

fn rows(raw: RawRows, index: &Index) -> Rows {
    Rows(
        raw.0
            .into_iter()
            .map(|row| row.saturating_add(index.0))
            .collect(),
    )
}

/// The count comes from the input before the row transformation.
fn manifest(job: &Job) -> Manifest {
    Manifest(job.raw.0.len())
}

fn finish(layout: Layout, rows: Rows, manifest: Manifest) -> Report {
    let details = format!("{}:{}:{:?}:{}", layout.0, layout.1, rows.0, manifest.0);
    Report(details)
}

pub fn unused(index: Index) -> Unused {
    Unused(u16::from(index.0))
}
