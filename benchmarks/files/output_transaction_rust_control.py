"""Compare a shared Rust output capability with the generated writer fixture."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from subprocess import run
from tempfile import TemporaryDirectory

SOURCE = r"""
use std::{env, io, path::{Path, PathBuf}, process};

mod publication {
    use super::{io, Path, PathBuf};
    use std::io::Write;

    pub struct Argument(PathBuf);
    pub struct Writer<'a> {
        path: &'a Path,
        pending: Option<u32>,
    }

    impl Argument {
        pub fn output(path: PathBuf) -> Self {
            Self(path)
        }

        pub fn writer(&self) -> Writer<'_> {
            Writer { path: &self.0, pending: None }
        }
    }

    impl Writer<'_> {
        pub fn store(&mut self, value: u32) -> io::Result<()> {
            if cfg!(deferred) {
                self.pending = Some(value);
                Ok(())
            } else {
                self.publish(value)
            }
        }

        pub fn finish(self, status: i32) -> io::Result<()> {
            if status as u8 == 0 && let Some(value) = self.pending {
                self.publish(value)?;
            }
            Ok(())
        }

        fn publish(&self, value: u32) -> io::Result<()> {
            let parent = self.path.parent().filter(|p| !p.as_os_str().is_empty());
            let mut tempfile = tempfile::NamedTempFile::new_in(parent.unwrap_or(Path::new(".")))?;
            write!(tempfile, "{value}")?;
            tempfile.persist(self.path).map_err(|failure| failure.error)?;
            Ok(())
        }
    }
}

use publication::{Argument, Writer};

WRITERS

fn main() -> io::Result<()> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    let output = Argument::output(args[0].clone().into());
    let side: PathBuf = args[1].clone().into();
    let writer = args[2].to_string_lossy().parse::<u32>().unwrap();
    let status = args[3].to_string_lossy().parse::<i32>().unwrap();
    let mut publish = output.writer();
    match writer {
        DISPATCH
        #[cfg(wrong_role)]
        EXTRA => part_extra(&side)?,
        #[cfg(direct_write)]
        EXTRA => std::fs::write(&side, b"other destination")?,
        _ => {},
    }
    let _ = &side;
    publish.finish(status)?;
    process::exit(status);
}

#[cfg(wrong_role)]
fn part_extra(destination: &Argument) -> io::Result<()> {
    destination.writer().store(EXTRA)
}
"""


def source(writers):
    helpers = "\n".join(
        f"fn part_{i}(output: &mut Writer<'_>) -> io::Result<()> {{ output.store({i}) }}"
        for i in range(writers)
    )
    dispatch = "\n        ".join(f"{i} => part_{i}(&mut publish)?," for i in range(writers))
    return SOURCE.replace("WRITERS", helpers).replace("DISPATCH", dispatch).replace("EXTRA", str(writers))


def compile_control(entry, executable, dependency, flags):
    result = run(["rustc", "--edition=2024", "-O", "--error-format=json",
                  "-L", f"dependency={dependency.parent}", "--extern", f"tempfile={dependency}",
                  *[word for flag in flags for word in ("--cfg", flag)], entry, "-o", executable],
                 capture_output=True, text=True, timeout=90)
    errors = [json.loads(row) for row in result.stderr.splitlines()]
    if result.returncode:
        return [(row.get("code") or {}).get("code") for row in errors if row["level"] == "error"]
    return []


def execute(program, root, writer, status):
    return run([program, "destination", "side", str(writer), str(status)],
               cwd=root, capture_output=True, timeout=5)


def study(dependency, writers):
    with TemporaryDirectory(prefix="rust-output-role-") as temporary:
        root = Path(temporary)
        path = root / "control.rs"
        path.write_text(source(writers))
        target, side = root / "destination", root / "side"
        native_checks = {}
        outputs = {}
        for name, flags in (("immediate", ()), ("protected", ("deferred",))):
            executable = root / name
            assert compile_control(path, executable, dependency, flags) == []
            native_checks[name] = 0
            outputs[name] = sha256(executable.read_bytes()).hexdigest()
            for index in range(writers):
                for status in (0, 1):
                    target.write_bytes(b"previous result")
                    result = execute(executable, root, index, status)
                    assert result.returncode == status, result
                    want = b"previous result" if flags and status else str(index).encode()
                    assert target.read_bytes() == want and not side.exists()
                    native_checks[name] += 1

        errors = compile_control(path, root / "wrong-role", dependency, ("deferred", "wrong_role"))
        assert "E0308" in errors, errors
        executable = root / "direct-write"
        assert compile_control(path, executable, dependency, ("deferred", "direct_write")) == []
        result = execute(executable, root, writers, 1)
        assert result.returncode == 1 and side.read_bytes() == b"other destination", result
        return dict(independent_writers=writers, verified=native_checks, binary_sha256=outputs,
                    typed_helper_refused_wrong_role="E0308",
                    direct_standard_library_write_accepted=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tempfile_rlib", type=Path)
    parser.add_argument("--writers", type=int, default=200)
    args = parser.parse_args()
    if not 1 <= args.writers <= 200:
        parser.error("use 1 to 200 writers")
    print(json.dumps(study(args.tempfile_rlib.resolve(), args.writers), indent=2))


if __name__ == "__main__":
    main()
