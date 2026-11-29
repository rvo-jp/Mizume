// Independent, shared-implementation control for the public ASCII subset.
use std::{
    env,
    fs::{self, File},
    io::{Read, Write},
    path::Path,
    process::exit,
};

const CAP: usize = 16_384;

#[derive(Clone, Copy)]
struct Step {
    pending_cr: bool,
    counts: [u8; 3],
    #[cfg(terminal_report)]
    terminal: u8,
    bytes: [u8; 2],
    len: usize,
}

fn step(pending_cr: bool, input: u8) -> Step {
    #[cfg(classifier_fault)]
    let input = if input == b'q' { b'\r' } else { input };
    match (pending_cr, input) {
        (true, b'\n') => Step {
            pending_cr: false,
            counts: [1, 0, 0],
            #[cfg(terminal_report)]
            terminal: 1,
            bytes: [b'\n', 0],
            len: 1,
        },
        (false, b'\n') => Step {
            pending_cr: false,
            counts: [0, 1, 0],
            #[cfg(terminal_report)]
            terminal: 2,
            bytes: [b'\n', 0],
            len: 1,
        },
        (previous, b'\r') => Step {
            pending_cr: true,
            counts: [0, 0, u8::from(previous)],
            #[cfg(terminal_report)]
            terminal: 0,
            bytes: [b'\r', 0],
            len: usize::from(previous),
        },
        (previous, current) => Step {
            pending_cr: false,
            counts: [0, 0, u8::from(previous)],
            #[cfg(terminal_report)]
            terminal: 0,
            bytes: if previous {
                [b'\r', current]
            } else {
                [current, 0]
            },
            len: 1 + usize::from(previous),
        },
    }
}

fn end(pending_cr: bool) -> [u8; 3] {
    [0, 0, u8::from(pending_cr)]
}

fn report(input: &[u8], detailed: bool) -> Vec<u8> {
    let mut pending_cr = false;
    let mut counts = [0_usize; 3];
    #[cfg(terminal_report)]
    let mut terminal = 0;
    let mut add = |delta: [u8; 3]| {
        for (counter, bump) in counts.iter_mut().zip(delta) {
            *counter += usize::from(bump);
        }
    };
    for &byte in input {
        let next = step(pending_cr, byte);
        pending_cr = next.pending_cr;
        add(next.counts);
        #[cfg(terminal_report)]
        {
            terminal = next.terminal;
        }
    }
    add(end(pending_cr));
    let output = format!("{}\n{}\n{}\n", counts[0], counts[1], counts[2]);
    #[cfg(terminal_report)]
    let output = if detailed {
        format!("{output}{}\n", if pending_cr { 3 } else { terminal })
    } else {
        output
    };
    #[cfg(not(terminal_report))]
    assert!(
        !detailed,
        "the old executable only exposes its original report"
    );
    output.into_bytes()
}

fn rewrite(input: &[u8]) -> Vec<u8> {
    let mut pending_cr = false;
    let mut output = Vec::with_capacity(input.len());
    for &byte in input {
        let next = step(pending_cr, byte);
        pending_cr = next.pending_cr;
        output.extend_from_slice(&next.bytes[..next.len]);
    }
    output.extend(std::iter::repeat_n(b'\r', usize::from(pending_cr)));
    output
}

fn read(path: &Path) -> Result<Vec<u8>, i32> {
    if !fs::metadata(path).map_err(|_| 74)?.is_file() {
        return Err(74);
    }
    let file = File::open(path).map_err(|_| 74)?;
    let mut bytes = Vec::new();
    file.take((CAP + 1) as u64)
        .read_to_end(&mut bytes)
        .map_err(|_| 74)?;
    if bytes.len() > CAP {
        Err(65)
    } else {
        Ok(bytes)
    }
}

fn publish(path: &Path, bytes: &[u8]) -> Result<(), i32> {
    let directory = path
        .parent()
        .filter(|path| !path.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let mut staged = tempfile::NamedTempFile::new_in(directory).map_err(|_| 74)?;
    staged.write_all(bytes).map_err(|_| 74)?;
    staged.persist(path).map_err(|_| 74)?;
    Ok(())
}

fn print_machine() {
    for pending in [false, true] {
        for byte in 0..=u8::MAX {
            let row = step(pending, byte);
            println!(
                "{} {byte} {} {} {} {}",
                u8::from(pending),
                u8::from(row.pending_cr),
                row.counts[0],
                row.counts[1],
                row.counts[2]
            );
        }
        let eof = end(pending);
        println!(
            "{} 256 0 {} {} {}",
            u8::from(pending),
            eof[0],
            eof[1],
            eof[2]
        );
    }
}

fn run() -> Result<(), i32> {
    let args: Vec<_> = env::args_os().collect();
    let command = Path::new(&args[0])
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or(64)?;
    if command == "line-probe" {
        print_machine();
        return Ok(());
    }
    let [_, input, output] = args.as_slice() else {
        return Err(64);
    };
    let input = read(Path::new(input))?;
    let result = match command {
        "line-info" => report(&input, false),
        #[cfg(terminal_report)]
        "line-info-last" => report(&input, true),
        "line-rewrite" => {
            if input.contains(&0) {
                return Ok(());
            }
            rewrite(&input)
        }
        #[cfg(strict_command)]
        "line-rewrite-strict" => {
            if input.contains(&0) {
                return Err(1);
            }
            rewrite(&input)
        }
        _ => return Err(64),
    };
    publish(Path::new(output), &result)
}

fn main() {
    exit(run().err().unwrap_or(0))
}
