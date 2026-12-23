use report_model::ReportId;
use std::fmt::Display;

fn print_report(value: impl Display) -> String {
    value.to_string()
}

fn main() {
    for value in u8::MIN..=u8::MAX {
        let label = print_report(ReportId::new(value).unwrap());
        assert_eq!(label, report_codec::render(value));
        println!("{label}");
    }
}
