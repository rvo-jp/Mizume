fn main() {
    println!(
        "reader={}, optimizer={}",
        reader::export_tag(),
        env!("OPTIMIZER_TAG")
    );
}

#[test]
fn published_tag() {
    assert_eq!(reader::export_tag(), "stable");
}
