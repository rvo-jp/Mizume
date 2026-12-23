use std::{path::Path, process::ExitCode};

use abi_stable::library::{LibraryError, RootModule};
use report_api::{ReportInput, ReportModuleRef};

fn main() -> ExitCode {
    let mut args = std::env::args_os().skip(1);
    let file = args.next().expect("expected plugin filename");
    let plugin = match ReportModuleRef::load_from_file(Path::new(&file)) {
        Ok(plugin) => plugin,
        Err(LibraryError::AbiInstability(error)) => {
            eprintln!("ABI rejected\n{error}");
            return ExitCode::from(2);
        }
        Err(error) => {
            eprintln!("{error}");
            return ExitCode::FAILURE;
        }
    };
    if args.next().is_some_and(|arg| arg == "--all-inputs") {
        for rows in 0..=u8::MAX {
            println!("{rows}:{}", plugin.count(ReportInput::new(rows)));
        }
        return ExitCode::SUCCESS;
    }
    let input = ReportInput::new(255);
    println!("count={}", plugin.count(input));
    #[cfg(any(feature = "details", feature = "reserved-slot"))]
    match plugin.details(input) {
        Some(value) => println!("details={value}"),
        None => println!("details=unavailable"),
    }
    ExitCode::SUCCESS
}
