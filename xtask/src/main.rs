mod app;
mod check;
mod native;
mod prepare;
mod release;
mod support;

use anyhow::Result;
use clap::{Parser, Subcommand};
use std::path::PathBuf;

#[derive(Parser)]
#[command(about = "Build, check and package Mizume from one workspace")]
struct Options {
    #[command(subcommand)]
    command: Task,
}

#[derive(Subcommand)]
enum Task {
    /// Run Rust tests, public examples, and optionally application checks
    Check {
        #[arg(long)]
        apps: bool,
        #[arg(long)]
        mizume: Option<PathBuf>,
        #[arg(long)]
        archives: Option<PathBuf>,
    },
    /// Build applications and prepare their inputs
    App {
        #[command(subcommand)]
        command: AppTask,
    },
    /// Build a native dependency archive from pinned upstream source
    Native {
        #[command(subcommand)]
        command: NativeTask,
    },
    /// Verify and package a preview from a fixed Git commit
    Release {
        #[command(subcommand)]
        command: ReleaseTask,
    },
}

#[derive(Subcommand)]
enum AppTask {
    /// Assemble a named application and publish after its saved examples pass
    Build {
        application: String,
        output: PathBuf,
        #[arg(long)]
        mizume: Option<PathBuf>,
        #[arg(long)]
        archives: Option<PathBuf>,
    },
    /// Prepare the approved station graph for gtfs-pathway-audit
    PrepareGtfs {
        feed: PathBuf,
        sha256: String,
        station: String,
        output: PathBuf,
    },
    /// Prepare the approved relative file list for tree-content-audit
    PrepareTree {
        archive: PathBuf,
        sha256: String,
        prefix: String,
        output: PathBuf,
        #[arg(long, value_enum, default_value = "compact")]
        profile: prepare::TreeProfile,
    },
    /// Save a successful audit report outside the inspected tree
    ReportTree {
        auditor: PathBuf,
        tree: PathBuf,
        checklist: PathBuf,
        sha256: String,
        output: PathBuf,
        #[arg(long, value_enum, default_value = "compact")]
        profile: prepare::TreeProfile,
    },
}

#[derive(Subcommand)]
enum NativeTask {
    /// Build the selected application's zlib adapter
    Zlib {
        application: String,
        checkout: PathBuf,
        output: PathBuf,
    },
    /// Build the vector tile attribute parser
    Mvt {
        vtzero: PathBuf,
        protozero: PathBuf,
        output: PathBuf,
    },
}

#[derive(Subcommand)]
enum ReleaseTask {
    /// Build and verify the native preview for this arm64 host
    Stage {
        commit: String,
        output: PathBuf,
        #[arg(long)]
        archives: PathBuf,
        #[arg(long)]
        zlib_license: PathBuf,
    },
    /// Assemble binary and source attachments from verified stages
    Bundle {
        commit: String,
        output: PathBuf,
        #[arg(long)]
        macos_arm64: Option<PathBuf>,
        #[arg(long)]
        linux_arm64: Option<PathBuf>,
    },
}

fn main() -> Result<()> {
    let root = support::root();
    match Options::parse().command {
        Task::Check {
            apps,
            mizume,
            archives,
        } => check::run(root, apps, mizume.as_deref(), archives.as_deref()),
        Task::App {
            command:
                AppTask::Build {
                    application,
                    output,
                    mizume,
                    archives,
                },
        } => {
            let app = app::Application::open(root, &application)?;
            let output = std::path::absolute(output)?;
            let stage = support::staging(&output)?;
            let compiler = support::compiler(root, mizume.as_deref(), None)?;
            let archives = app::archives(&compiler, archives.as_deref())?;
            let receipt = app.build(root, &compiler, stage.path(), archives.as_deref())?;
            support::publish_directory(&stage, &output)?;
            println!(
                "{}",
                serde_json::json!({
                    "executable": output.join(&application),
                    "graph": output.join(format!("{application}.spg.json")),
                    "sha256": receipt.executable_sha256,
                    "verified_requirements": receipt.verified,
                })
            );
            Ok(())
        }
        Task::App {
            command:
                AppTask::PrepareGtfs {
                    feed,
                    sha256,
                    station,
                    output,
                },
        } => prepare::gtfs(&feed, &sha256, &station, &output),
        Task::App {
            command:
                AppTask::PrepareTree {
                    archive,
                    sha256,
                    prefix,
                    output,
                    profile,
                },
        } => {
            let receipt = prepare::tree(&archive, &sha256, &prefix, &output, profile)?;
            println!("{}", serde_json::to_string(&receipt)?);
            Ok(())
        }
        Task::App {
            command:
                AppTask::ReportTree {
                    auditor,
                    tree,
                    checklist,
                    sha256,
                    output,
                    profile,
                },
        } => prepare::report(&auditor, &tree, &checklist, &sha256, &output, profile),
        Task::Native {
            command:
                NativeTask::Zlib {
                    application,
                    checkout,
                    output,
                },
        } => native::zlib(root, &application, &checkout, &output),
        Task::Native {
            command:
                NativeTask::Mvt {
                    vtzero,
                    protozero,
                    output,
                },
        } => native::mvt(root, &vtzero, &protozero, &output),
        Task::Release {
            command:
                ReleaseTask::Stage {
                    commit,
                    output,
                    archives,
                    zlib_license,
                },
        } => release::stage(root, &commit, &output, &archives, &zlib_license),
        Task::Release {
            command:
                ReleaseTask::Bundle {
                    commit,
                    output,
                    macos_arm64,
                    linux_arm64,
                },
        } => release::bundle(
            root,
            &commit,
            &output,
            macos_arm64.as_deref(),
            linux_arm64.as_deref(),
        ),
    }
}
