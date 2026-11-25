//! Collect native executions with a wall-clock deadline.
use crate::diagnostic::Execution;
use std::{
    io,
    path::Path,
    process::{Child, Command, ExitStatus, Stdio},
    thread,
    time::{Duration, Instant},
};

const DEADLINE: Duration = Duration::from_secs(2);

pub(super) fn execute(
    binary: &Path,
    args: impl IntoIterator<Item = String>,
    directory: &Path,
    stdout: Stdio,
) -> io::Result<Execution> {
    let mut child = Command::new(binary)
        .current_dir(directory)
        .args(args)
        .stdin(Stdio::null())
        .stdout(stdout)
        .stderr(Stdio::null())
        .spawn()?;
    collect(&mut child, DEADLINE)
}

fn collect(child: &mut Child, limit: Duration) -> io::Result<Execution> {
    if let Some(status) = wait_for_exit(child, Instant::now() + limit)? {
        return Ok(match status.code() {
            Some(code) => Execution::Exited { code },
            None => Execution::Terminated,
        });
    }
    child.kill()?;
    child.wait()?;
    Ok(Execution::TimedOut)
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
    fn observes_an_exit_status() {
        let mut child = Command::new("/bin/sh")
            .args(["-c", "exit 73"])
            .spawn()
            .unwrap();
        assert_eq!(
            collect(&mut child, DEADLINE).unwrap(),
            Execution::Exited { code: 73 }
        );
    }

    #[test]
    fn stops_and_reaps_a_child_at_the_deadline() {
        let mut child = Command::new("/bin/sleep").arg("30").spawn().unwrap();
        assert_eq!(
            collect(&mut child, Duration::from_millis(40)).unwrap(),
            Execution::TimedOut
        );
        assert!(!child.try_wait().unwrap().unwrap().success());
    }
}
