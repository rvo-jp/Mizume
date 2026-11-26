use crate::kernel::{Outcome, failure};
use std::{path::Path, process::Command};

#[derive(Clone, Copy)]
pub(super) enum Host {
    MacOs(&'static str),
    Linux,
}

impl Host {
    pub(super) fn current() -> Option<Self> {
        match (std::env::consts::OS, std::env::consts::ARCH) {
            ("macos", "aarch64") => Some(Self::MacOs("arm64")),
            ("macos", "x86_64") => Some(Self::MacOs("x86_64")),
            ("linux", "aarch64") if cfg!(target_env = "gnu") => Some(Self::Linux),
            _ => None,
        }
    }

    pub(super) fn required() -> Outcome<Self> {
        Self::current().ok_or_else(|| {
            failure(
                "unsupported_host",
                None,
                "native generation supports macOS arm64 and x86_64, and Linux aarch64 (GNU)",
            )
        })
    }

    pub(super) fn accepts_library_name(self, name: &str) -> bool {
        if name.ends_with(self.library_suffix()) {
            return true;
        }
        matches!(self, Self::Linux)
            && name.rsplit_once(".so.").is_some_and(|(stem, version)| {
                !stem.is_empty()
                    && version.split('.').all(|part| {
                        !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit())
                    })
            })
    }

    pub(super) fn library_suffix(self) -> &'static str {
        match self {
            Self::MacOs(_) => ".dylib",
            Self::Linux => ".so",
        }
    }

    pub(super) fn symbol_prefix(self) -> &'static str {
        match self {
            Self::MacOs(_) => "_",
            Self::Linux => "",
        }
    }

    pub(super) fn export_list<'a>(self, symbols: impl Iterator<Item = &'a str>) -> String {
        match self {
            Self::MacOs(_) => symbols.map(|symbol| format!("_{symbol}\n")).collect(),
            Self::Linux => {
                let public: String = symbols.map(|symbol| format!("    {symbol};\n")).collect();
                format!("{{\n  global:\n{public}  local: *;\n}};\n")
            }
        }
    }

    pub(super) fn shared_library(self, command: &mut Command, filename: &str, exports: &Path) {
        match self {
            Self::MacOs(_) => {
                command
                    .args(["-dynamiclib", "-Xlinker", "-install_name", "-Xlinker"])
                    .arg(format!("@rpath/{filename}"))
                    .args(["-Xlinker", "-exported_symbols_list", "-Xlinker"])
                    .arg(exports);
            }
            Self::Linux => {
                command
                    .args([
                        "-shared",
                        "-fPIC",
                        "-Wl,-z,defs",
                        "-Xlinker",
                        "-soname",
                        "-Xlinker",
                    ])
                    .arg(filename)
                    .args(["-Xlinker", "--version-script", "-Xlinker"])
                    .arg(exports);
            }
        }
    }

    pub(super) fn archive_nm(self) -> Command {
        let mut command = Command::new("nm");
        match self {
            Self::MacOs(arch) => command.args(["-arch", arch, "-gjU"]),
            Self::Linux => command.args(["-gj", "--defined-only"]),
        };
        command
    }

    pub(super) fn cxx_runtime(self) -> &'static str {
        match self {
            Self::MacOs(_) => "-lc++",
            Self::Linux => "-lstdc++",
        }
    }

    pub(super) fn dlopen_flags(self) -> u32 {
        match self {
            // RTLD_NOW | RTLD_LOCAL | RTLD_FIRST
            Self::MacOs(_) => 262,
            // RTLD_NOW | RTLD_LOCAL
            Self::Linux => 2,
        }
    }
}
