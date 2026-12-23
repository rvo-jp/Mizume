use std::{env, process::ExitCode};

mod handoff;

use handoff::{Accept, Emit};

include!("channels.rs");

fn main() -> ExitCode {
    let mut args = env::args().skip(1);
    let preview_maximum = match args.next() {
        None => u8::MAX,
        Some(maximum) => match maximum.parse() {
            Ok(maximum) if args.next().is_none() => maximum,
            _ => {
                eprintln!("expected one optional maximum preview input");
                return ExitCode::FAILURE;
            }
        },
    };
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
        let observation = if reader == "preview" && preview_maximum != u8::MAX {
            handoff::verify_through(emit, accept, preview_maximum)
        } else {
            handoff::verify(emit, accept)
        };
        if let Err((input, output)) = observation {
            eprintln!("{sender} -> {reader}: input {input}, output {output:?}");
            return ExitCode::FAILURE;
        }
    }
    if preview_maximum == u8::MAX {
        println!(
            "Verified all {} handoffs on 256 inputs each.",
            CHANNELS.len()
        );
    } else {
        println!(
            "Verified all {} handoffs (preview through {preview_maximum}, archive through 255).",
            CHANNELS.len()
        );
    }
    ExitCode::SUCCESS
}
