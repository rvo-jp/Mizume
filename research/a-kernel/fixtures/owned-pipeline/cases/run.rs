include!(env!("REPORT_DECLARATIONS"));
include!(env!("REPORT_ASSEMBLY"));

fn main() {
    let report = assemble_report(Job {
        raw: RawRows(vec![1, 2, 3]),
        index: Index(2),
        style: Style('R'),
    });
    println!("{}", report.0);
}

#[cfg(drop_job)]
impl Drop for Job {
    fn drop(&mut self) {}
}
