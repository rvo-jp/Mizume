use report::{
    export, label,
    source::{ReadResult, take_reads},
};

fn retain_export(callback: fn(u8) -> ReadResult) -> fn(u8) -> ReadResult {
    callback
}

fn main() {
    let export_callback = retain_export(export);
    for key in u8::MIN..=u8::MAX {
        println!("{key}: {:?} {:?}", export_callback(key), take_reads());
    }
    assert_eq!(label(4), 5);
    assert_eq!(report::quick(0), Ok(1));
    assert_eq!(take_reads(), [0]);
    assert_eq!(report::unchecked_sample(0), Ok(1));
    assert_eq!(take_reads(), [0]);
}
