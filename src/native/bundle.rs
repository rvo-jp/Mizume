//! Package multiple separately verified native entry points from one snapshot.
use super::{
    CheckRun, ExecutableTarget, FoldOptions, output_failure, require_artifact_digest, verify_native,
};
use crate::{
    check::CheckedGraph,
    kernel::{Outcome, failure},
    model::{Graph, Id, Node},
    review::proofs,
    store::parent,
};
use serde::Serialize;
use std::{
    fs,
    path::Path,
    process::{Command, Stdio},
};
use tempfile::TempDir;

const MANIFEST: &str = "mizume-release.json";

#[derive(Serialize)]
pub(crate) struct Artifact {
    name: String,
    path: String,
    profile: Id,
    function: Id,
    #[serde(skip_serializing_if = "Option::is_none")]
    publish_on_success: Option<Id>,
    sha256: String,
}

#[derive(Serialize)]
pub(crate) struct Manifest {
    revision: u32,
    snapshot_sha256: String,
    artifacts: Vec<Artifact>,
    verified_requirements: Vec<Id>,
    #[serde(skip_serializing_if = "Option::is_none")]
    preservation: Option<serde_json::Value>,
    #[serde(flatten)]
    proofs: proofs::Verified,
}

pub(crate) struct Package {
    staging: TempDir,
    pub(crate) manifest: Manifest,
}

impl Package {
    pub(crate) fn prepare(
        graph: &Graph,
        snapshot_sha256: String,
        proofs: proofs::Verified,
        preservation: Option<serde_json::Value>,
        output: &Path,
    ) -> Outcome<Self> {
        let profiles: Vec<_> = graph
            .nodes
            .iter()
            .filter_map(|(&id, node)| match node {
                Node::Executable { name, function, .. } => Some((id, name, *function)),
                _ => None,
            })
            .collect();
        if profiles.is_empty() {
            return Err(failure(
                "bundle_without_profiles",
                None,
                "declare at least one named executable",
            ));
        }
        if fs::symlink_metadata(output).is_ok() {
            return Err(failure(
                "output_exists",
                None,
                "the release output already exists",
            ));
        }
        for &(profile, _, _) in &profiles {
            let fixture = graph.nodes.values().any(|node| {
                matches!(node,
                    Node::Requirement { targets, retained: true, exit_code: Some(_), .. }
                        if targets.as_slice() == [profile]
                )
            });
            if !fixture {
                return Err(failure(
                    "no_executable_requirements",
                    profile,
                    "retain an executable example for each named output",
                ));
            }
        }
        let staging = tempfile::tempdir_in(parent(output)).map_err(output_failure)?;
        let contents = staging.path().join("package");
        fs::create_dir(&contents).map_err(output_failure)?;
        let bin = contents.join("bin");
        fs::create_dir(&bin).map_err(output_failure)?;
        let (mut report, mut binaries) = verify_native(
            CheckedGraph::new(graph)?,
            Some(ExecutableTarget {
                directory: &bin,
                max_fold_buffer_bytes: None,
                fold_options: FoldOptions::default(),
                profiles: true,
            }),
            None,
            None,
            CheckRun::Full,
            None,
            None,
        )?;
        let passed = report.for_delivery(graph)?;
        passed.require_resolved()?;
        let mut artifacts = Vec::with_capacity(profiles.len());
        for (profile, name, function) in profiles {
            let (binary, sha256) = binaries
                .remove(&Some(profile))
                .expect("every named output has a retained example");
            require_artifact_digest(&binary.binary, &sha256)?;
            binary.publish(&bin.join(name))?;
            let Node::Executable {
                publish_on_success, ..
            } = graph.nodes[&profile]
            else {
                unreachable!("profile was selected from the committed graph");
            };
            artifacts.push(Artifact {
                name: name.clone(),
                path: format!("bin/{name}"),
                profile,
                function,
                publish_on_success,
                sha256,
            });
        }
        let mut verified_requirements = passed.native;
        verified_requirements.extend(passed.structural);
        verified_requirements.sort_unstable();
        verified_requirements.dedup();
        let manifest = Manifest {
            revision: graph.revision,
            snapshot_sha256,
            artifacts,
            verified_requirements,
            preservation,
            proofs,
        };
        let json = serde_json::to_vec_pretty(&manifest).expect("manifest is serializable");
        fs::write(contents.join(MANIFEST), json).map_err(output_failure)?;
        let package = staging.path().join("bundle.tar");
        let success = Command::new("tar")
            .args(["-cf"])
            .arg(&package)
            .arg("-C")
            .arg(&contents)
            .arg(MANIFEST)
            .args(
                manifest
                    .artifacts
                    .iter()
                    .map(|artifact| artifact.path.as_str()),
            )
            .env("COPYFILE_DISABLE", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .status()
            .map_err(output_failure)?;
        if !success.success() {
            return Err(failure(
                "bundle_package_failed",
                None,
                "tar could not package the verified outputs",
            ));
        }
        Ok(Self { staging, manifest })
    }

    pub(crate) fn publish(self, output: &Path) -> Outcome<Manifest> {
        fs::hard_link(self.staging.path().join("bundle.tar"), output).map_err(output_failure)?;
        Ok(self.manifest)
    }
}
