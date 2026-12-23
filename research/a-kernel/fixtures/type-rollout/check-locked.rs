use std::process::ExitCode;

mod handoff;

fn main() -> ExitCode {
    let first = writer::emit(0).expect("the fixture writer accepts zero");
    let identity = if first.is::<legacy::ReportId>() {
        "legacy"
    } else {
        assert!(first.is::<canonical::ReportId>());
        "canonical"
    };
    if let Err((input, result)) = handoff::verify(writer::emit, preview::accept) {
        eprintln!("{identity} writer: input {input}, output {result:?}");
        return ExitCode::FAILURE;
    }
    println!("{identity} writer: 256 verified");
    ExitCode::SUCCESS
}
