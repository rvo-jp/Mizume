mod approval;
mod forwarding;
mod provider;

use approval::{Challenge, Scope};
use serde_json::Value;
use std::{env, fs, ops::Range, path::Path, process::Command};

const SOME: &str = "::core::option::Option::Some(";
const NONE: &str = "::core::option::Option::None";
const DECLARATION: &str = "pub fn rows(limit: RowLimit) -> Vec<u32> {";
const ROW_LIMIT: &str = "crate::policy::RowLimit";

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
    MissingProviderEvidence { offset: usize },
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
        Plan::MissingProviderEvidence { offset } => {
            return Err(format!(
                "byte {offset}: all rows requires evidence identifying the selected provider"
            )
            .into());
        }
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
    let mut trial = source.to_owned();
    let mut forwarding = forwarding::Changes::default();
    let mut fixed_provider = None;

    loop {
        let (passed, errors) = check(work.path(), &trial)?;
        if passed {
            return Ok(if approve_all.is_none() {
                Plan::Verified(trial)
            } else {
                Plan::StaleApproval
            });
        }
        if errors.is_empty() {
            return Ok(Plan::Unsupported);
        }

        let mut new_forwarders = Vec::new();
        let mut edits = Vec::new();
        let mut pending = Vec::new();
        let mut used_approval = false;
        let mut missing_provider = None;
        for error in &errors {
            let Some(range) = target_argument(error, &approved_declaration, &forwarding) else {
                return Ok(Plan::Unsupported);
            };
            let replacement = match trial.get(range.clone()) {
                Some(NONE) => {
                    let original = forwarding.original_range(&range);
                    if !*fixed_provider.get_or_insert_with(|| {
                        provider::is_fixed(source, policy, &approved_declaration)
                    }) {
                        missing_provider = Some(original.start);
                        continue;
                    }
                    let challenge = scope.challenge(&original);
                    if Some(challenge.approve_all.as_str()) == approve_all {
                        used_approval = true;
                        format!("{ROW_LIMIT}::All")
                    } else {
                        pending.push(challenge);
                        continue;
                    }
                }
                Some(argument) => {
                    if let Some(value) = argument
                        .strip_prefix(SOME)
                        .and_then(|s| s.strip_suffix(')'))
                        && !value.is_empty()
                        && value.bytes().all(|byte| byte.is_ascii_digit())
                    {
                        format!("{ROW_LIMIT}::AtMost({value})")
                    } else if let Some(forwarder) = forwarding::find(&trial, policy, &range) {
                        new_forwarders.push(forwarder);
                        continue;
                    } else {
                        return Ok(Plan::Unsupported);
                    }
                }
                None => return Ok(Plan::Unsupported),
            };
            edits.push(Edit { range, replacement });
        }

        if !new_forwarders.is_empty() {
            forwarding.apply(&mut trial, new_forwarders);
            continue;
        }
        if let Some(offset) = missing_provider {
            return Ok(Plan::MissingProviderEvidence { offset });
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
        for edit in edits.iter().rev() {
            trial.replace_range(edit.range.clone(), &edit.replacement);
        }
        return Ok(if check(work.path(), &trial)?.0 {
            Plan::Verified(trial)
        } else {
            Plan::Unsupported
        });
    }
}

fn target_argument(
    error: &Value,
    approved_declaration: &Range<usize>,
    forwarding: &forwarding::Changes,
) -> Option<Range<usize>> {
    if error["code"]["code"] != "E0308" {
        return None;
    }
    // Check the compiler's resolved declaration, including the file, not the text of a call.
    let target = error["children"].as_array()?.iter().any(|note| {
        note["level"] == "note"
            && note["spans"].as_array().is_some_and(|spans| {
                spans.iter().any(|span| {
                    span["is_primary"] == true
                        && span["expansion"].is_null()
                        && byte_range(span).is_some_and(|range| {
                            (span["file_name"] == "policy.rs" && range == *approved_declaration)
                                || (span["file_name"] == "main.rs"
                                    && forwarding.contains_declaration(&range))
                        })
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
        if diagnostic["level"] == "error"
            && (diagnostic["code"].is_object()
                || diagnostic["spans"]
                    .as_array()
                    .is_some_and(|spans| !spans.is_empty()))
        {
            errors.push(diagnostic);
        }
    }
    Ok((output.status.success(), errors))
}

#[cfg(test)]
mod tests;
