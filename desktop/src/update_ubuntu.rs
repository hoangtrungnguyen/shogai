//! Installs a new version of the Ubuntu app. The backend finds, downloads and checks it (backend/shogai/updates.py,
//! updates_ubuntu.py) and leaves it in <updates>/ready. The app is in /opt, where only root may change it, so when the
//! user presses Restart to update, pkexec asks for an administrator's password and runs /opt/shogai/install-update
//! (backend/shogai/install_update.py) as root, which gives the package to apt.
//!
//! Only then: unlike on a Mac (src/update.rs), nothing is installed when the user quits, and there is no version to go
//! back to. <updates>/failed tells the backend how an install went wrong: "install <version>" and the reason (it is to be
//! installed by hand), or "download <version>" (its files are not the published ones, so they are to be fetched again).

use std::os::unix::process::CommandExt;
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::{fs, io};

const CLOSED: &str = "the password window was closed";
const NOT_PUBLISHED: i32 = 65; // as in backend/shogai/install_update.py
const TRY_LATER: i32 = 75;

pub struct Updates {
    dir: PathBuf,
    app: PathBuf, // /opt/shogai
}

impl Updates {
    pub fn new(dir: PathBuf, app: PathBuf) -> Self {
        Updates { dir, app }
    }

    /// Whether the user pressed Restart to update. Answers yes once.
    pub fn requested(&self) -> bool {
        fs::remove_file(self.dir.join("restart")).is_ok() && self.ready().is_some()
    }

    /// The version waiting to be installed.
    fn ready(&self) -> Option<String> {
        let ready = self.dir.join("ready");
        let version = fs::read_to_string(ready.join("version")).ok()?.trim().to_string();
        (ready.join("shogai.deb").is_file() && ready.join("update.json").is_file()).then_some(version)
    }

    /// Nothing: a password window after the user has quit would be a surprise.
    pub fn on_quit(&self) -> Option<String> {
        None
    }

    pub fn previous(&self) -> Option<String> {
        None
    }

    /// Asks for the password and installs the version in ready/. The server must be stopped.
    pub fn install(&self) -> Result<String, String> {
        let version = self.ready().ok_or("no version is waiting")?;
        let ready = self.dir.join("ready");
        let mut command = Command::new("/usr/bin/pkexec");
        command
            .arg("--disable-internal-agent") // it would ask in a terminal
            .arg(self.app.join("install-update"))
            .arg(ready.join("shogai.deb"))
            .arg(ready.join("update.json"))
            .stdin(Stdio::null());
        crate::unblock_signals_in_child(&mut command);
        let done = command.output().map_err(|e| format!("Ubuntu could not ask for a password ({e})."))?;
        if done.status.success() {
            return Ok(version);
        }
        let failure = failure(done.status.code(), &String::from_utf8_lossy(&done.stderr));
        let step = match failure.next {
            Next::TryAgain => return Err(failure.reason),
            Next::ByHand => "install",
            Next::DownloadAgain => "download",
        };
        let _ = fs::write(self.dir.join("failed"), format!("{step} {version}\n{}\n", failure.reason));
        Err(failure.reason)
    }

    /// What to tell the user about an install that failed; nothing when they closed the password window.
    pub fn advice(&self, reason: &str) -> Option<String> {
        (reason != CLOSED).then(|| format!("{reason}\n\nNothing else changed. Settings ▸ Updates has the new version."))
    }

    pub fn go_back(&self) -> Result<String, String> {
        Err("the previous version is not kept".into())
    }

    pub fn keep(&self) {}

    /// Opens the installed app as soon as this process has ended: two can't use one data folder.
    pub fn open_after_quit(&self) -> io::Result<()> {
        let mut command = Command::new("/bin/sh");
        command
            .args(["-c", r#"while kill -0 "$1" 2> /dev/null; do sleep 0.1; done; exec "$2""#, "sh"])
            .arg(std::process::id().to_string())
            .arg(self.app.join("shogai"))
            .env_remove("DESKTOP_STARTUP_ID") // this window's, used already
            .env_remove("XDG_ACTIVATION_TOKEN")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .process_group(0);
        crate::unblock_signals_in_child(&mut command);
        command.spawn().map(drop)
    }
}

/// What can be done about an install that failed.
#[derive(Debug, PartialEq)]
enum Next {
    TryAgain,
    DownloadAgain,
    ByHand,
}

struct Failure {
    reason: String,
    next: Next,
}

/// Why pkexec, or the install-update it ran, failed. pkexec's own statuses are 126 (the password window was closed) and
/// 127 (anything else); install-update's are those of backend/shogai/install_update.py.
fn failure(status: Option<i32>, errors: &str) -> Failure {
    let line = errors.lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("The installation stopped.").trim();
    let (reason, next) = match status {
        Some(126) => (CLOSED, Next::TryAgain),
        Some(127) if errors.contains("Not authorized") => {
            ("Ubuntu did not allow it: that takes an administrator's password.", Next::TryAgain)
        }
        Some(127) if errors.contains("No authentication agent") => ("Ubuntu could not ask for a password.", Next::ByHand),
        Some(NOT_PUBLISHED) => (line, Next::DownloadAgain),
        Some(TRY_LATER) => (line, Next::TryAgain),
        _ => (line, Next::ByHand),
    };
    Failure { reason: reason.to_string(), next }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_request_counts_once_and_only_with_a_whole_package() {
        let dir = std::env::temp_dir().join(format!("shogai-update-ubuntu-{}", std::process::id()));
        let ready = dir.join("ready");
        fs::create_dir_all(&ready).unwrap();
        let updates = Updates::new(dir.clone(), "/opt/shogai".into());
        fs::write(ready.join("version"), "0.4.0\n").unwrap();
        fs::write(ready.join("update.json"), "{}").unwrap();
        fs::write(dir.join("restart"), "0.4.0\n").unwrap();
        assert!(!updates.requested() && !dir.join("restart").exists()); // no package

        fs::write(ready.join("shogai.deb"), "a package").unwrap();
        assert!(!updates.requested()); // the user did not ask again
        fs::write(dir.join("restart"), "0.4.0\n").unwrap();
        assert!(updates.requested() && !updates.requested());
        assert_eq!((updates.ready().as_deref(), updates.on_quit()), (Some("0.4.0"), None));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn only_a_refusal_is_called_one() {
        // As polkit 127 words them.
        let refused = failure(Some(127), "Error executing command as another user: Not authorized\n\nThis incident has been reported.\n");
        assert!(refused.reason.contains("did not allow it") && refused.next == Next::TryAgain);
        let no_agent = failure(Some(127), "Error executing command as another user: No authentication agent found.\n");
        assert!(no_agent.reason.contains("could not ask") && no_agent.next == Next::ByHand);
        let broken = failure(Some(127), "Error accessing /install-update: No such file or directory\n");
        assert!(broken.reason.contains("/install-update") && broken.next == Next::ByHand);
        assert_eq!(failure(Some(126), "Request dismissed\n").reason, CLOSED);
        let busy = failure(Some(75), "Another program is installing software. Try again in a few minutes.\n");
        assert!(busy.reason.starts_with("Another program") && busy.next == Next::TryAgain);
        assert_eq!(failure(Some(65), "It is not the published one.\n").next, Next::DownloadAgain);
        assert_eq!((failure(Some(1), "apt said: broken\n").next, failure(None, "").next), (Next::ByHand, Next::ByHand));
    }

    #[test]
    fn closing_the_password_window_is_no_error() {
        let updates = Updates::new("/nowhere".into(), "/opt/shogai".into());
        assert_eq!(updates.advice(CLOSED), None);
        assert!(updates.advice("The disk is full.").unwrap().starts_with("The disk is full."));
    }
}
