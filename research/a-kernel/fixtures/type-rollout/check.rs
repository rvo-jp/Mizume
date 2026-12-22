use std::{any::Any, process::ExitCode};

include!("channels.rs");

type Emit = fn(u8) -> Option<Box<dyn Any>>;
type Accept = fn(&dyn Any) -> Option<u8>;

fn main() -> ExitCode {
    for &(sender, reader) in CHANNELS {
        let emit: Emit = match sender {
            "manual" => manual::emit,
            "schedule" => schedule::emit,
            name => panic!("unknown sender {name}"),
        };
        let accept: Accept = match reader {
            "archive" => archive::accept,
            "preview" => preview::accept,
            name => panic!("unknown reader {name}"),
        };
        for input in u8::MIN..=u8::MAX {
            let output = emit(input).as_deref().and_then(accept);
            if output != Some(input) {
                eprintln!("{sender} -> {reader}: input {input}, output {output:?}");
                return ExitCode::FAILURE;
            }
        }
    }
    println!(
        "Verified all {} handoffs on 256 inputs each.",
        CHANNELS.len()
    );
    ExitCode::SUCCESS
}
