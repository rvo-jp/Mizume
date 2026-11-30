//! A streaming Rust control for the binary-STL validation contract.
use file_projection_rust::{StlProblem, open_input, paths, report_stl_result, scan_stl};
use std::io;
use std::path::Path;
use std::process::ExitCode;

const HELP: &str = "Usage: stl-check INPUT\n       stl-check - < model.stl\n";

fn check(path: &Path) -> Result<u64, StlProblem> {
    if path.as_os_str() == "-" {
        scan_stl(io::stdin().lock())
    } else {
        scan_stl(open_input(path).map_err(StlProblem::File)?)
    }
}

fn main() -> ExitCode {
    let [path] = match paths(HELP) {
        Ok(paths) => paths,
        Err(status) => return status.into(),
    };
    report_stl_result(check(&path), true)
}
