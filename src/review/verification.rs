//! Check a saved revision and report the same evidence across all transports.
use super::{evidence, proofs, result_equivalence};
use crate::{
    diagnostic::summarize_native_failures,
    kernel::{Kernel, Outcome, failure},
    native,
};
use serde::Deserialize;
use serde_json::{Value, json};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Verify {
    reference: Option<String>,
    #[serde(default)]
    summary: bool,
    #[serde(default)]
    strict: bool,
    #[serde(default)]
    reuse: bool,
    #[serde(default)]
    export_baseline_evidence: bool,
    #[serde(default)]
    export_library_evidence: bool,
}

pub(crate) fn verify(kernel: &mut Kernel, args: Verify) -> Outcome<Value> {
    let export = args.export_baseline_evidence || args.export_library_evidence;
    if export && args.reuse {
        return Err(evidence::invalid(
            "export evidence from a fresh native verification",
        ));
    }
    let graph = kernel.committed();
    let (report, library_sha256) = if args.export_library_evidence {
        let (report, digest) = native::verify_library_for_evidence(graph)?;
        (report, Some(digest))
    } else {
        (kernel.verify_graph(graph, args.reuse)?, None)
    };
    let has_proofs = proofs::has_checks(graph);
    let mut response = if args.summary {
        report.summary(has_proofs)
    } else {
        json!(&report)
    };
    if args.strict {
        if !report.pending_delegations.is_empty() || !report.pending_file_effects.is_empty() {
            return Err(failure(
                "pending_verification_conditions",
                None,
                "a saved structural condition is unresolved",
            ));
        }
        report
            .passed_requirements_with_proofs(has_proofs)
            .map_err(|mut diagnostics| {
                if args.summary {
                    summarize_native_failures(&mut diagnostics);
                }
                diagnostics
            })?;
    }
    let equality = kernel.result_equivalence(args.reuse, args.strict);
    let accepted_equality = args
        .strict
        .then(|| result_equivalence::require(&equality))
        .transpose()?;
    let postconditions = kernel.postconditions(args.reuse, args.strict);
    let accepted_postconditions = args
        .strict
        .then(|| proofs::require_postconditions(&postconditions))
        .transpose()?;
    if let (Some(equality), Some(postconditions)) = (accepted_equality, accepted_postconditions) {
        if args.summary {
            response["verified_result_equivalence_count"] = json!(equality.len());
            if !postconditions.is_empty() {
                response["verified_postconditions_count"] = json!(postconditions.len());
            }
        } else {
            response["verified_result_equivalence"] = json!(equality);
            if !postconditions.is_empty() {
                response["verified_postconditions"] = json!(postconditions);
            }
        }
    } else {
        if !equality.is_empty() {
            if args.summary {
                response["result_equivalence_summary"] = result_equivalence::summary(&equality);
            } else {
                response["result_equivalence"] = json!(equality);
            }
        }
        if !postconditions.is_empty() {
            if args.summary {
                response["postconditions_summary"] = proofs::postcondition_summary(&postconditions);
            } else {
                response["postconditions"] = json!(postconditions);
            }
        }
    }
    if export {
        let evidence =
            evidence::Evidence::observe(graph, report.function_checks().iter(), library_sha256)?;
        response["baseline_evidence"] = json!(evidence);
    }
    if let Some(name) = args.reference.as_deref() {
        let proposal = kernel.repair_reference(name).and_then(|prior| {
            let (repair, verified) =
                native::snapshot_repair::propose(graph, &prior, Some(&report))?;
            let edits: Vec<_> = repair
                .nodes()
                .iter()
                .map(|id| json!({"op":"replace","id":id,"node":prior.nodes[id]}))
                .collect();
            Ok((repair, verified, edits))
        });
        match proposal {
            Ok((repair, verified, edits)) => {
                response["snapshot_repair"] = json!(repair);
                response["verified_candidate_requirements"] = json!(verified);
                response["suggested_call"] = json!({"tool":"apply",
                    "arguments":{"revision":graph.revision,"verify":true,"edits":edits}});
            }
            Err(diagnostics) => response["snapshot_diagnostics"] = json!(diagnostics),
        }
    } else if report.has_unique_literal_repair() {
        response["suggested_call"] = json!({"tool":"apply",
            "arguments":{"revision":graph.revision,"edits":[{"op":"repair_literal"}]}});
    }
    if args.reuse {
        report.add_reuse_counts(&mut response);
        add_proof_reuse_counts(
            &mut response,
            equality.iter().filter(|check| check.reused).count(),
            postconditions.iter().filter(|check| check.reused).count(),
        );
    }
    kernel.remember_verification(report.into_observations());
    kernel.remember_proof_checks(&equality, &postconditions);
    Ok(response)
}

pub(crate) fn add_proof_reuse_counts(response: &mut Value, equality: usize, postconditions: usize) {
    if equality != 0 {
        response["reused_result_equivalence_checks"] = json!(equality);
    }
    if postconditions != 0 {
        response["reused_postcondition_checks"] = json!(postconditions);
    }
}
