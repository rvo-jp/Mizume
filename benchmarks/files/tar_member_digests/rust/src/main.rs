use std::error::Error;
use std::fs::File;
use std::path::Path;

use tar_digests_rust::{check_tar, publish};

fn main() -> Result<(), Box<dyn Error>> {
    let positional: Vec<_> = std::env::args_os().skip(1).collect();
    let [input, output] = positional.as_slice() else {
        return Err("expected INPUT OUTPUT".into());
    };
    let manifest = check_tar(File::open(input)?)?;
    publish(Path::new(output), &manifest)
}
