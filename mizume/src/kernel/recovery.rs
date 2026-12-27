//! Recover a saved version from an approved historical observation.
use super::{Failure, Kernel, Outcome, failure, no_transaction};
use crate::{
    history::{self, History},
    model::{Graph, Id, Node},
    native::{
        self,
        history_repair::{self, Approval, Instruction},
    },
    review::{proofs, result_equivalence},
};
use serde::Serialize;

enum RecoveryMode<'a> {
    Examples(Instruction<'a>),
    IndependentModules,
}

impl<'a> RecoveryMode<'a> {
    fn validate(
        revision: Option<u32>,
        approval: Option<&'a Approval>,
        preserve_reference: Option<&'a str>,
        repair_independent: bool,
    ) -> Outcome<Self> {
        if repair_independent {
            if approval.is_some() || preserve_reference.is_some() {
                return Err(failure(
                    "invalid_recovery_policy",
                    None,
                    "independent proof recovery uses the saved result conditions",
                ));
            }
            return Ok(Self::IndependentModules);
        }
        Instruction::validate(revision, approval, preserve_reference).map(Self::Examples)
    }
}

impl Kernel {
    pub fn recover(
        &mut self,
        revision: Option<u32>,
        approval: Option<&Approval>,
        preserve_reference: Option<&str>,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        let mode =
            RecoveryMode::validate(revision, approval, preserve_reference, repair_independent)?;
        self.begin(revision.unwrap_or(self.committed.revision))?;
        let result = self.recover_draft(mode);
        if result.is_err() {
            self.rollback().expect("failed recovery retains its draft");
        }
        result
    }

    fn recover_draft(&mut self, mode: RecoveryMode<'_>) -> Outcome<RecoveryReceipt> {
        let current = native::verify(&self.committed)?;
        let instruction = match mode {
            RecoveryMode::IndependentModules => {
                current.passed_requirements_with_proofs(true)?;
                return self.recover_from_proof(
                    failure(
                        "no_module_result_regression",
                        None,
                        "no retained module result regression",
                    ),
                    true,
                );
            }
            RecoveryMode::Examples(instruction) => instruction,
        };
        let may_restore_proof = matches!(instruction, Instruction::Default);
        let mut proof_batch = proofs::ProofBatch::new(self.store.path());
        let mut check =
            |candidate: &Graph| self.verify_repair_candidate(candidate, false, &mut proof_batch);
        let check_candidate = proofs::has_checks(&self.committed)
            .then_some(&mut check as &mut dyn FnMut(&Graph) -> Outcome<bool>);
        let plan = match history_repair::propose(
            &self.committed,
            self.store.path(),
            instruction,
            &current,
            check_candidate,
        ) {
            Ok(plan) => plan,
            Err(errors)
                if may_restore_proof
                    && matches!(errors.as_slice(), [item] if item.code == "no_failing_function_example")
                    && self.committed.nodes.values().any(|node| {
                        matches!(
                            node,
                            Node::Requirement {
                                retained: true,
                                preserve_result_from: Some(_),
                                ..
                            }
                        )
                    })
                    && current.passed_requirements_with_proofs(true).is_ok() =>
            {
                return self.recover_from_proof(errors, false);
            }
            Err(errors) => return Err(errors),
        };
        let receipt = plan.receipt;
        for (id, node) in plan.replacements {
            self.replace(id, node)?;
        }
        for (expected, example) in plan.examples {
            let id = self.insert(example)?;
            debug_assert_eq!(id, expected);
        }
        self.finish_recovery(RecoveryDetails::Snapshot(receipt))
    }

    fn recover_from_proof(
        &mut self,
        no_failed_examples: Failure,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        let checks = result_equivalence::check(
            &mut self.proof_context(false),
            result_equivalence::Selection::DirectFunctions,
        );
        let Err(failed) = result_equivalence::require(&checks) else {
            return self.recover_from_module_proof(no_failed_examples, repair_independent);
        };
        if repair_independent {
            return Err(failed);
        }
        let [problem] = failed.as_slice() else {
            return Err(failed);
        };
        let Some((requirement, function, reference)) = checks
            .iter()
            .filter_map(result_equivalence::Check::direct_regression)
            .find(|(requirement, _, _)| Some(*requirement) == problem.node)
        else {
            return Err(failed);
        };
        if !matches!(
            self.committed.nodes.get(&requirement),
            Some(Node::Requirement { retained: true, .. })
        ) {
            return Err(failed);
        }
        let anchor_commit = History::open(self.store.path(), &self.committed)?
            .anchor()
            .to_owned();
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        let expression =
            result_equivalence::restore_expression(path, draft, requirement, function, reference)?;
        let (restoration, verified_requirements) = if let Some(restored) = expression {
            let passed = native::verify(self.draft()?)?.passed_requirements_with_proofs(true)?;
            (
                ProofRestoration::Expression {
                    restored_expression: restored,
                },
                passed,
            )
        } else {
            let (restored_affine_body, passed) = self.complete_affine(function, Some(reference))?;
            (
                ProofRestoration::Affine {
                    restored_affine_body,
                },
                passed,
            )
        };
        self.finish_proof_recovery(
            anchor_commit,
            Some(reference),
            restoration,
            verified_requirements,
        )
    }

    fn recover_from_module_proof(
        &mut self,
        no_failed_examples: Failure,
        repair_independent: bool,
    ) -> Outcome<RecoveryReceipt> {
        let checks = result_equivalence::check(
            &mut self.proof_context(false),
            result_equivalence::Selection::ModulesUntilFailure,
        );
        let Err(failed) = result_equivalence::require(&checks) else {
            return Err(no_failed_examples);
        };
        let Some(regression) = checks
            .iter()
            .find_map(result_equivalence::Check::module_regression)
        else {
            return Err(failed);
        };
        let anchor_commit = History::open(self.store.path(), &self.committed)?
            .anchor()
            .to_owned();
        let path = self.store.path();
        let draft = &mut self.draft.as_mut().ok_or_else(no_transaction)?.graph;
        let (reference, restoration) = if repair_independent {
            let restored_expressions = result_equivalence::restore_independent_module_expressions(
                path, draft, regression,
            )?;
            (
                None,
                ProofRestoration::Independent {
                    restored_expressions,
                },
            )
        } else {
            let Some(restored_expression) =
                result_equivalence::restore_module_expression(path, draft, &regression)?
            else {
                return Err(failed);
            };
            (
                Some(regression.commit),
                ProofRestoration::Expression {
                    restored_expression,
                },
            )
        };
        let passed = native::verify(self.draft()?)?.passed_requirements_with_proofs(true)?;
        self.finish_proof_recovery(anchor_commit, reference.as_deref(), restoration, passed)
    }

    fn finish_proof_recovery(
        &mut self,
        anchor_commit: String,
        reference: Option<&str>,
        restoration: ProofRestoration,
        verified_requirements: Vec<Id>,
    ) -> Outcome<RecoveryReceipt> {
        self.finish_recovery(RecoveryDetails::Proof(ProofRecovery {
            anchor_commit,
            reference_commit: reference.map(str::to_owned),
            restoration,
            verified_requirements,
        }))
    }

    fn finish_recovery(&mut self, recovery: RecoveryDetails) -> Outcome<RecoveryReceipt> {
        let proofs = self.verify_draft_proofs(false)?;

        let current = self.store.load().map_err(|_| {
            failure(
                "history_anchor_changed",
                None,
                "could not re-read the locked snapshot",
            )
        })?;
        if current != *self.committed || history::head(self.directory())? != recovery.anchor() {
            return Err(failure(
                "history_anchor_changed",
                None,
                "the snapshot or Git HEAD changed during recovery",
            ));
        }
        Ok(RecoveryReceipt {
            recovery,
            revision: self.commit(None, None)?.revision,
            proofs,
        })
    }
}

#[derive(Serialize)]
pub struct RecoveryReceipt {
    #[serde(flatten)]
    recovery: RecoveryDetails,
    revision: u32,
    #[serde(flatten)]
    proofs: proofs::Verified,
}

#[derive(Serialize)]
#[serde(untagged)]
enum RecoveryDetails {
    Snapshot(history_repair::Recovery),
    Proof(ProofRecovery),
}

impl RecoveryDetails {
    fn anchor(&self) -> &str {
        match self {
            Self::Snapshot(receipt) => &receipt.anchor_commit,
            Self::Proof(receipt) => &receipt.anchor_commit,
        }
    }
}

#[derive(Serialize)]
struct ProofRecovery {
    anchor_commit: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    reference_commit: Option<String>,
    #[serde(flatten)]
    restoration: ProofRestoration,
    verified_requirements: Vec<Id>,
}

#[derive(Serialize)]
#[serde(untagged)]
enum ProofRestoration {
    Expression {
        restored_expression: result_equivalence::ExpressionRepair,
    },
    Independent {
        restored_expressions: Vec<result_equivalence::ModuleExpressionRepair>,
    },
    Affine {
        restored_affine_body: crate::refactor::affine::Completion,
    },
}
