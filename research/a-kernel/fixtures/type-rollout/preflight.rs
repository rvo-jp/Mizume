use std::process::ExitCode;

fn main() -> ExitCode {
    for input in u8::MIN..=u8::MAX {
        let old = legacy::ReportId::new(input).map(|id| id.value());
        let new = canonical::ReportId::new(input).map(|id| id.value());
        let converted = old.and_then(canonical::ReportId::new).map(|id| id.value());
        if old != new || old != converted {
            eprintln!("value {input}: legacy {old:?}, canonical {new:?}, conversion {converted:?}");
            return ExitCode::FAILURE;
        }
    }
    println!("Both models and the bridge agree on all 256 inputs.");
    ExitCode::SUCCESS
}
