fn main() {
    println!(
        "reader={}, optimizer={}",
        reader::export_tag(),
        optimizer::observer_tag()
    );
}

#[test]
fn published_tag() {
    assert_eq!(reader::export_tag(), "stable");
}
