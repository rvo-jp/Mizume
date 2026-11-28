use super::{
    proof_receipt,
    shape::{Boundary, ValueShape, field_symbol},
    smt::arguments,
};
use crate::{
    diagnostic::Execution,
    model::{Input, Literal, ReturnValue, Type},
    native::process,
};
use std::{
    env,
    fs::{self, File},
    io::Read,
    path::{Path, PathBuf},
};

const MAX_REPLY: u64 = 16 * 1024;

pub(super) struct Counterexample {
    pub(super) inputs: Vec<Input>,
    pub(super) outputs: Vec<ReturnValue>,
}

#[derive(Clone, Copy)]
pub(super) enum Strategy {
    Equality,
    BitBlast,
    Postcondition,
}

#[derive(Clone, Copy)]
pub(super) enum Budget {
    Verification,
    FoldPlanning,
}

pub(super) fn solve(
    mut query: String,
    signature: &Boundary,
    outputs: &[(&str, &ValueShape)],
    strategy: Strategy,
    budget: Budget,
) -> Result<Option<Counterexample>, &'static str> {
    let executable = solver()?;
    // Verification can reuse a proven formula across strategies. Optional fold
    // planning still uses its own bounded strategy to choose the native plan.
    let obligation = match budget {
        Budget::Verification => proof_receipt::request_obligation(&query),
        Budget::FoldPlanning => None,
    };
    // Equivalent expressions benefit from arithmetic normalization.
    query.push_str(match strategy {
        Strategy::Equality => {
            "(check-sat-using (then (using-params simplify :bv_sort_ac true) smt))\n"
        }
        // A decision tree for a lookup is cheap to flatten into a Boolean
        // circuit. Arithmetic SMT search can repeatedly split on those paths.
        Strategy::BitBlast => {
            "(check-sat-using (then simplify propagate-values solve-eqs bit-blast sat))\n"
        }
        // A guarded equality can share most of its arithmetic across the two branches.
        // Try preserving that structure briefly, then use the dedicated QF_BV tactic
        // for predicates that benefit from Boolean propagation.
        Strategy::Postcondition => concat!(
            "(check-sat-using (then (using-params simplify :bv_sort_ac true) ",
            "(or-else (try-for smt 200) qfbv)))\n",
        ),
    });
    let (reused, record) = proof_receipt::lookup(&query);
    if reused {
        return Ok(None);
    }
    if record.is_none() && obligation.is_some_and(|(_, proved)| proved) {
        return Ok(None);
    }
    let args = arguments(signature);
    let requested = args
        .iter()
        .map(String::as_str)
        .zip(&signature.params)
        .chain(outputs.iter().copied())
        .flat_map(|(name, shape)| shape.scalars(name))
        .map(|(symbol, _)| symbol)
        .collect::<Vec<_>>()
        .join(" ");
    let model_line = if requested.is_empty() {
        None
    } else {
        let line = query.lines().count() + 1;
        query.push_str(&format!("(get-value ({requested}))\n"));
        Some(line)
    };
    let directory = tempfile::tempdir().map_err(|_| "solver_workspace_unavailable")?;
    let (exit, output) = run(&executable, directory.path(), &query, budget)?;
    match answer_status(exit, &output, model_line)? {
        "unsat" => {
            if let Some(key) = record {
                proof_receipt::discharged(key);
            }
            if let Some((key, _)) = obligation {
                proof_receipt::remember_request_proof(key);
            }
            Ok(None)
        }
        "unknown" | "timeout" => Err("solver_unknown"),
        "sat" if model_line.is_none() => Ok(Some(
            decode(&mut "".split_ascii_whitespace(), &args, signature, outputs)
                .expect("an empty model only has empty records"),
        )),
        "sat" => parse(&output, &args, signature, outputs)
            .map(Some)
            .ok_or("unexpected_solver_model"),
        _ => unreachable!("validated solver status"),
    }
}

fn answer_status(exit: i32, output: &str, model_line: Option<usize>) -> Result<&str, &'static str> {
    let output = output.trim();
    let mut lines = output.lines();
    let status = lines.next().unwrap_or_default();
    if exit == 0 {
        return match status {
            "sat" if model_line.is_some() || output == status => Ok(status),
            "unsat" | "unknown" | "timeout" if output == status => Ok(status),
            _ => Err("unexpected_solver_answer"),
        };
    }
    // Z3 reports a command error for get-value after unsat or unknown.
    // Accept only that error at the line appended to this query.
    if exit == 1
        && matches!(status, "unsat" | "unknown" | "timeout")
        && let (Some(expected), Some(message)) = (model_line, lines.next())
        && lines.next().is_none()
        && let Some(location) = message
            .strip_prefix("(error \"line ")
            .and_then(|message| message.strip_suffix(": model is not available\")"))
        && let Some((line, column)) = location.split_once(" column ")
        && line.parse::<usize>().ok() == Some(expected)
        && column.parse::<usize>().is_ok_and(|column| column > 0)
    {
        return Ok(status);
    }
    Err("solver_execution_failed")
}

fn solver() -> Result<PathBuf, &'static str> {
    match env::var_os("MIZUME_Z3") {
        None => Ok(PathBuf::from("z3")),
        Some(path) if Path::new(&path).is_absolute() => Ok(PathBuf::from(path)),
        Some(_) => Err("solver_path_not_absolute"),
    }
}

fn run(
    executable: &Path,
    work: &Path,
    query: &str,
    budget: Budget,
) -> Result<(i32, String), &'static str> {
    // Optional fold plans affect the published bytes. Prefer a fixed amount
    // of solver work so scheduling stalls do not choose a different plan
    // while the shared process deadline still permits both proofs to finish.
    let limit = match budget {
        Budget::Verification => "-t:1000",
        Budget::FoldPlanning => "rlimit=10000000",
    };
    let source = work.join("compare.smt2");
    let output = work.join("answer.txt");
    fs::write(&source, query).map_err(|_| "solver_workspace_unavailable")?;
    let stdout = File::create(&output).map_err(|_| "solver_workspace_unavailable")?;
    let result = process::execute(
        executable,
        [
            "-smt2".to_owned(),
            limit.to_owned(),
            "compare.smt2".to_owned(),
        ],
        work,
        stdout.into(),
    )
    .map_err(|error| {
        if error.kind() == std::io::ErrorKind::NotFound {
            "solver_unavailable"
        } else {
            "solver_execution_failed"
        }
    })?;
    let code = match result {
        Execution::Exited {
            code: code @ (0 | 1),
        } => code,
        Execution::TimedOut => return Err("solver_timeout"),
        _ => return Err("solver_execution_failed"),
    };
    let mut answer = String::new();
    File::open(output)
        .and_then(|file| file.take(MAX_REPLY).read_to_string(&mut answer))
        .map_err(|_| "unexpected_solver_answer")?;
    if answer.len() as u64 >= MAX_REPLY {
        return Err("solver_answer_limit");
    }
    Ok((code, answer))
}

fn parse(
    output: &str,
    arguments: &[String],
    signature: &Boundary,
    outputs: &[(&str, &ValueShape)],
) -> Option<Counterexample> {
    let separated = output.replace('(', " ( ").replace(')', " ) ");
    let mut tokens = separated.split_ascii_whitespace();
    if tokens.next()? != "sat" || tokens.next()? != "(" {
        return None;
    }
    let counterexample = decode(&mut tokens, arguments, signature, outputs)?;
    (tokens.next()? == ")" && tokens.next().is_none()).then_some(counterexample)
}

fn decode(
    tokens: &mut std::str::SplitAsciiWhitespace<'_>,
    arguments: &[String],
    signature: &Boundary,
    outputs: &[(&str, &ValueShape)],
) -> Option<Counterexample> {
    let inputs = arguments
        .iter()
        .zip(&signature.params)
        .map(|(name, shape)| value(tokens, name, shape).map(Input::from))
        .collect::<Option<_>>()?;
    let outputs = outputs
        .iter()
        .map(|(name, shape)| value(tokens, name, shape))
        .collect::<Option<_>>()?;
    Some(Counterexample { inputs, outputs })
}

fn value(
    tokens: &mut std::str::SplitAsciiWhitespace<'_>,
    name: &str,
    shape: &ValueShape,
) -> Option<ReturnValue> {
    match shape {
        ValueShape::Scalar(ty) => entry(tokens, name, *ty).map(ReturnValue::from),
        ValueShape::Record { id, fields } => {
            let fields = fields
                .iter()
                .map(|(&field, &ty)| Some((field, entry(tokens, &field_symbol(name, field), ty)?)))
                .collect::<Option<_>>()?;
            Some(ReturnValue::Record {
                record: *id,
                fields,
            })
        }
    }
}

fn entry(tokens: &mut std::str::SplitAsciiWhitespace<'_>, name: &str, ty: Type) -> Option<Literal> {
    if tokens.next()? != "(" || tokens.next()? != name {
        return None;
    }
    let value = match ty {
        Type::Bool => match tokens.next()? {
            "true" => Literal::Boolean(true),
            "false" => Literal::Boolean(false),
            _ => return None,
        },
        Type::I32 | Type::Size => {
            if tokens.next()? != "(" || tokens.next()? != "_" {
                return None;
            }
            let bits = tokens.next()?.strip_prefix("bv")?;
            let width = tokens.next()?;
            if tokens.next()? != ")" {
                return None;
            }
            match (ty, width) {
                (Type::I32, "32") => Literal::Integer(bits.parse::<u32>().ok()? as i32),
                (Type::Size, "64") => Literal::Size {
                    size: bits.parse().ok()?,
                },
                _ => return None,
            }
        }
        _ => return None,
    };
    (tokens.next()? == ")").then_some(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn absent_models_only_allow_the_expected_command_error() {
        let missing = "(error \"line 32 column 24: model is not available\")";
        assert_eq!(
            answer_status(1, &format!("unsat\n{missing}\n"), Some(32)),
            Ok("unsat")
        );
        assert_eq!(
            answer_status(1, &format!("unknown\n{missing}\n"), Some(32)),
            Ok("unknown")
        );
        assert_eq!(answer_status(0, "unsat\n", None), Ok("unsat"));
        for (exit, answer, line) in [
            (1, format!("unsat\n{missing}\n"), Some(31)),
            (1, format!("unsat\n{missing}\n"), None),
            (0, format!("unsat\n{missing}\n"), Some(32)),
            (2, format!("unsat\n{missing}\n"), Some(32)),
            (1, format!("sat\n{missing}\n"), Some(32)),
            (1, format!("unsat\n{missing}\nerror\n"), Some(32)),
            (
                1,
                "unsat\n(error \"line 32 column 24: unknown constant\")".into(),
                Some(32),
            ),
            (0, "sat\nunexpected\n".into(), None),
        ] {
            assert!(answer_status(exit, &answer, line).is_err());
        }
    }

    #[test]
    fn counterexample_has_exact_types_and_outputs() {
        let signature = Boundary {
            params: [Type::I32, Type::Size, Type::Bool]
                .into_iter()
                .map(ValueShape::Scalar)
                .collect(),
            returns: ValueShape::Scalar(Type::Bool),
        };
        let names = arguments(&signature);
        let output = "sat\n((arg0 (_ bv4294967295 32))\n\
          (arg1 (_ bv18446744073709551615 64)) (arg2 true)\n\
          (output_before false) (output_after true))";
        let output_shapes = [
            ("output_before", &signature.returns),
            ("output_after", &signature.returns),
        ];
        let Some(Counterexample { inputs, outputs }) =
            parse(output, &names, &signature, &output_shapes)
        else {
            panic!("the solver model should decode");
        };
        assert_eq!(
            inputs,
            vec![
                Input::I32(-1),
                Input::Size { size: u64::MAX },
                Input::Bool(true)
            ]
        );
        assert_eq!(
            outputs,
            vec![
                Literal::Boolean(false).into(),
                Literal::Boolean(true).into()
            ]
        );
        for invalid in [
            output.replace("4294967295 32", "4294967296 32"),
            output.replace("4294967295 32", "4294967295 64"),
            format!("{output} unexpected"),
        ] {
            assert!(parse(&invalid, &names, &signature, &output_shapes).is_none());
        }
    }
}
