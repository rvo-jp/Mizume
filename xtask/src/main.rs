mod check;

use anyhow::Result;
use std::env;

fn main() -> Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    match args.as_slice() {
        [command] if command == "check" => check::run(),
        [help] if help == "--help" || help == "-h" => {
            println!(
                "Usage: cargo xtask check

Run the language tests and the optimized CLI/MCP smoke check."
            );
            Ok(())
        }
        _ => anyhow::bail!("usage: cargo xtask check"),
    }
}
