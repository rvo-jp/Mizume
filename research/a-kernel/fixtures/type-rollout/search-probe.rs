mod handoff;

fn main() {
    // An incompatible handoff is a valid probe result. A failed build or
    // process is reported separately by Cargo.
    match handoff::verify(writer::emit, reader::accept) {
        Ok(()) => println!("compatible"),
        Err((input, Some(output))) => println!("incompatible {input} {output}"),
        Err((input, None)) => println!("incompatible {input} none"),
    }
}
