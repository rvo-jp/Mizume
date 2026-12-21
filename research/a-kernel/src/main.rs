mod approval;

use approval::{Challenge, Scope};
use serde_json::Value;
use std::{env, fs, ops::Range, path::Path, process::Command};

const SOME: &str = "::core::option::Option::Some(";
const NONE: &str = "::core::option::Option::None";
const DECLARATION: &str = "pub fn rows(limit: RowLimit) -> Vec<u32> {";

#[derive(Debug, PartialEq, Eq)]
struct Edit {
    range: Range<usize>,
    replacement: String,
}

#[derive(Debug, PartialEq, Eq)]
enum Plan {
    Verified(String),
    Pending(Vec<Challenge>),
    StaleApproval,
    Unsupported,
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let mut args = env::args().skip(1);
    let directory = args
        .next()
        .ok_or("usage: rust-row-limit-pilot DIRECTORY [APPROVE_ALL_CHALLENGE]")?;
    let approve_all = args.next();
    if args.next().is_some() {
        return Err("too many arguments".into());
    }
    let directory = Path::new(&directory);
    let source = fs::read_to_string(directory.join("main.rs"))?;
    let policy = fs::read_to_string(directory.join("policy.rs"))?;
    match plan(&source, &policy, approve_all.as_deref())? {
        Plan::Verified(candidate) => print!("{candidate}"),
        Plan::Pending(challenges) => {
            for challenge in challenges {
                eprintln!(
                    "byte {}: to choose all rows, supply {} ({})",
                    challenge.offset, challenge.approve_all, challenge.basis
                );
            }
            return Err("choose a limit for the unresolved arguments".into());
        }
        Plan::StaleApproval => return Err("approval does not match a current argument".into()),
        Plan::Unsupported => {
            return Err("the compiler reported a change outside this migration rule".into());
        }
    }
    Ok(())
}

fn plan(
    source: &str,
    policy: &str,
    approve_all: Option<&str>,
) -> Result<Plan, Box<dyn std::error::Error>> {
    let mut declarations = policy.match_indices(DECLARATION);
    let Some((offset, _)) = declarations.next() else {
        return Ok(Plan::Unsupported);
    };
    if declarations.next().is_some() {
        return Ok(Plan::Unsupported);
    }
    let approved_declaration = offset + "pub fn ".len()..offset + "pub fn rows".len();
    let scope = Scope::new(source, policy, &approved_declaration);

    let work = tempfile::tempdir()?;
    fs::write(work.path().join("policy.rs"), policy)?;
    let (passed, errors) = check(work.path(), source)?;
    if passed {
        return Ok(if approve_all.is_none() {
            Plan::Verified(source.to_owned())
        } else {
            Plan::StaleApproval
        });
    }

    let mut edits = Vec::new();
    let mut pending = Vec::new();
    let mut used_approval = false;
    if errors.is_empty() {
        return Ok(Plan::Unsupported);
    }
    for error in &errors {
        let Some(range) = target_argument(error, &approved_declaration) else {
            return Ok(Plan::Unsupported);
        };
        let replacement = match source.get(range.clone()) {
            Some(NONE) => {
                let challenge = scope.challenge(&range);
                if Some(challenge.approve_all.as_str()) == approve_all {
                    used_approval = true;
                    "crate::policy::RowLimit::All".to_owned()
                } else {
                    pending.push(challenge);
                    continue;
                }
            }
            Some(argument) => {
                let Some(value) = argument
                    .strip_prefix(SOME)
                    .and_then(|s| s.strip_suffix(')'))
                else {
                    return Ok(Plan::Unsupported);
                };
                if value.is_empty() || !value.bytes().all(|byte| byte.is_ascii_digit()) {
                    return Ok(Plan::Unsupported);
                }
                format!("crate::policy::RowLimit::AtMost({value})")
            }
            None => return Ok(Plan::Unsupported),
        };
        edits.push(Edit { range, replacement });
    }
    if approve_all.is_some() && !used_approval {
        return Ok(Plan::StaleApproval);
    }
    if !pending.is_empty() {
        return Ok(Plan::Pending(pending));
    }

    edits.sort_by_key(|edit| edit.range.start);
    if edits
        .windows(2)
        .any(|pair| pair[0].range.end > pair[1].range.start)
    {
        return Ok(Plan::Unsupported);
    }
    let mut candidate = source.to_owned();
    for edit in edits.iter().rev() {
        candidate.replace_range(edit.range.clone(), &edit.replacement);
    }
    if check(work.path(), &candidate)?.0 {
        Ok(Plan::Verified(candidate))
    } else {
        Ok(Plan::Unsupported)
    }
}

fn target_argument(error: &Value, approved_declaration: &Range<usize>) -> Option<Range<usize>> {
    if error["code"]["code"] != "E0308" {
        return None;
    }
    // Check the compiler's resolved declaration, including the file, not the text of a call.
    let target = error["children"].as_array()?.iter().any(|note| {
        note["level"] == "note"
            && note["spans"].as_array().is_some_and(|spans| {
                spans.iter().any(|span| {
                    span["file_name"] == "policy.rs"
                        && span["is_primary"] == true
                        && span["expansion"].is_null()
                        && byte_range(span).as_ref() == Some(approved_declaration)
                })
            })
    });
    if !target {
        return None;
    }
    let mut arguments = error["spans"].as_array()?.iter().filter(|span| {
        span["is_primary"] == true && span["file_name"] == "main.rs" && span["expansion"].is_null()
    });
    let argument = arguments.next()?;
    if arguments.next().is_some() {
        return None;
    }
    byte_range(argument)
}

fn byte_range(span: &Value) -> Option<Range<usize>> {
    let start = span["byte_start"].as_u64()?.try_into().ok()?;
    let end = span["byte_end"].as_u64()?.try_into().ok()?;
    (start < end).then_some(start..end)
}

fn check(directory: &Path, source: &str) -> Result<(bool, Vec<Value>), Box<dyn std::error::Error>> {
    fs::write(directory.join("main.rs"), source)?;
    let output = Command::new("rustc")
        .current_dir(directory)
        .args([
            "--edition=2024",
            "--emit=metadata",
            "--error-format=json",
            "main.rs",
        ])
        .output()?;
    let mut errors = Vec::new();
    for line in String::from_utf8(output.stderr)?.lines() {
        let diagnostic: Value = serde_json::from_str(line)?;
        if diagnostic["level"] == "error" && diagnostic["code"].is_object() {
            errors.push(diagnostic);
        }
    }
    Ok((output.status.success(), errors))
}

#[cfg(test)]
mod tests;
