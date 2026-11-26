//! Collect native executions with a wall-clock deadline.
use crate::diagnostic::Execution;
use std::{
    env,
    ffi::OsStr,
    io,
    path::Path,
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

#[cfg(any(target_os = "macos", target_os = "linux"))]
use std::os::unix::process::CommandExt;

const DEADLINE: Duration = Duration::from_secs(2);
const NATIVE_TIMEOUT_ENV: &str = "MIZUME_NATIVE_TIMEOUT_MS";

pub(super) fn execute(
    binary: &Path,
    args: impl IntoIterator<Item = String>,
    directory: &Path,
    stdout: Stdio,
) -> io::Result<Execution> {
    execute_with_limit(binary, args, directory, stdout, DEADLINE)
}

pub(super) fn execute_native(
    binary: &Path,
    args: impl IntoIterator<Item = String>,
    directory: &Path,
    stdout: Stdio,
) -> io::Result<Execution> {
    let value = env::var_os(NATIVE_TIMEOUT_ENV);
    let limit = native_limit(value.as_deref())?;
    execute_with_limit(binary, args, directory, stdout, limit)
}

fn native_limit(value: Option<&OsStr>) -> io::Result<Duration> {
    let Some(value) = value else {
        return Ok(DEADLINE);
    };
    value
        .to_str()
        .and_then(|text| text.parse::<u32>().ok())
        .filter(|&millis| millis != 0)
        .map(|millis| Duration::from_millis(u64::from(millis)))
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "MIZUME_NATIVE_TIMEOUT_MS must be a positive integer in milliseconds",
            )
        })
}

fn execute_with_limit(
    binary: &Path,
    args: impl IntoIterator<Item = String>,
    directory: &Path,
    stdout: Stdio,
    limit: Duration,
) -> io::Result<Execution> {
    let mut command = Command::new(binary);
    command
        .current_dir(directory)
        .env_remove(NATIVE_TIMEOUT_ENV)
        .args(args)
        .stdin(Stdio::null())
        .stdout(stdout)
        .stderr(Stdio::null());
    let mut child = spawn_native(&mut command)?;
    collect(&mut child, limit)
}

fn spawn_native(command: &mut Command) -> io::Result<Child> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    command.process_group(0);
    command.spawn()
}

fn collect(child: &mut Child, limit: Duration) -> io::Result<Execution> {
    if let Some(status) = wait_for_exit(child, Instant::now() + limit)? {
        return Ok(match status.code() {
            Some(code) => Execution::Exited { code },
            None => Execution::Terminated,
        });
    }
    stop_timed_out(child)?;
    child.wait()?;
    Ok(Execution::TimedOut)
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
fn stop_timed_out(child: &mut Child) -> io::Result<()> {
    use nix::{
        errno::Errno,
        sys::signal::{Signal, killpg},
        unistd::Pid,
    };

    // The process has not been reaped, so its ID still identifies this group.
    let group = Pid::from_raw(child.id().try_into().expect("OS process ID"));
    match killpg(group, Signal::SIGKILL) {
        Ok(()) | Err(Errno::ESRCH) => Ok(()),
        Err(error) => {
            if child.kill().is_ok() {
                let _ = child.wait();
            }
            Err(io::Error::from_raw_os_error(error as i32))
        }
    }
}

#[cfg(not(any(target_os = "macos", target_os = "linux")))]
fn stop_timed_out(child: &mut Child) -> io::Result<()> {
    child.kill()
}

fn wait_for_exit(child: &mut Child, deadline: Instant) -> io::Result<Option<ExitStatus>> {
    if let Some(status) = child.try_wait()? {
        return Ok(Some(status));
    }
    #[cfg(target_os = "macos")]
    wait_for_notification(child.id(), deadline);

    // Reap the child ourselves after the notification, and poll with the same
    // deadline if the host cannot subscribe to process exit events.
    loop {
        if let Some(status) = child.try_wait()? {
            return Ok(Some(status));
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return Ok(None);
        }
        thread::sleep(remaining.min(Duration::from_millis(5)));
    }
}

#[cfg(target_os = "macos")]
fn wait_for_notification(pid: u32, deadline: Instant) {
    use nix::{
        errno::Errno,
        fcntl::{FcntlArg, FdFlag, fcntl},
        sys::{
            event::{EventFilter, EventFlag, FilterFlag, KEvent, Kqueue},
            time::TimeSpec,
        },
    };
    use std::os::fd::{AsFd, AsRawFd};

    let Ok(queue) = Kqueue::new() else {
        return;
    };
    if fcntl(
        queue.as_fd().as_raw_fd(),
        FcntlArg::F_SETFD(FdFlag::FD_CLOEXEC),
    )
    .is_err()
    {
        return;
    }
    let watch = KEvent::new(
        pid as usize,
        EventFilter::EVFILT_PROC,
        EventFlag::EV_ADD | EventFlag::EV_ONESHOT,
        FilterFlag::NOTE_EXIT,
        0,
        0,
    );
    let mut event = [watch];
    loop {
        let remaining = deadline.saturating_duration_since(Instant::now());
        if remaining.is_zero() {
            return;
        }
        let timeout = TimeSpec::from(remaining);
        if queue.kevent(&[watch], &mut event, Some(*timeout.as_ref())) != Err(Errno::EINTR) {
            return;
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn native_timeout_is_an_explicit_positive_duration() {
        assert_eq!(native_limit(None).unwrap(), Duration::from_secs(2));
        assert_eq!(
            native_limit(Some(OsStr::new("4000"))).unwrap(),
            Duration::from_secs(4)
        );
        for invalid in ["0", "-1", "none", "4294967296"] {
            assert_eq!(
                native_limit(Some(OsStr::new(invalid))).unwrap_err().kind(),
                io::ErrorKind::InvalidInput
            );
        }
    }

    #[test]
    fn observes_an_exit_status() {
        let mut child = spawn_native(Command::new("/bin/sh").args(["-c", "exit 73"])).unwrap();
        assert_eq!(
            collect(&mut child, DEADLINE).unwrap(),
            Execution::Exited { code: 73 }
        );
    }

    #[test]
    fn stops_and_reaps_a_child_at_the_deadline() {
        let mut child = spawn_native(Command::new("/bin/sleep").arg("30")).unwrap();
        assert_eq!(
            collect(&mut child, Duration::from_millis(40)).unwrap(),
            Execution::TimedOut
        );
        assert!(!child.try_wait().unwrap().unwrap().success());
    }
}
