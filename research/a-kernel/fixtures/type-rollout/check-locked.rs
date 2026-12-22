use std::process::ExitCode;

fn main() -> ExitCode {
    let first = writer::emit(0).expect("the fixture writer accepts zero");
    let identity = if first.is::<legacy::ReportId>() {
        "legacy"
    } else {
        assert!(first.is::<canonical::ReportId>());
        "canonical"
    };
    for input in u8::MIN..=u8::MAX {
        let result = writer::emit(input).as_deref().and_then(preview::accept);
        if result != Some(input) {
            eprintln!("{identity} writer: input {input}, output {result:?}");
            return ExitCode::FAILURE;
        }
    }
    println!("{identity} writer: 256 verified");
    ExitCode::SUCCESS
}
