use crate::kernel::{Outcome, failure};
use std::{path::Path, process::Command};

pub(super) use crate::model::NativeTarget as Host;

impl Host {
    pub(super) fn current() -> Option<Self> {
        match (std::env::consts::OS, std::env::consts::ARCH) {
            ("macos", "aarch64") => Some(Self::MacArm64),
            ("macos", "x86_64") => Some(Self::MacX86_64),
            ("linux", "aarch64") if cfg!(target_env = "gnu") => Some(Self::LinuxAarch64Gnu),
            ("linux", "x86_64") if cfg!(target_env = "gnu") => Some(Self::LinuxX86_64Gnu),
            _ => None,
        }
    }

    pub(super) fn is_linux(self) -> bool {
        matches!(self, Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu)
    }

    pub(super) fn macos_architecture(self) -> Option<&'static str> {
        match self {
            Self::MacArm64 => Some("arm64"),
            Self::MacX86_64 => Some("x86_64"),
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => None,
        }
    }

    pub(super) fn configure_clang(self, command: &mut Command) {
        match self {
            Self::MacArm64 => command.args(["-arch", "arm64"]),
            Self::MacX86_64 => command.args(["-arch", "x86_64"]),
            Self::LinuxAarch64Gnu => command.arg("--target=aarch64-unknown-linux-gnu"),
            Self::LinuxX86_64Gnu => command.arg("--target=x86_64-unknown-linux-gnu"),
        };
    }

    pub(super) fn required() -> Outcome<Self> {
        Self::current().ok_or_else(|| {
            failure(
                "unsupported_host",
                None,
                "native generation supports macOS arm64 and x86_64, and GNU/Linux aarch64 and x86_64",
            )
        })
    }

    pub(super) fn accepts_library_name(self, name: &str) -> bool {
        if name.ends_with(self.library_suffix()) {
            return true;
        }
        self.is_linux()
            && name.rsplit_once(".so.").is_some_and(|(stem, version)| {
                !stem.is_empty()
                    && version.split('.').all(|part| {
                        !part.is_empty() && part.bytes().all(|byte| byte.is_ascii_digit())
                    })
            })
    }

    pub(super) fn library_suffix(self) -> &'static str {
        match self {
            Self::MacArm64 | Self::MacX86_64 => ".dylib",
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => ".so",
        }
    }

    pub(super) fn symbol_prefix(self) -> &'static str {
        match self {
            Self::MacArm64 | Self::MacX86_64 => "_",
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => "",
        }
    }

    pub(super) fn export_list<'a>(self, symbols: impl Iterator<Item = &'a str>) -> String {
        match self {
            Self::MacArm64 | Self::MacX86_64 => {
                symbols.map(|symbol| format!("_{symbol}\n")).collect()
            }
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => {
                let public: String = symbols.map(|symbol| format!("    {symbol};\n")).collect();
                format!("{{\n  global:\n{public}  local: *;\n}};\n")
            }
        }
    }

    pub(super) fn shared_library(self, command: &mut Command, filename: &str, exports: &Path) {
        match self {
            Self::MacArm64 | Self::MacX86_64 => {
                command
                    .args(["-dynamiclib", "-Xlinker", "-install_name", "-Xlinker"])
                    .arg(format!("@rpath/{filename}"))
                    .args(["-Xlinker", "-exported_symbols_list", "-Xlinker"])
                    .arg(exports);
            }
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => {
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

    pub(super) fn include_archive(self, command: &mut Command, archive: &Path) {
        if self.is_linux() {
            command
                .arg("-Wl,--whole-archive")
                .arg(archive)
                .arg("-Wl,--no-whole-archive");
        } else {
            command
                .args(["-Xlinker", "-force_load", "-Xlinker"])
                .arg(archive);
        }
    }

    pub(super) fn archive_nm(self) -> Command {
        let mut command = Command::new("nm");
        if let Some(arch) = self.macos_architecture() {
            command.args(["-arch", arch, "-gjU"]);
        } else {
            command.args(["-gj", "--defined-only"]);
        }
        command
    }

    pub(super) fn archive_runtime_libraries(self) -> &'static [&'static str] {
        match self {
            Self::MacArm64 | Self::MacX86_64 => &["-lc++"],
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => &["-lstdc++", "-lm"],
        }
    }

    pub(super) fn dlopen_flags(self) -> u32 {
        match self {
            // RTLD_NOW | RTLD_LOCAL | RTLD_FIRST
            Self::MacArm64 | Self::MacX86_64 => 262,
            // RTLD_NOW | RTLD_LOCAL
            Self::LinuxAarch64Gnu | Self::LinuxX86_64Gnu => 2,
        }
    }
}
