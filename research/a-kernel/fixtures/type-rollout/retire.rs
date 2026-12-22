use std::{collections::BTreeMap, env, error::Error, fs, process::ExitCode};

#[derive(Clone, Copy)]
enum Outcome {
    Pass,
    Incompatible,
}

fn run() -> Result<bool, Box<dyn Error>> {
    let arguments: Vec<_> = env::args().skip(1).collect();
    let [file, admitted @ ..] = arguments.as_slice() else {
        return Err("expected a receipt file and admitted assemblies".into());
    };
    if admitted.is_empty() {
        return Err("the admitted assembly set must be explicit".into());
    }

    let contents = fs::read_to_string(file)?;
    let mut receipts = BTreeMap::new();
    for line in contents.lines() {
        let (assembly, outcome) = line
            .split_once('\t')
            .ok_or("expected an assembly and its outcome")?;
        let outcome = match outcome {
            "pass" => Outcome::Pass,
            "incompatible" => Outcome::Incompatible,
            _ => return Err("unknown observation outcome".into()),
        };
        if receipts.insert(assembly, outcome).is_some() {
            return Err(format!("duplicate receipt for {assembly}").into());
        }
    }

    let mut ready = true;
    for assembly in admitted {
        match receipts.get(assembly.as_str()) {
            Some(Outcome::Pass) => {}
            Some(Outcome::Incompatible) => {
                ready = false;
                println!("incompatible: {assembly}");
            }
            None => {
                ready = false;
                println!("unverified: {assembly}");
            }
        }
    }
    if ready {
        println!("eligible for the admitted assemblies");
    }
    Ok(ready)
}

fn main() -> ExitCode {
    match run() {
        Ok(true) => ExitCode::SUCCESS,
        Ok(false) => ExitCode::FAILURE,
        Err(error) => {
            eprintln!("{error}");
            ExitCode::from(2)
        }
    }
}
