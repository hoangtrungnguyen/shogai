//! Where the app keeps its data: SHOGAI_DATA_DIR, else the folder chosen with File > Change Data Folder…, else
//! ~/Library/Application Support/Shogai/data (Ubuntu: ~/.local/share/shogai/data). The choice is one line, the
//! folder's path, in data-folder.txt beside that default: outside the data, so an import or a backup never carries it
//! to another computer.

use std::ffi::OsStr;
use std::fs::{self, DirBuilder, OpenOptions};
use std::io::{ErrorKind, Write};
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

/// The folder made in a chosen folder that already holds other things.
const NAME: &str = "Shogai";
/// A folder with only these is empty (as IGNORED in backend/shogai/datafolder.py).
const IGNORED: [&str; 3] = [".DS_Store", ".localized", ".shogai-copy"];

pub struct DataFolder {
    default: PathBuf,
    choice: PathBuf,
    fixed: bool,
    current: Mutex<PathBuf>,
}

impl DataFolder {
    /// `own` is the app's own folder (Application Support/Shogai), `fixed` the value of SHOGAI_DATA_DIR.
    pub fn find(own: &Path, fixed: Option<PathBuf>) -> Self {
        let (default, choice) = (own.join("data"), own.join("data-folder.txt"));
        let is_fixed = fixed.is_some();
        let current = fixed.unwrap_or_else(|| match fs::read(&choice) {
            Ok(line) => PathBuf::from(OsStr::from_bytes(line.strip_suffix(b"\n").unwrap_or(&line))),
            Err(e) if e.kind() == ErrorKind::NotFound => default.clone(),
            // Not the default: it would show another database than the one chosen. `ready` reports it.
            Err(_) => PathBuf::new(),
        });
        DataFolder { default, choice, fixed: is_fixed, current: Mutex::new(current) }
    }

    pub fn path(&self) -> PathBuf {
        self.current.lock().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn default_path(&self) -> &Path {
        &self.default
    }

    /// Whether SHOGAI_DATA_DIR sets the folder, so that a choice would not apply.
    pub fn is_fixed(&self) -> bool {
        self.fixed
    }

    /// Whether the folder in use was chosen in the app.
    pub fn is_chosen(&self) -> bool {
        !self.fixed && self.path() != self.default
    }

    /// The data folder, there and usable. The default one is created if missing, readable only by you: it holds
    /// personal data. A chosen one never is: when its disk is not connected, an empty database must not take its place.
    pub fn ready(&self) -> Result<PathBuf, String> {
        let path = self.path();
        if !self.is_chosen() {
            create_private(&path)?;
        } else if !path.is_absolute() {
            return Err(format!(
                "{} does not name a folder. Choose your data folder with File ▸ Change Data Folder…",
                self.choice.display()
            ));
        } else if !is_data(&path) {
            return Err(format!(
                "your data folder, {}, is not there. If it is on another disk, connect it; if you moved it, choose it \
                 with File ▸ Change Data Folder…",
                path.display()
            ));
        }
        Ok(path)
    }

    /// Uses `folder` from now on, and at the next launches.
    pub fn change(&self, folder: &Path) -> Result<(), String> {
        let failed = |e: std::io::Error| format!("cannot save the choice in {}: {e}", self.choice.display());
        let folder = if real(folder) == real(&self.default) { self.default.clone() } else { folder.to_path_buf() };
        if folder == self.default {
            match fs::remove_file(&self.choice) {
                Err(e) if e.kind() != ErrorKind::NotFound => return Err(failed(e)),
                _ => {}
            }
        } else {
            create_private(self.choice.parent().unwrap_or(Path::new("/")))?;
            let partial = self.choice.with_extension("partial");
            let mut line = folder.as_os_str().as_bytes().to_vec();
            line.push(b'\n');
            OpenOptions::new()
                .write(true)
                .create(true)
                .truncate(true)
                .mode(0o600)
                .open(&partial)
                .and_then(|mut file| file.write_all(&line).and_then(|()| file.sync_all()))
                .and_then(|()| fs::rename(&partial, &self.choice))
                .map_err(failed)?;
        }
        *self.current.lock().unwrap_or_else(|e| e.into_inner()) = folder;
        Ok(())
    }
}

/// Creates a folder for personal data (and the app's own folder around it), readable only by you.
pub fn create_private(folder: &Path) -> Result<(), String> {
    DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(folder)
        .map_err(|e| format!("cannot create {}: {e}", folder.display()))
}

fn real(path: &Path) -> PathBuf {
    path.canonicalize().unwrap_or_else(|_| path.to_path_buf())
}

fn is_data(folder: &Path) -> bool {
    folder.join("people").is_dir()
}

/// Whether `folder` is missing or holds nothing.
fn is_empty(folder: &Path) -> bool {
    match fs::read_dir(folder) {
        Ok(mut entries) => entries.all(|e| e.is_ok_and(|e| IGNORED.iter().any(|name| e.file_name() == *name))),
        Err(e) => e.kind() == ErrorKind::NotFound,
    }
}

/// The data folder someone means by `folder`: itself, or its data/ when they picked a source checkout (as
/// backend/shogai/datafolder.py's find_data).
pub fn data_in(folder: &Path) -> Option<PathBuf> {
    [folder.to_path_buf(), folder.join("data")].into_iter().find(|f| is_data(f))
}

/// What choosing a folder in File > Change Data Folder… means.
#[derive(Debug, PartialEq)]
pub enum Choice {
    /// The data folder in use already.
    Current,
    /// Inside the data folder in use, or around it.
    Nested,
    /// It holds other things, and so does the folder "Shogai" in it.
    Taken(PathBuf),
    /// A Shōgai data folder: use it as it is.
    Use(PathBuf),
    /// Copy the data in use here: the folder itself if it is empty, else a new folder "Shogai" in it.
    Copy(PathBuf),
}

pub fn understand(folder: &Path, current: &Path) -> Choice {
    let (folder, current) = (real(folder), real(current));
    let own = folder.join(NAME);
    if let Some(found) = data_in(&folder).or_else(|| is_data(&own).then(|| own.clone())) {
        let found = real(&found);
        return if found == current {
            Choice::Current
        } else if found.starts_with(&current) || current.starts_with(&found) {
            Choice::Nested
        } else {
            Choice::Use(found)
        };
    }
    if folder.starts_with(&current) {
        return Choice::Nested;
    }
    let target = if is_empty(&folder) { folder } else { own };
    if is_empty(&target) { Choice::Copy(target) } else { Choice::Taken(target) }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use std::sync::atomic::{AtomicU32, Ordering};

    /// An empty folder of its own for one test, removed at its end.
    struct Temp(PathBuf);

    impl Temp {
        fn new() -> Self {
            static NEXT: AtomicU32 = AtomicU32::new(0);
            let name = format!("shogai-folder-test-{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::SeqCst));
            let path = std::env::temp_dir().join(name);
            fs::create_dir(&path).unwrap();
            Temp(path.canonicalize().unwrap())
        }

        fn data(&self, name: &str) -> PathBuf {
            let folder = self.0.join(name);
            fs::create_dir_all(folder.join("people/an")).unwrap();
            folder
        }

        fn folder(&self, name: &str) -> PathBuf {
            let folder = self.0.join(name);
            fs::create_dir_all(&folder).unwrap();
            folder
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn the_choice_lasts_until_the_default_is_chosen_again() {
        let temp = Temp::new();
        let own = temp.0.join("Application Support/Shogai");
        let folder = DataFolder::find(&own, None);
        assert_eq!(folder.ready().unwrap(), own.join("data")); // created
        assert_eq!(fs::metadata(own.join("data")).unwrap().permissions().mode() & 0o777, 0o700);
        assert!(!folder.is_chosen());

        let other = temp.data("Đĩa ngoài/Shogai");
        folder.change(&other).unwrap();
        assert_eq!(folder.path(), other); // at once
        let next = DataFolder::find(&own, None);
        assert_eq!(next.ready().unwrap(), other); // and at the next launch
        assert!(next.is_chosen());

        next.change(&own.join("data")).unwrap();
        assert!(!own.join("data-folder.txt").exists());
        assert_eq!(DataFolder::find(&own, None).path(), own.join("data"));
    }

    #[test]
    fn a_chosen_folder_that_is_gone_is_never_replaced_by_an_empty_one() {
        let temp = Temp::new();
        let (own, disk) = (temp.0.join("own"), temp.data("disk/Shogai"));
        DataFolder::find(&own, None).change(&disk).unwrap();
        fs::remove_dir_all(temp.0.join("disk")).unwrap(); // unplugged
        let folder = DataFolder::find(&own, None);
        assert!(folder.ready().unwrap_err().contains("is not there"));
        assert!(!disk.exists());
        fs::create_dir_all(&disk).unwrap(); // a mount point left behind, with nothing in it
        assert!(folder.ready().is_err());

        fs::write(own.join("data-folder.txt"), "").unwrap();
        assert!(DataFolder::find(&own, None).ready().unwrap_err().contains("does not name a folder"));
    }

    #[test]
    fn the_environment_wins_over_the_choice() {
        let temp = Temp::new();
        let own = temp.0.join("own");
        DataFolder::find(&own, None).change(&temp.data("chosen")).unwrap();
        let folder = DataFolder::find(&own, Some(temp.0.join("env")));
        assert_eq!(folder.ready().unwrap(), temp.0.join("env")); // created, as before
        assert!(folder.is_fixed() && !folder.is_chosen());
    }

    #[test]
    fn an_empty_folder_gets_the_data_and_a_used_one_a_folder_in_it() {
        let temp = Temp::new();
        let current = temp.data("own/data");
        let empty = temp.folder("empty");
        fs::write(empty.join(".DS_Store"), "").unwrap();
        assert_eq!(understand(&empty, &current), Choice::Copy(empty));

        let used = temp.folder("Documents");
        fs::write(used.join("letter.txt"), "mine").unwrap();
        assert_eq!(understand(&used, &current), Choice::Copy(used.join("Shogai")));
        fs::create_dir(used.join("Shogai")).unwrap();
        fs::write(used.join("Shogai/letter.txt"), "mine").unwrap();
        assert_eq!(understand(&used, &current), Choice::Taken(used.join("Shogai")));
    }

    #[test]
    fn a_data_folder_is_used_as_it_is() {
        let temp = Temp::new();
        let current = temp.data("own/data");
        let checkout = temp.data("repo/data");
        assert_eq!(understand(&temp.0.join("repo"), &current), Choice::Use(checkout.clone()));
        assert_eq!(understand(&checkout, &current), Choice::Use(checkout));
        let moved = temp.data("Documents/Shogai");
        assert_eq!(understand(&temp.0.join("Documents"), &current), Choice::Use(moved));
    }

    #[test]
    fn the_folder_in_use_is_not_chosen_again() {
        let temp = Temp::new();
        let current = temp.data("own/data");
        assert_eq!(understand(&current, &current), Choice::Current);
        assert_eq!(understand(&temp.0.join("own"), &current), Choice::Current);
        assert_eq!(understand(&current.join("people/an"), &current), Choice::Nested);
        fs::create_dir(temp.0.join("people")).unwrap(); // a data folder around the one in use
        assert_eq!(understand(&temp.0, &current), Choice::Nested);
    }
}
