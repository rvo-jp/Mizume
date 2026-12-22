pub fn export_tag() -> &'static str {
    format::report_tag()
}

#[test]
fn published_tag() {
    assert_eq!(export_tag(), "stable");
}
