//! Check a saved revision and report the same evidence across all transports.
use super::{evidence, proofs, result_equivalence};
use crate::{
    check::validate,
    diagnostic::summarize_native_failures,
    kernel::{Kernel, Outcome, failure},
    model::{Graph, Id, Node},
    native,
    store::{load_snapshot, parent},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{collections::BTreeSet, path::Path};

pub(crate) fn check_library(
    contract: &Path,
    image: native::ExternalLibrary<'_>,
    header: Option<&Path>,
) -> Outcome<Value> {
    let graph =
        load_snapshot(contract).map_err(|error| failure("load_failed", None, error.to_string()))?;
    validate(&graph)?;
    let mut examples = Vec::new();
    for (&id, node) in &graph.nodes {
        let Node::Requirement {
            retained: true,
            targets,
            inputs,
            expected_result: Some(expected),
            ..
        } = node
        else {
            continue;
        };
        if !matches!(targets.as_slice(), [target] if matches!(graph.nodes.get(target), Some(Node::CExport { .. })))
        {
            continue;
        }
        if !evidence::eligible_c(&graph, id) {
            return Err(failure(
                "unsupported_external_library_example",
                id,
                "use a retained C example with explicit output assertions and without substitution",
            ));
        }
        examples.push((id, targets.as_slice(), inputs.as_slice(), expected));
    }
    if examples.is_empty() {
        return Err(failure(
            "no_c_boundary_requirements",
            None,
            "the approved contract must contain a retained C export example",
        ));
    }
    if let Some(header) = header {
        let exports: BTreeSet<_> = examples.iter().map(|(_, targets, ..)| targets[0]).collect();
        confirm_public_header(&graph, header, exports)?;
    }
    let (checks, digest) = native::verify_external_library(&graph, image, &examples)?;
    let evidence = evidence::Evidence::observe(&graph, checks.iter(), Some(digest))?;
    Ok(
        json!({"revision":graph.revision, "checked_examples":checks.len(), "baseline_evidence":evidence}),
    )
}

pub(super) fn confirm_public_header(
    graph: &Graph,
    header: &Path,
    exports: impl IntoIterator<Item = Id>,
) -> Outcome<()> {
    let directory = parent(header)
        .canonicalize()
        .map_err(|error| failure("invalid_c_header_path", None, error.to_string()))?;
    let name = header
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| failure("invalid_c_header_path", None, "select a public .h file"))?;
    native::c_interface::confirm(&directory, name, graph, false, exports)
}

#[derive(Deserialize, schemars::JsonSchema)]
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
        (kernel.verify_graph(graph, args.reuse, None)?, None)
    };
    let has_proofs = proofs::has_checks(graph);
    let mut response = if args.summary {
        report.summary(has_proofs)
    } else {
        json!(&report)
    };
    if args.strict {
        report.require_resolved(|_| true)?;
        report
            .passed_requirements_with_proofs(has_proofs)
            .map_err(|mut diagnostics| {
                if args.summary {
                    summarize_native_failures(&mut diagnostics);
                }
                diagnostics
            })?;
    }
    let mut context = kernel.proof_context(args.reuse);
    let equality = result_equivalence::check(
        &mut context,
        if args.strict {
            result_equivalence::Selection::StopOnModuleFailure
        } else {
            result_equivalence::Selection::All
        },
    );
    let accepted_equality = args
        .strict
        .then(|| result_equivalence::require(&equality))
        .transpose()?;
    let postconditions = proofs::check_postconditions(
        &mut context,
        if args.strict {
            proofs::Selection::StopOnFailure
        } else {
            proofs::Selection::All
        },
    );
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
        let evidence = evidence::Evidence::observe(
            graph,
            report.function_checks().iter(),
            library_sha256.map(native::LibraryFingerprint::standalone),
        )?;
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
