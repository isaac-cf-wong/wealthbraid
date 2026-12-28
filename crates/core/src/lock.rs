//! The exclusive write lock of a book: a file that names the process holding it.

use std::fs::{self, OpenOptions};
use std::io::{ErrorKind, Write as _};
use std::path::Path;

use crate::store::{Error, Result, at};

/// Takes the lock. A lock left behind by a process that no longer exists is recovered.
pub(crate) fn acquire(path: &Path) -> Result<()> {
    for _ in 0..2 {
        match OpenOptions::new().write(true).create_new(true).open(path) {
            Ok(mut file) => {
                return file
                    .write_all(std::process::id().to_string().as_bytes())
                    .map_err(at(path));
            }
            Err(error) if error.kind() == ErrorKind::AlreadyExists => {}
            Err(error) => return Err(at(path)(error)),
        }
        let holder = holder(path);
        if holder.is_some_and(|pid| !process_exists(pid)) {
            // The writer that held the lock has exited without releasing it.
            remove(path)?;
            continue;
        }
        let who = holder.map_or("an unknown writer".to_owned(), |pid| {
            format!("process {pid}")
        });
        return Err(Error::Conflict(format!(
            "The book is locked by {who} ({}); wait for it to finish, \
             or remove the file if that process is not a wealthbraid writer",
            path.display()
        )));
    }
    Err(Error::Conflict(format!(
        "could not acquire the book lock ({})",
        path.display()
    )))
}

/// Releases the lock, unless the file names another process by now.
pub(crate) fn release(path: &Path) -> Result<()> {
    if holder(path) == Some(i64::from(std::process::id())) {
        remove(path)?;
    }
    Ok(())
}

fn remove(path: &Path) -> Result<()> {
    match fs::remove_file(path) {
        Err(error) if error.kind() != ErrorKind::NotFound => Err(at(path)(error)),
        _ => Ok(()),
    }
}

fn holder(path: &Path) -> Option<i64> {
    fs::read_to_string(path).ok()?.trim().parse().ok()
}

#[cfg(unix)]
fn process_exists(pid: i64) -> bool {
    use rustix::process::{Pid, test_kill_process};

    // Zero and negative numbers address process groups, never one process.
    let Some(pid) = i32::try_from(pid)
        .ok()
        .filter(|pid| *pid > 0)
        .and_then(Pid::from_raw)
    else {
        return false;
    };
    // Any other error, such as a lack of permission, means that the process exists.
    test_kill_process(pid) != Err(rustix::io::Errno::SRCH)
}

#[cfg(windows)]
fn process_exists(pid: i64) -> bool {
    use winsafe::{HPROCESS, co};

    let Some(pid) = u32::try_from(pid).ok().filter(|pid| *pid > 0) else {
        return false;
    };
    match HPROCESS::OpenProcess(co::PROCESS::QUERY_LIMITED_INFORMATION, false, pid) {
        // An exited process stays visible while someone holds a handle to it.
        Ok(process) => process
            .GetExitCodeProcess()
            .map_or(true, |code| code == STILL_ACTIVE),
        // Access denied means that the process exists but belongs to someone else.
        Err(error) => error == co::ERROR::ACCESS_DENIED,
    }
}

#[cfg(windows)]
const STILL_ACTIVE: u32 = 259;
