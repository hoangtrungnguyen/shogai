//! Puts a new version of the app in place. The backend finds, downloads and checks it (backend/shogai/updates.py) and
//! leaves it in <updates>/ready/Shogai.app. Swapping it with the installed app needs the server stopped, so the shell
//! does that: when the user presses Restart to update (the backend writes <updates>/restart), or else when they quit.
//!
//! The swap is a single rename (RENAME_SWAP), so a whole app is in place at every moment, even if the Mac loses power.
//! The old version is kept in <updates>/previous until the new one's server has answered; if it never does, the user
//! can go back to it. <updates>/failed tells the backend what went wrong: "install <version>" (macOS refused the swap,
//! so the user installs that version by hand) or "start <version>" (it was taken back, so it is not offered again).

use std::ffi::CString;
use std::fs::{self, File};
use std::io;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::SystemTime;
use std::{env, thread};

const APP: &str = "Shogai.app";

pub struct Updates {
    dir: PathBuf,
    app: PathBuf, // the installed app: the one this program runs from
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
        version(&self.dir.join("ready").join(APP))
    }

    /// The version to install when the user quits: the one that waits.
    pub fn on_quit(&self) -> Option<String> {
        self.ready()
    }

    /// The version this one replaced, until `keep` has been called.
    pub fn previous(&self) -> Option<String> {
        version(&self.dir.join("previous").join(APP))
    }

    /// Swaps the version in ready/ with the installed one, which moves to previous/. The server must be stopped.
    pub fn install(&self) -> Result<String, String> {
        let (ready, previous) = (self.dir.join("ready"), self.dir.join("previous"));
        let new = self.ready().ok_or("no version is waiting")?;
        let done = verify(&ready.join(APP)).and_then(|()| {
            let _ = fs::remove_dir_all(&previous);
            swap(&ready.join(APP), &self.app).map_err(|e| format!("macOS did not let Shōgai replace itself: {e}"))
        });
        if let Err(reason) = done {
            self.note("install", &new, &reason);
            let _ = fs::remove_dir_all(&ready); // or every quit would try, and fail, again
            return Err(reason);
        }
        // ready/ holds the old version now: it must not be taken for a new one.
        if fs::rename(&ready, &previous).is_err() {
            let _ = fs::remove_dir_all(&ready);
        }
        touch(&self.app);
        Ok(new)
    }

    /// What to tell the user about an install that failed.
    pub fn advice(&self, _reason: &str) -> Option<String> {
        Some("Open Settings ▸ Updates to install the new version by hand. Nothing else changed.".into())
    }

    /// Puts the previous version back in place of this one, which did not start. The server must be stopped.
    pub fn go_back(&self) -> Result<String, String> {
        let previous = self.dir.join("previous");
        let old = self.previous().ok_or("the previous version is not there any more")?;
        let failed = version(&self.app).unwrap_or_default();
        swap(&previous.join(APP), &self.app).map_err(|e| format!("macOS did not let Shōgai replace itself: {e}"))?;
        self.note("start", &failed, "");
        let _ = fs::remove_dir_all(&previous);
        touch(&self.app);
        Ok(old)
    }

    /// This version's server runs: the one before it is not needed any more. Renamed first, so that a quit in the
    /// middle of deleting it leaves nothing that `go_back` would take for a whole app.
    pub fn keep(&self) -> thread::JoinHandle<()> {
        let (previous, old) = (self.dir.join("previous"), self.dir.join("old"));
        thread::spawn(move || {
            let _ = fs::remove_dir_all(&old);
            if fs::rename(previous, &old).is_ok() {
                let _ = fs::remove_dir_all(old);
            }
        })
    }

    /// Opens the installed app as soon as this process has ended (before that, `open` would only show this one).
    pub fn open_after_quit(&self) -> io::Result<()> {
        let mut command = Command::new("/bin/sh");
        command
            .args(["-c", r#"while kill -0 "$1" 2> /dev/null; do sleep 0.1; done; shift; exec /usr/bin/open "$@""#, "sh"])
            .arg(std::process::id().to_string())
            .arg("-n");
        for setting in settings(env::vars()) {
            command.args(["--env", &setting]);
        }
        command.arg(&self.app).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).process_group(0);
        crate::unblock_signals_in_child(&mut command);
        command.spawn().map(drop)
    }

    fn note(&self, step: &str, version: &str, reason: &str) {
        let _ = fs::write(self.dir.join("failed"), format!("{step} {version}\n{reason}\n"));
    }
}

/// The settings this app was started with. `open` starts the new version with a clean environment, and it has to find
/// the same data folder. From the Finder there is only HOME.
fn settings(environment: impl Iterator<Item = (String, String)>) -> Vec<String> {
    environment
        .filter(|(name, _)| name == "HOME" || name.starts_with("SHOGAI_"))
        .map(|(name, value)| format!("{name}={value}"))
        .collect()
}

fn version(app: &Path) -> Option<String> {
    let text = fs::read_to_string(app.join("Contents/Resources/app/VERSION")).ok()?;
    Some(text.trim().to_string())
}

/// Whether the app is complete and unchanged since it was signed: the backend checked it, maybe days ago.
fn verify(app: &Path) -> Result<(), String> {
    let done = Command::new("/usr/bin/codesign").args(["--verify", "--strict", "--deep"]).arg(app).output();
    match done {
        Ok(out) if out.status.success() => Ok(()),
        Ok(out) => Err(format!("the new version is damaged ({})", String::from_utf8_lossy(&out.stderr).trim())),
        Err(e) => Err(format!("the new version could not be checked ({e})")),
    }
}

/// Exchanges two folders on the same disk, in one step.
fn swap(a: &Path, b: &Path) -> io::Result<()> {
    let (a, b) = (CString::new(a.as_os_str().as_bytes())?, CString::new(b.as_os_str().as_bytes())?);
    match unsafe { libc::renamex_np(a.as_ptr(), b.as_ptr(), libc::RENAME_SWAP) } {
        0 => Ok(()),
        _ => Err(io::Error::last_os_error()),
    }
}

/// The Finder and Launch Services look at an app again when its modification date changes.
fn touch(app: &Path) {
    let _ = File::open(app).and_then(|folder| folder.set_modified(SystemTime::now()));
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Updates in a folder of its own, with version 0.3.3 installed.
    fn setup(name: &str) -> (PathBuf, Updates) {
        let root = env::temp_dir().join(format!("shogai-update-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let updates = Updates::new(root.join("updates"), root.join("Applications").join(APP));
        make_app(&updates.app, "0.3.3");
        (root, updates)
    }

    fn make_app(app: &Path, version: &str) {
        fs::create_dir_all(app.join("Contents/MacOS")).unwrap();
        fs::create_dir_all(app.join("Contents/Resources/app")).unwrap();
        fs::copy("/usr/bin/true", app.join("Contents/MacOS/Shogai")).unwrap();
        fs::write(app.join("Contents/Resources/app/VERSION"), format!("{version}\n")).unwrap();
        fs::write(
            app.join("Contents/Info.plist"),
            r#"<?xml version="1.0"?><plist version="1.0"><dict><key>CFBundleExecutable</key><string>Shogai</string>
               <key>CFBundleIdentifier</key><string>app.shogai.test</string></dict></plist>"#,
        )
        .unwrap();
        let signed = Command::new("/usr/bin/codesign").args(["--force", "--sign", "-"]).arg(app).output().unwrap();
        assert!(signed.status.success(), "{}", String::from_utf8_lossy(&signed.stderr));
    }

    #[test]
    fn the_new_version_takes_the_place_of_the_old_one() {
        let (root, updates) = setup("install");
        make_app(&updates.dir.join("ready").join(APP), "0.4.0");
        assert!(!updates.requested());
        fs::write(updates.dir.join("restart"), "0.4.0\n").unwrap();
        assert!(updates.requested() && !updates.requested()); // once

        assert_eq!(updates.install().unwrap(), "0.4.0");
        assert_eq!(version(&updates.app).as_deref(), Some("0.4.0"));
        assert_eq!((updates.ready(), updates.previous().as_deref()), (None, Some("0.3.3")));
        verify(&updates.app).unwrap();
        assert!(updates.install().is_err()); // nothing is waiting: the old version must not come back
        assert_eq!(version(&updates.app).as_deref(), Some("0.4.0"));
        updates.keep().join().unwrap();
        assert_eq!(updates.previous(), None);
        assert_eq!(fs::read_dir(&updates.dir).unwrap().count(), 0); // nothing left behind
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_version_that_does_not_start_is_taken_back() {
        let (root, updates) = setup("back");
        make_app(&updates.dir.join("ready").join(APP), "0.4.0");
        updates.install().unwrap();
        assert_eq!(updates.go_back().unwrap(), "0.3.3");
        assert_eq!(version(&updates.app).as_deref(), Some("0.3.3"));
        assert_eq!((updates.ready(), updates.previous()), (None, None));
        assert!(fs::read_to_string(updates.dir.join("failed")).unwrap().starts_with("start 0.4.0\n"));
        assert!(updates.go_back().is_err());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_damaged_version_is_not_installed() {
        let (root, updates) = setup("damaged");
        let ready = updates.dir.join("ready").join(APP);
        make_app(&ready, "0.4.0");
        fs::write(ready.join("Contents/Resources/app/VERSION"), "0.4.1\n").unwrap(); // after it was signed
        assert!(updates.install().unwrap_err().contains("damaged"));
        assert_eq!(version(&updates.app).as_deref(), Some("0.3.3"));
        assert_eq!(updates.ready(), None); // not tried again on the next quit
        assert!(fs::read_to_string(updates.dir.join("failed")).unwrap().starts_with("install 0.4.1\n"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn a_refused_swap_leaves_the_installed_version_alone() {
        use std::os::unix::fs::PermissionsExt;
        let (root, updates) = setup("refused");
        make_app(&updates.dir.join("ready").join(APP), "0.4.0");
        let folder = updates.app.parent().unwrap();
        fs::set_permissions(folder, fs::Permissions::from_mode(0o555)).unwrap();
        let refused = updates.install();
        fs::set_permissions(folder, fs::Permissions::from_mode(0o755)).unwrap();
        assert!(refused.unwrap_err().contains("did not let Shōgai replace itself"));
        assert_eq!(version(&updates.app).as_deref(), Some("0.3.3"));
        assert!(fs::read_to_string(updates.dir.join("failed")).unwrap().starts_with("install 0.4.0\n"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn the_new_version_gets_the_settings_of_the_old_one_and_nothing_else() {
        let environment = [("HOME", "/Users/me"), ("SHOGAI_DATA_DIR", "/Volumes/x y/data"), ("PATH", "/bin"), ("AWS_KEY", "k")];
        let kept = settings(environment.into_iter().map(|(k, v)| (k.to_string(), v.to_string())));
        assert_eq!(kept, ["HOME=/Users/me", "SHOGAI_DATA_DIR=/Volumes/x y/data"]);
    }
}
