use mizume_sqlx_replay::observe;
use std::{env, path::Path};

fn main() -> sqlx::Result<()> {
    let args: Vec<_> = env::args().collect();
    let (version, events) = observe(Path::new(&args[1]), &args[2], &args[3])?;
    println!("{version} {}", events.join(" "));
    Ok(())
}
