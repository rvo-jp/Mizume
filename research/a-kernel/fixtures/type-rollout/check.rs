use std::process::ExitCode;

mod handoff;

use handoff::{Accept, Emit};

include!("channels.rs");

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
        if let Err((input, output)) = handoff::verify(emit, accept) {
            eprintln!("{sender} -> {reader}: input {input}, output {output:?}");
            return ExitCode::FAILURE;
        }
    }
    println!(
        "Verified all {} handoffs on 256 inputs each.",
        CHANNELS.len()
    );
    ExitCode::SUCCESS
}
