//! Shōgai's macOS app (TSK-009.3) and Ubuntu app. It starts the backend bundled with it (its own Python, in
//! Contents/Resources; see scripts/macos-app.sh and scripts/ubuntu-app.sh) on 127.0.0.1, shows the UI that backend serves in a WebKit window, and on quit stops the
//! backend, which stops the local model (llama-server) it started, giving running jobs SHOGAI_SHUTDOWN_GRACE seconds
//! to finish.
//!
//! The window shows the backend's own page, http://127.0.0.1:47800/, so the UI is the same as in a browser. The port
//! is fixed because WebKit keeps the UI's saved chats per origin; if another program holds it, a free port is used
//! for that run. Links to other sites open in the default browser. Data: SHOGAI_DATA_DIR, else the folder chosen with
//! File > Change Data Folder… (data_folder.rs), else ~/Library/Application Support/Shogai/data, outside the app, so
//! updates and reinstalls leave it alone; backups in backups/ there (SHOGAI_BACKUP_PATH). File > Import Data Folder…
//! replaces the data with a copy of another data folder, after a backup (backend/shogai/datafolder.py). The local
//! model is downloaded into models/ there (SHOGAI_MODELS_DIR) from the setup screen the UI shows while it is missing.
//! A new version of the app, which the backend downloads into updates/ there (SHOGAI_UPDATES_DIR), is put in place
//! here (update.rs). Log: ~/Library/Logs/Shogai/shogai.log (the previous run's is kept as shogai.previous.log).
//!
//! On Linux the same folders are in ~/.local/share/shogai and the log is ~/.local/state/shogai/shogai.log
//! (XDG_DATA_HOME, XDG_STATE_HOME). A new version is a package there, which apt installs (update_ubuntu.rs).

mod data_folder;
#[cfg_attr(target_os = "macos", path = "appkit.rs")]
#[cfg_attr(target_os = "linux", path = "gtk.rs")]
mod native;
#[cfg_attr(target_os = "linux", path = "update_ubuntu.rs")]
mod update;

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError, Sender};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};
use std::{env, thread};

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::webview::{DownloadEvent, NewWindowResponse, PageLoadEvent};
#[cfg(target_os = "linux")]
use tauri::webview::{PermissionKind, PermissionResponse};
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent, Wry};

use data_folder::{Choice, DataFolder, data_in};
use update::Updates;

const APP_PORT: u16 = 47800;
// The app's own local model (llama-server), not 8095: a llama-server the user runs there (Homebrew, local-llm.sh)
// would be taken for the app's, shown as running and stopped by its Stop button (TSK-009.9).
const LOCAL_LLM_URL: &str = "http://127.0.0.1:47801/v1";

/// Settings the app gives its backend unless they are already set in its environment (the checks set some).
const BACKEND_DEFAULTS: &[(&str, &str)] = &[
    ("SHOGAI_PUBLIC_PROFILE", "off"), // no About me and no public page in the app for now
    ("SHOGAI_PUBLIC_PORT", "0"), // the public listener stays off unless asked for
    ("SHOGAI_LOCAL_LLM_URL", LOCAL_LLM_URL), // the checks pass a port of their own
];

const START_TIMEOUT: Duration = Duration::from_secs(90);
const DEFAULT_GRACE: f64 = 240.0; // as in backend/shogai/config.py
const SPLASH: &str = "tauri://localhost/index.html";

// window.open() in the UI (the Google Calendar button) reports a blocked tab when it returns null. The app hands the
// address to the default browser (on_new_window below) and WebKit returns null, so report the tab as opened.
const OPEN_SHIM: &str = r#"(() => {
  const open = window.open.bind(window);
  window.open = (...args) => open(...args) ?? { closed: false, opener: null, close() {}, focus() {}, blur() {} };
})();"#;

// Shōgai > Check for Updates… (Help, on Ubuntu): the UI answers it (frontend/src/updateState.tsx).
const CHECK_UPDATES: &str = "window.dispatchEvent(new CustomEvent('shogai:check-updates'))";

static LOG: OnceLock<Mutex<File>> = OnceLock::new();

fn log(message: impl AsRef<str>) {
    let line = format!("{} [app] {}\n", timestamp(), message.as_ref());
    match LOG.get() {
        Some(file) => {
            let mut file = file.lock().unwrap_or_else(|e| e.into_inner());
            let _ = file.write_all(line.as_bytes());
        }
        None => eprint!("{line}"),
    }
}

fn timestamp() -> String {
    let mut now: libc::time_t = 0;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    let mut buf = [0u8; 32];
    let len = unsafe {
        libc::time(&mut now);
        libc::localtime_r(&now, &mut tm);
        libc::strftime(buf.as_mut_ptr().cast(), buf.len(), c"%Y-%m-%d %H:%M:%S".as_ptr(), &tm)
    };
    String::from_utf8_lossy(&buf[..len]).into_owned()
}

/// Where the app's parts and files are.
#[derive(Clone)]
struct Paths {
    version: String,
    python: PathBuf,
    llama_server: PathBuf,
    data: Arc<DataFolder>,
    backups: PathBuf,
    models: PathBuf,
    updates: PathBuf,
    app: PathBuf, // Shogai.app itself; /opt/shogai
    #[cfg(target_os = "linux")]
    webview: PathBuf, // what WebKit keeps for the UI, such as saved chats
    log: PathBuf,
}

impl Paths {
    fn find() -> Result<Self, String> {
        let exe = env::current_exe().map_err(|e| format!("cannot find this program: {e}"))?;
        let resources = resources_of(&exe)
            .and_then(|r| r.canonicalize().ok())
            .filter(|r| r.join("python").is_dir())
            .ok_or("the app's python folder is missing: run the built app (scripts/macos-app.sh or \
                    scripts/ubuntu-app.sh), not this binary alone")?;
        let home = PathBuf::from(env::var_os("HOME").ok_or("HOME is not set")?);
        let (own, log) = own_folders(&home);
        let set = |name: &str| env::var_os(name).filter(|d| !d.is_empty()).map(PathBuf::from);
        Ok(Paths {
            version: fs::read_to_string(resources.join("app/VERSION")).unwrap_or_default().trim().to_string(),
            python: resources.join("python/bin/python3"),
            llama_server: resources.join("app/bin/llama-server"),
            data: Arc::new(DataFolder::find(&own, set("SHOGAI_DATA_DIR"))),
            backups: set("SHOGAI_BACKUP_PATH").unwrap_or_else(|| own.join("backups")),
            models: set("SHOGAI_MODELS_DIR").unwrap_or_else(|| own.join("models")),
            updates: set("SHOGAI_UPDATES_DIR").unwrap_or_else(|| own.join("updates")),
            app: app_of(&resources),
            #[cfg(target_os = "linux")]
            webview: own.join("webview"),
            log,
        })
    }
}

/// The folder with python/ and app/: Contents/Resources, for Contents/MacOS/Shogai.
#[cfg(target_os = "macos")]
fn resources_of(exe: &Path) -> Option<PathBuf> {
    exe.parent().and_then(Path::parent).map(|contents| contents.join("Resources"))
}

/// The folder with python/ and app/: the one this program is in.
#[cfg(target_os = "linux")]
fn resources_of(exe: &Path) -> Option<PathBuf> {
    exe.parent().map(Path::to_path_buf)
}

/// What an update replaces: Shogai.app, for Shogai.app/Contents/Resources.
#[cfg(target_os = "macos")]
fn app_of(resources: &Path) -> PathBuf {
    resources.ancestors().nth(2).unwrap_or(resources).to_path_buf()
}

/// What an update replaces: the folder with python/ and app/.
#[cfg(target_os = "linux")]
fn app_of(resources: &Path) -> PathBuf {
    resources.to_path_buf()
}

/// The app's own folder in `home`, and its log file.
#[cfg(target_os = "macos")]
fn own_folders(home: &Path) -> (PathBuf, PathBuf) {
    (home.join("Library/Application Support/Shogai"), home.join("Library/Logs/Shogai/shogai.log"))
}

/// The app's own folder in `home`, and its log file.
#[cfg(target_os = "linux")]
fn own_folders(home: &Path) -> (PathBuf, PathBuf) {
    let base = |name: &str, default: &str| {
        env::var_os(name).map(PathBuf::from).filter(|p| p.is_absolute()).unwrap_or_else(|| home.join(default))
    };
    (base("XDG_DATA_HOME", ".local/share").join("shogai"), base("XDG_STATE_HOME", ".local/state").join("shogai/shogai.log"))
}

fn open_log(path: &Path) -> Result<File, String> {
    let dir = path.parent().unwrap_or(Path::new("."));
    fs::create_dir_all(dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    let _ = fs::rename(path, path.with_file_name("shogai.previous.log"));
    OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|e| format!("cannot write {}: {e}", path.display()))
}

/// The fixed app port, or a free one if another program holds it (SHOGAI_PORT overrides the fixed one).
fn pick_port() -> u16 {
    let wanted = env::var("SHOGAI_PORT").ok().and_then(|p| p.trim().parse().ok()).unwrap_or(APP_PORT);
    if TcpListener::bind(("127.0.0.1", wanted)).is_ok() {
        return wanted;
    }
    let port = TcpListener::bind(("127.0.0.1", 0)).and_then(|l| l.local_addr()).map_or(wanted, |a| a.port());
    log(format!(
        "Port {wanted} is in use by another program; using {port} this time (chats saved in the UI stay with port {wanted})."
    ));
    port
}

/// `python3 -m shogai <args>` from the bundle, for the app's data folder. Creates the default one (and the app's own
/// folder around it); fails if a chosen one is not there.
fn python(paths: &Paths, args: &[&str]) -> Result<Command, String> {
    let data = paths.data.ready()?;
    let mut command = Command::new(&paths.python);
    // -I: ignore PYTHON* variables and the user's site-packages; -B: never write into the signed bundle;
    // -u: log lines reach the log file at once.
    command
        .args(["-I", "-B", "-u", "-m", "shogai"])
        .args(args)
        .current_dir(&data)
        .env("SHOGAI_DATA_DIR", &data)
        .env("SHOGAI_BACKUP_PATH", &paths.backups)
        .env("SHOGAI_MODELS_DIR", &paths.models) // the local model, downloaded on first launch (TSK-009.5)
        .env("SHOGAI_UPDATES_DIR", &paths.updates)
        .env("SHOGAI_DESKTOP", "1")
        .stdin(Stdio::null());
    unblock_signals_in_child(&mut command);
    Ok(command)
}

fn start_backend(paths: &Paths, port: u16, log_file: &File) -> Result<Child, String> {
    let output = || log_file.try_clone().map(Stdio::from).map_err(|e| e.to_string());
    let mut command = python(paths, &[])?;
    command
        .env("SHOGAI_HOST", "127.0.0.1") // never another interface: port 8000's API has no login
        .env("SHOGAI_PORT", port.to_string())
        .env("SHOGAI_PARENT_PID", std::process::id().to_string())
        .stdout(output()?)
        .stderr(output()?)
        .process_group(0);
    for &(name, value) in BACKEND_DEFAULTS {
        if env::var_os(name).is_none() {
            command.env(name, value);
        }
    }
    command.spawn().map_err(|e| format!("cannot start {}: {e}", paths.python.display()))
}

/// `python -m shogai import FOLDER` (replaces the data folder with a copy of FOLDER after backing it up) or `copy
/// FOLDER` (copies the data folder there). The server must be stopped. Returns what to tell the user.
fn data_command(paths: &Paths, name: &str, folder: &Path) -> Result<String, String> {
    log(format!("Data folder: {name} starting."));
    let started = Instant::now();
    let output = python(paths, &[name]).and_then(|mut command| {
        command.arg(folder).output().map_err(|e| format!("cannot start {}: {e}", paths.python.display()))
    });
    let result = match output {
        Ok(out) if out.status.success() => Ok(String::from_utf8_lossy(&out.stdout).trim().to_string()),
        Ok(out) => {
            let error = String::from_utf8_lossy(&out.stderr);
            let last = error.lines().rev().find(|line| !line.trim().is_empty()).unwrap_or("");
            Err(if last.is_empty() { format!("The {name} failed ({}).", out.status) } else { last.to_string() })
        }
        Err(e) => Err(format!("The {name} failed: {e}")),
    };
    // Its messages give counts and folders, never a file or person's name.
    let (outcome, message) = match &result {
        Ok(message) => ("done", message),
        Err(message) => ("failed", message),
    };
    log(format!("Data folder: {name} {outcome} after {:.1} s: {}", started.elapsed().as_secs_f64(),
                message.replace('\n', " ")));
    result
}

/// Uses `folder` as the data folder from now on, with a copy of the data in it first if `copy`. The server must be
/// stopped. The old folder is left as it is. Returns what to tell the user.
fn change_data_folder(paths: &Paths, folder: &Path, copy: bool) -> Result<String, String> {
    let old = paths.data.path();
    let report = if copy {
        data_command(paths, "copy", folder)?
    } else if old.is_dir() {
        format!("Shōgai now uses {}.\nThe old folder {} is unchanged.", folder.display(), old.display())
    } else {
        format!("Shōgai now uses {}.", folder.display())
    };
    paths.data.change(folder).inspect_err(|e| log(e))?;
    #[cfg(target_os = "linux")]
    native::data_changed(folder);
    log(format!("Data folder changed; data in {}.", folder.display()));
    Ok(report)
}

/// What the backend on `port` answers at /api/health, if it does.
fn health(port: u16) -> Option<String> {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let mut stream = TcpStream::connect_timeout(&address, Duration::from_millis(500)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    stream.write_all(b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n").ok()?;
    let mut reply = String::new();
    let _ = stream.read_to_string(&mut reply);
    (reply.split_whitespace().nth(1) == Some("200")).then_some(reply)
}

fn healthy(port: u16) -> bool {
    health(port).is_some_and(|reply| reply.contains("\"ok\":true"))
}

/// Whether the backend is adding files or running a job, which stopping it could cut short. Not if it does not answer:
/// a data folder that is gone must still be changeable.
fn adding(port: u16) -> bool {
    health(port).is_some_and(|reply| reply.contains("\"busy\":true"))
}

fn show_failure(app: &AppHandle, message: &str) {
    log(message);
    let mut url = Url::parse(SPLASH).expect("valid URL");
    url.set_fragment(Some(&format!("failed={}", encode(message))));
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.navigate(url);
    }
}

fn show_busy(app: &AppHandle, message: &str) {
    let mut url = Url::parse(SPLASH).expect("valid URL");
    url.set_fragment(Some(&format!("busy={}", encode(message))));
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.navigate(url);
    }
}

fn encode(text: &str) -> String {
    text.bytes()
        .map(|b| match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => (b as char).to_string(),
            _ => format!("%{b:02X}"),
        })
        .collect()
}

/// What the window and the menu ask of the server's supervisor.
enum Request {
    Quit,
    Import(PathBuf),
    ChangeFolder { folder: PathBuf, copy: bool },
    GoBack, // to the version before this one, which did not start
}

/// While the supervisor imports data or changes the data folder.
static BUSY: AtomicBool = AtomicBool::new(false);

/// Runs the backend until a quit: shows its UI once it answers, a failure page if it does not start or stops, and on
/// quit stops it (and any llama-server of this app left behind), then lets AppKit quit. An import or a change of data
/// folder stops the backend, runs, and starts it again. An update stops it, puts the new version in place and quits,
/// and the new version opens; one the user has not restarted for goes in when they quit.
fn supervise(
    app: AppHandle,
    paths: Paths,
    port: u16,
    log_file: File,
    requests: mpsc::Receiver<Request>,
    go_back: Sender<Request>,
) {
    let updates = Updates::new(paths.updates.clone(), paths.app.clone());
    updates.requested(); // drops a request left by a run that was killed
    // This version's server never answered. If this is an update, the version before it is still there.
    let not_started = |app: &AppHandle, message: &str| {
        show_failure(app, message);
        if let Some(previous) = updates.previous() {
            let go_back = go_back.clone();
            let answer = move |yes| {
                if yes {
                    let _ = go_back.send(Request::GoBack);
                }
            };
            if hidden() {
                return answer(true);
            }
            let details = format!("You can go back to version {previous}. Your data stays as it is.");
            native::ask(format!("Shōgai {} did not start", paths.version), details, "Go Back", answer);
        }
    };
    let launch = |app: &AppHandle| {
        if let Err(e) = paths.data.ready() {
            show_failure(app, &format!("Shōgai's server did not start: {e}")); // going back a version would not help
            return None;
        }
        match start_backend(&paths, port, &log_file) {
            Ok(child) => {
                log(format!("Server starting (pid {}) on 127.0.0.1:{port}.", child.id()));
                Some(child)
            }
            Err(e) => {
                not_started(app, &format!("Shōgai's server did not start: {e}"));
                None
            }
        }
    };
    let stop = |backend: &mut Option<Child>, exited: Option<ExitStatus>| {
        if let Some(mut child) = backend.take() {
            if exited.is_none() {
                stop_backend(&mut child);
            }
            stop_leftovers(child.id() as i32, &paths.llama_server);
        }
    };
    let mut backend = launch(&app);
    let mut started = Instant::now();
    let mut shown = backend.is_none();
    let mut exited: Option<ExitStatus> = None;
    let mut served = false; // this version works: its server has answered
    loop {
        match requests.recv_timeout(Duration::from_millis(if shown { 500 } else { 100 })) {
            Ok(Request::Quit) | Err(RecvTimeoutError::Disconnected) => break,
            Ok(Request::Import(folder)) => {
                show_busy(&app, "Importing your data…");
                stop(&mut backend, exited);
                let (title, message) = match data_command(&paths, "import", &folder) {
                    Ok(report) => ("Import finished", report),
                    Err(e) => ("Nothing was imported", e),
                };
                backend = launch(&app);
                (started, shown, exited) = (Instant::now(), backend.is_none(), None);
                BUSY.store(false, Ordering::SeqCst);
                native::tell(title.into(), message);
                continue;
            }
            Ok(Request::ChangeFolder { folder, copy }) => {
                show_busy(&app, if copy { "Copying your data…" } else { "Changing the data folder…" });
                stop(&mut backend, exited);
                let (title, message) = match change_data_folder(&paths, &folder, copy) {
                    Ok(report) => ("Data folder changed", report),
                    Err(e) => ("The data folder was not changed", e),
                };
                backend = launch(&app);
                (started, shown, exited) = (Instant::now(), backend.is_none(), None);
                BUSY.store(false, Ordering::SeqCst);
                native::tell(title.into(), message);
                continue;
            }
            Ok(Request::GoBack) => {
                stop(&mut backend, exited);
                match updates.go_back() {
                    Ok(version) => open_again(&updates, &format!("Version {} did not start: back to {version}.", paths.version)),
                    Err(e) => native::tell("Shōgai could not go back".into(), format!("The reason: {e}.")),
                }
                continue;
            }
            Err(RecvTimeoutError::Timeout) => {}
        }
        if served && updates.requested() {
            show_busy(&app, "Updating Shōgai…");
            stop(&mut backend, exited);
            match updates.install() {
                Ok(version) => open_again(&updates, &format!("Updated from {} to {version}.", paths.version)),
                Err(e) => {
                    log(format!("Not updated: {}.", e.trim_end_matches('.')));
                    backend = launch(&app);
                    (started, shown, exited) = (Instant::now(), backend.is_none(), None);
                    if let Some(details) = updates.advice(&e) {
                        native::tell("Shōgai could not update itself".into(), details);
                    }
                }
            }
            continue;
        }
        let Some(backend) = backend.as_mut() else { continue };
        if exited.is_some() {
            continue;
        }
        if let Ok(Some(status)) = backend.try_wait() {
            exited = Some(status);
            if shown {
                show_failure(&app, &format!("Shōgai's server stopped ({status})."));
            } else {
                not_started(&app, &format!("Shōgai's server did not start ({status})."));
            }
            shown = true;
        } else if !shown && healthy(port) {
            shown = true;
            if !served {
                served = true;
                updates.keep();
            }
            log(format!("Server ready on 127.0.0.1:{port} after {:.1} s.", started.elapsed().as_secs_f64()));
            let url = Url::parse(&format!("http://127.0.0.1:{port}/")).expect("valid URL");
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.navigate(url);
            }
        } else if !shown && started.elapsed() > START_TIMEOUT {
            shown = true;
            not_started(&app, &format!("Shōgai's server did not answer within {} s.", START_TIMEOUT.as_secs()));
        }
    }
    stop(&mut backend, exited);
    if served && updates.on_quit().is_some() {
        match updates.install() {
            Ok(version) => log(format!("Updated from {} to {version}: it opens next time.", paths.version)),
            Err(e) => log(format!("Not updated: {e}.")),
        }
    }
    log("Stopped.");
    native::finish_quit();
}

/// Quits, and opens the version that was just put in place.
fn open_again(updates: &Updates, what: &str) {
    log(what);
    if let Err(e) = updates.open_after_quit() {
        log(format!("The new version has to be opened by hand: {e}"));
    }
    native::request_quit();
}

/// Run by scripts/macos-app.sh check: without a window, and with nobody to answer a question.
fn hidden() -> bool {
    env::var_os("SHOGAI_APP_HIDDEN").is_some_and(|v| v == "1")
}

fn grace() -> Duration {
    let seconds = env::var("SHOGAI_SHUTDOWN_GRACE").ok().and_then(|g| g.trim().parse::<f64>().ok());
    Duration::from_secs_f64(seconds.filter(|s| s.is_finite() && *s >= 0.0).unwrap_or(DEFAULT_GRACE))
}

/// SIGTERM, as Ctrl-C would: the backend finishes running jobs (up to SHOGAI_SHUTDOWN_GRACE) and stops the local
/// model it started. Killed if it takes 15 s longer than that.
fn stop_backend(backend: &mut Child) {
    let pid = backend.id() as i32;
    let limit = grace() + Duration::from_secs(15);
    log(format!("Stopping the server (pid {pid}; running jobs get up to {} s).", grace().as_secs()));
    unsafe { libc::kill(pid, libc::SIGTERM) };
    let start = Instant::now();
    loop {
        match backend.try_wait() {
            Ok(Some(status)) => {
                log(format!("Server stopped after {:.1} s ({status}).", start.elapsed().as_secs_f64()));
                return;
            }
            Ok(None) if start.elapsed() < limit => thread::sleep(Duration::from_millis(100)),
            _ => break,
        }
    }
    log(format!("Server still running after {} s: killing it.", limit.as_secs()));
    unsafe { libc::killpg(pid, libc::SIGKILL) };
    let _ = backend.wait();
}

/// What the backend may leave behind if it was killed: programs it started in its process group, and llama-server,
/// which runs in a session of its own. Only this app's own llama-server binary is touched.
fn stop_leftovers(group: i32, llama_server: &Path) {
    unsafe { libc::killpg(group, libc::SIGKILL) }; // the group is empty when the backend stopped normally
    let pids = || running(llama_server);
    let found = pids();
    if found.is_empty() {
        return;
    }
    log(format!("Stopping llama-server left running (pid {found:?})."));
    for pid in &found {
        unsafe { libc::kill(*pid, libc::SIGTERM) };
    }
    let start = Instant::now();
    while !pids().is_empty() && start.elapsed() < Duration::from_secs(5) {
        thread::sleep(Duration::from_millis(200));
    }
    for pid in pids() {
        unsafe { libc::kill(pid, libc::SIGKILL) };
    }
}

/// The processes that run `program`.
#[cfg(target_os = "macos")]
fn running(program: &Path) -> Vec<i32> {
    let Ok(out) = Command::new("/bin/ps").args(["-axo", "pid=,comm="]).output() else { return vec![] };
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|line| {
            let (pid, comm) = line.trim_start().split_once(' ')?;
            (Path::new(comm.trim()) == program).then(|| pid.parse().ok()).flatten()
        })
        .collect()
}

#[cfg(target_os = "linux")]
use native::running;

/// SIGTERM, SIGINT and SIGHUP (kill, Ctrl-C in a terminal) quit the app the same way Cmd+Q does. Blocked here,
/// before any thread starts, so that every thread inherits the mask and only the waiting thread receives them.
fn quit_on_signals() {
    let mut set: libc::sigset_t = unsafe { std::mem::zeroed() };
    unsafe {
        libc::sigemptyset(&mut set);
        for signal in [libc::SIGTERM, libc::SIGINT, libc::SIGHUP] {
            libc::sigaddset(&mut set, signal);
        }
        libc::pthread_sigmask(libc::SIG_BLOCK, &set, std::ptr::null_mut());
    }
    thread::spawn(move || {
        loop {
            let mut signal = 0;
            if unsafe { libc::sigwait(&set, &mut signal) } == 0 {
                log(format!("Signal {signal}: quitting."));
                native::request_quit();
            }
        }
    });
}

/// The app blocks SIGTERM, SIGINT and SIGHUP (quit_on_signals), and a child inherits blocked signals: Rust's spawn
/// does not clear them. Without this the server would ignore the SIGTERM that stops it.
fn unblock_signals_in_child(command: &mut Command) {
    unsafe {
        command.pre_exec(|| {
            let mut none: libc::sigset_t = std::mem::zeroed();
            libc::sigemptyset(&mut none);
            libc::pthread_sigmask(libc::SIG_SETMASK, &none, std::ptr::null_mut());
            Ok(())
        });
    }
}

/// The window may show the app's own pages; anything else goes to the default browser.
fn allowed_in_window(url: &Url, port: u16) -> bool {
    match url.scheme() {
        "tauri" | "about" | "blob" | "data" => true,
        "http" => url.host_str() == Some("127.0.0.1") && url.port() == Some(port),
        _ => false,
    }
}

fn open_in_browser(url: &Url) {
    if matches!(url.scheme(), "http" | "https" | "mailto" | "tel") {
        open(url.as_str());
    }
}

/// Opens a web address, or a folder, in the program the user has for it.
#[cfg(target_os = "macos")]
fn open(what: impl AsRef<std::ffi::OsStr>) {
    let _ = Command::new("/usr/bin/open").arg(what).spawn();
}

/// Shows `file` selected in the Finder.
#[cfg(target_os = "macos")]
fn reveal(file: &Path) {
    let _ = Command::new("/usr/bin/open").arg("-R").arg(file).spawn();
}

/// The user's download folder, where it is not ~/Downloads.
#[cfg(target_os = "macos")]
fn downloads() -> Option<PathBuf> {
    None
}

#[cfg(target_os = "linux")]
use native::{downloads, open, reveal};

/// ~/Downloads/<name>, or <name> (2), (3)… if taken.
fn download_path(suggested: &Path) -> PathBuf {
    let home = || env::var_os("HOME").map(PathBuf::from).unwrap_or_default().join("Downloads");
    let dir = downloads().unwrap_or_else(home);
    let _ = fs::create_dir_all(&dir); // WebKit does not, and the download would fail
    let name = suggested.file_name().map(PathBuf::from).unwrap_or_else(|| "download".into());
    let stem = name.file_stem().unwrap_or_default().to_string_lossy().into_owned();
    let ext = name.extension().map(|e| format!(".{}", e.to_string_lossy())).unwrap_or_default();
    let mut path = dir.join(&name);
    let mut n = 2;
    while path.exists() {
        path = dir.join(format!("{stem} ({n}){ext}"));
        n += 1;
    }
    path
}

/// The log line for a download: the folder only. The file's name can be a person's (a photo, a note), and the log
/// holds no personal data (TSK-009.8).
fn download_note(path: &Path) -> String {
    format!("Download into {}.", path.parent().unwrap_or(Path::new("?")).display())
}

/// Where a page came from, for the log: the server, not the page, whose path can name a person (/people/<slug>).
fn page_origin(url: &Url) -> String {
    format!("{}/", url.origin().ascii_serialization())
}

/// The menu bar: the standard items, and in File the data folder's.
#[cfg(target_os = "macos")]
fn app_menu(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let sep = || PredefinedMenuItem::separator(app);
    let shogai = Submenu::with_items(app, "Shōgai", true, &[
        &PredefinedMenuItem::about(app, Some("About Shōgai"), None)?,
        &MenuItem::with_id(app, "check-updates", "Check for Updates…", true, None::<&str>)?,
        &sep()?,
        &PredefinedMenuItem::services(app, None)?,
        &sep()?,
        &PredefinedMenuItem::hide(app, Some("Hide Shōgai"))?,
        &PredefinedMenuItem::hide_others(app, None)?,
        &PredefinedMenuItem::show_all(app, None)?,
        &sep()?,
        &PredefinedMenuItem::quit(app, Some("Quit Shōgai"))?,
    ])?;
    let file = Submenu::with_items(app, "File", true, &[
        &MenuItem::with_id(app, "import", "Import Data Folder…", true, None::<&str>)?,
        &MenuItem::with_id(app, "change-folder", "Change Data Folder…", true, None::<&str>)?,
        &MenuItem::with_id(app, "show-data", "Show Data in Finder", true, None::<&str>)?,
        &sep()?,
        &PredefinedMenuItem::close_window(app, None)?,
    ])?;
    let edit = Submenu::with_items(app, "Edit", true, &[
        &PredefinedMenuItem::undo(app, None)?,
        &PredefinedMenuItem::redo(app, None)?,
        &sep()?,
        &PredefinedMenuItem::cut(app, None)?,
        &PredefinedMenuItem::copy(app, None)?,
        &PredefinedMenuItem::paste(app, None)?,
        &PredefinedMenuItem::select_all(app, None)?,
    ])?;
    let view = Submenu::with_items(app, "View", true, &[&PredefinedMenuItem::fullscreen(app, None)?])?;
    let window = Submenu::with_items(app, "Window", true, &[
        &PredefinedMenuItem::minimize(app, None)?,
        &PredefinedMenuItem::maximize(app, None)?,
    ])?;
    Menu::with_items(app, &[&shogai, &file, &edit, &view, &window])
}

/// The menu bar, inside the window. Copy and paste need no items: WebKitGTK has the keys and a context menu for them.
#[cfg(target_os = "linux")]
fn app_menu(app: &AppHandle) -> tauri::Result<Menu<Wry>> {
    let version = Paths::find().map(|paths| paths.version).unwrap_or_default();
    let about = tauri::menu::AboutMetadata { name: Some("Shōgai".into()), version: Some(version), ..Default::default() };
    let file = Submenu::with_items(app, "File", true, &[
        &MenuItem::with_id(app, "import", "Import Data Folder…", true, None::<&str>)?,
        &MenuItem::with_id(app, "change-folder", "Change Data Folder…", true, None::<&str>)?,
        &MenuItem::with_id(app, "show-data", "Show Data Folder", true, None::<&str>)?,
        &PredefinedMenuItem::separator(app)?,
        &MenuItem::with_id(app, "quit", "Quit Shōgai", true, Some("Ctrl+Q"))?,
    ])?;
    let help = Submenu::with_items(app, "Help", true, &[
        &MenuItem::with_id(app, "check-updates", "Check for Updates…", true, None::<&str>)?,
        &PredefinedMenuItem::separator(app)?,
        &PredefinedMenuItem::about(app, Some("About Shōgai"), Some(about))?,
    ])?;
    Menu::with_items(app, &[&file, &help])
}

fn people_in(folder: &Path) -> usize {
    let Ok(entries) = fs::read_dir(folder.join("people")) else { return 0 };
    entries.flatten().filter(|e| e.path().is_dir() && !e.file_name().to_string_lossy().starts_with('.')).count()
}

fn people(n: usize) -> String {
    if n == 1 { "1 person".into() } else { format!("{n} people") }
}

/// Whether the data folder can't be changed or replaced now (and says so): that is under way already, or the server
/// is adding files.
fn busy(port: u16) -> bool {
    let (title, details) = if BUSY.load(Ordering::SeqCst) {
        ("Shōgai is working on your data folder", "It opens again when that is done.")
    } else if adding(port) {
        (
            "Shōgai is still adding to your data",
            "It is sorting a folder, reading what you added or updating a profile. Try again when that is done: \
             stopping it now could leave some of it out.",
        )
    } else {
        return false;
    };
    native::tell(title.into(), details.into());
    true
}

/// The File menu's items for the data folder. The Settings page asks for them too, with links such as
/// `shogai:change-folder` (frontend/src/platform.ts): they ask before they change anything, whoever asks for them.
fn data_action(name: &str, port: u16, paths: &Paths, requests: &Sender<Request>) {
    match name {
        "import" => ask_import(port, paths, requests),
        "change-folder" => ask_change_folder(port, paths, requests),
        "show-data" => open(paths.data.path()),
        _ => {}
    }
}

/// What a `shogai:` link asks for; None for any other address.
fn asked_by_link(url: &Url) -> Option<&str> {
    (url.scheme() == "shogai").then(|| url.path())
}

/// File > Import Data Folder…: pick a folder and confirm; the supervisor then stops the server, imports, starts it.
fn ask_import(port: u16, paths: &Paths, requests: &Sender<Request>) {
    if busy(port) {
        return;
    }
    let (paths, requests) = (paths.clone(), requests.clone());
    let pick = "Choose a Shōgai data folder: the one with people/ in it (data/ in a source checkout or a Docker install).";
    native::choose_folder(pick, "Import", false, None, move |folder| {
        let Some(folder) = folder else { return };
        let Some(source) = data_in(&folder) else {
            let details = format!("{} has no people folder. Choose the folder with people/ in it.", folder.display());
            native::tell("Not a Shōgai data folder".into(), details);
            return;
        };
        let data = paths.data.path();
        let own = data.canonicalize().unwrap_or_else(|_| data.clone());
        let source = source.canonicalize().unwrap_or(source);
        if source.starts_with(&own) || own.starts_with(&source) {
            native::tell("That is Shōgai's own data folder".into(), "Choose the data folder to bring in.".into());
            return;
        }
        let name = source.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        let message = format!("Import {} from “{name}”?", people(people_in(&source)));
        let now = people_in(&data);
        let replaced = if now == 0 {
            "Shōgai has nobody yet, so nothing is replaced.".to_string()
        } else {
            format!(
                "The {} now in Shōgai {} backed up first, then replaced. Backups are kept in {}.",
                people(now),
                if now == 1 { "is" } else { "are" },
                paths.backups.display()
            )
        };
        let details = format!(
            "{replaced}\n\nQuit any other Shōgai that uses that folder (from source or Docker) first, so the copy is \
             complete. Shōgai stops while it copies, and opens again when it is done."
        );
        native::ask(message, details, "Import", move |yes| {
            if yes && !busy(port) && !BUSY.swap(true, Ordering::SeqCst) {
                let _ = requests.send(Request::Import(source));
            }
        });
    });
}

/// File > Change Data Folder…: pick a folder and confirm. An empty folder (or a new one in a folder that holds other
/// things) gets a copy of the data; a Shōgai data folder is used as it is. The supervisor does it, with the server
/// stopped.
fn ask_change_folder(port: u16, paths: &Paths, requests: &Sender<Request>) {
    if busy(port) {
        return;
    }
    if paths.data.is_fixed() {
        let details = "Open Shōgai without that variable to choose a folder here.";
        native::tell("SHOGAI_DATA_DIR sets the data folder".into(), details.into());
        return;
    }
    let (paths, requests) = (paths.clone(), requests.clone());
    // Ubuntu's picker shows only what is before the colon.
    let pick = format!(
        "Choose a folder for your data: an empty one to keep it there, or a Shōgai data folder to use as it is. It is \
         in {} now.",
        paths.data.path().display()
    );
    // Once a folder was chosen, start at the default one: it is in a hidden folder, so it is hard to find again.
    let start = paths.data.is_chosen().then(|| paths.data.default_path().parent()).flatten().map(Path::to_path_buf);
    native::choose_folder(&pick, "Choose", true, start.as_deref(), move |folder| {
        let Some(folder) = folder else { return };
        let current = paths.data.path();
        let old = people(people_in(&current));
        let synced = "If a service such as iCloud Drive or Dropbox syncs that folder, it gets a copy of everything in it.";
        let (folder, copy, message, details, yes) = match data_folder::understand(&folder, &current) {
            Choice::Current => {
                native::tell("Shōgai uses that folder already".into(), current.display().to_string());
                return;
            }
            Choice::Nested => {
                let details = format!("Choose a folder outside {}.", current.display());
                native::tell("That folder overlaps the data folder in use".into(), details);
                return;
            }
            Choice::Taken(target) => {
                let details = format!("{} holds other things. Choose or make an empty folder.", target.display());
                native::tell("That folder is not empty".into(), details);
                return;
            }
            Choice::Copy(_) if !current.is_dir() => {
                let details = format!(
                    "{} is not there, so there is nothing to copy. Connect its disk, or choose a folder that is \
                     already a Shōgai data folder (with people/ in it).",
                    current.display()
                );
                native::tell("Your data folder can't be found".into(), details);
                return;
            }
            Choice::Copy(target) => {
                let details = format!(
                    "Shōgai copies the data of {old} there, checks every file, then uses the new folder. The old one, \
                     {}, stays as it is: delete it once you have checked the new one.\n\n{synced}\n\nShōgai stops while \
                     it copies, and opens again when it is done.",
                    current.display()
                );
                let message = format!("Keep your data in {}?", target.display());
                (target, true, message, details, "Copy and Use")
            }
            Choice::Use(found) => {
                let stays = if current.is_dir() {
                    format!("The data of {old} Shōgai shows now stays in {}.", current.display())
                } else {
                    format!("The folder used until now, {}, is not there.", current.display())
                };
                let details = format!(
                    "Nothing is copied. {stays}\n\nQuit any other Shōgai that uses the new folder (from source or \
                     Docker) first. {synced}"
                );
                let message = format!("Use the data of {} in {}?", people(people_in(&found)), found.display());
                (found, false, message, details, "Use Folder")
            }
        };
        native::ask(message, details, yes, move |yes| {
            if yes && !busy(port) && !BUSY.swap(true, Ordering::SeqCst) {
                let _ = requests.send(Request::ChangeFolder { folder, copy });
            }
        });
    });
}

fn main() {
    quit_on_signals();
    let paths = match Paths::find() {
        Ok(paths) => paths,
        Err(e) => {
            eprintln!("Shōgai: {e}");
            std::process::exit(1);
        }
    };
    #[cfg(target_os = "linux")] // a Mac opens an app only once
    {
        let _ = paths.data.ready(); // creates the default one; if it can't be used, the window says so
        let _ = data_folder::create_private(&paths.webview);
        let data = paths.data.path();
        if native::show_running(&data) {
            println!("Shōgai is already open.");
            return;
        }
        native::prepare(&data);
    }
    let log_file = match open_log(&paths.log) {
        Ok(file) => file,
        Err(e) => {
            eprintln!("Shōgai: {e}");
            std::process::exit(1);
        }
    };
    let backend_log = match log_file.try_clone() {
        Ok(file) => file,
        Err(e) => {
            eprintln!("Shōgai: cannot share the log file: {e}");
            std::process::exit(1);
        }
    };
    let _ = LOG.set(Mutex::new(log_file));
    log(format!("Shōgai {} starting; data in {}.", paths.version, paths.data.path().display()));

    let port = pick_port();
    let (requests, inbox) = mpsc::channel::<Request>();
    let (menu_paths, menu_requests, go_back) = (paths.clone(), requests.clone(), requests.clone());
    let (link_paths, link_requests) = (paths.clone(), requests.clone());
    let downloads: &'static Mutex<Vec<(Url, PathBuf)>> = Box::leak(Box::default());

    let app = tauri::Builder::default()
        .menu(app_menu)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "check-updates" => {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.unminimize();
                    let _ = window.eval(CHECK_UPDATES);
                }
            }
            "quit" => native::request_quit(), // Linux; the Mac's own Quit item goes through AppKit
            item => data_action(item, port, &menu_paths, &menu_requests),
        })
        .setup(move |app| {
            #[cfg(target_os = "linux")]
            native::attach(app.handle());
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Shōgai")
                .inner_size(1320.0, 880.0)
                .min_inner_size(720.0, 520.0)
                .visible(!hidden())
                .disable_drag_drop_handler() // files dropped on the Consume page reach the page
                .initialization_script(OPEN_SHIM)
                .on_navigation(move |url| {
                    if let Some(name) = asked_by_link(url) {
                        data_action(name, port, &link_paths, &link_requests);
                        return false; // the page stays as it is
                    }
                    let allowed = allowed_in_window(url, port);
                    if !allowed {
                        open_in_browser(url);
                    }
                    allowed
                })
                .on_new_window(|url, _features| {
                    open_in_browser(&url); // target="_blank" links and window.open
                    NewWindowResponse::Deny
                })
                .on_download(move |_webview, event| {
                    match event {
                        DownloadEvent::Requested { url, destination } => {
                            *destination = download_path(destination);
                            log(download_note(destination));
                            downloads.lock().unwrap().push((url, destination.clone()));
                        }
                        DownloadEvent::Finished { url, success, .. } => {
                            let mut list = downloads.lock().unwrap();
                            if let Some(i) = list.iter().position(|(u, _)| *u == url) {
                                let (_, path) = list.remove(i);
                                if success {
                                    reveal(&path);
                                }
                            }
                        }
                        _ => {}
                    }
                    true
                })
                .on_page_load(move |_window, payload| {
                    if payload.event() == PageLoadEvent::Finished && payload.url().scheme() == "http" {
                        log(format!("UI loaded from {}.", page_origin(payload.url())));
                    }
                });
            // The window shows only the app's own pages, and they open the microphone when the user presses record.
            // (A Mac asks the user itself.)
            #[cfg(target_os = "linux")]
            let window = window.data_directory(paths.webview.clone()).on_permission_request(|_, kind| match kind {
                PermissionKind::Microphone => PermissionResponse::Allow,
                _ => PermissionResponse::Deny,
            });
            let window = window.build()?;
            let _ = window.with_webview(native::add_js_dialogs);
            if let Err(e) = native::handle_quit(move || {
                let _ = requests.send(Request::Quit);
            }) {
                log(format!("Quit handling not installed: {e}"));
            }
            let handle = app.handle().clone();
            thread::spawn(move || supervise(handle, paths, port, backend_log, inbox, go_back));
            Ok(())
        })
        .on_window_event(|_window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close(); // closing the window quits the app, by the same path as Cmd+Q
                native::request_quit();
            }
        })
        .build(tauri::generate_context!());
    let app = match app {
        Ok(app) => app,
        Err(e) => {
            log(format!("The window could not be created: {e}"));
            std::process::exit(1);
        }
    };
    app.run(|_app, event| {
        if let RunEvent::ExitRequested { api, .. } = event {
            if !native::quit_finished() {
                api.prevent_exit();
                native::request_quit();
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_apps_own_pages_stay_in_the_window() {
        let ok = |url: &str| allowed_in_window(&Url::parse(url).unwrap(), 47800);
        assert!(ok("http://127.0.0.1:47800/people/someone"));
        assert!(ok("tauri://localhost/index.html#failed=x"));
        assert!(ok("about:blank"));
        assert!(!ok("http://127.0.0.1:8000/")); // another local server
        assert!(!ok("http://localhost:47800/")); // another origin: its saved chats would differ
        assert!(!ok("https://calendar.google.com/calendar/render"));
        assert!(!ok("file:///etc/hosts"));
    }

    #[test]
    fn the_settings_page_asks_for_the_menus_items() {
        let asked = |url: &str| asked_by_link(&Url::parse(url).unwrap()).map(str::to_string);
        assert_eq!(asked("shogai:change-folder").as_deref(), Some("change-folder"));
        assert_eq!(asked("http://127.0.0.1:47800/settings"), None);
        // The names the page may send (AppAction in platform.ts) are ones data_action knows.
        let page = include_str!("../../frontend/src/platform.ts");
        let (_, names) = page.split_once("type AppAction = ").unwrap();
        let (names, _) = names.split_once(';').unwrap();
        let known = include_str!("main.rs");
        for name in names.split('|').map(str::trim) {
            assert!(known.contains(&format!("        {name} => ")), "{name} is not in data_action");
        }
    }

    #[test]
    fn the_server_says_when_it_is_adding_files() {
        let answer = |body: &'static str| {
            let server = TcpListener::bind(("127.0.0.1", 0)).unwrap();
            let port = server.local_addr().unwrap().port();
            thread::spawn(move || {
                let (mut stream, _) = server.accept().unwrap();
                let _ = stream.read(&mut [0; 1024]);
                let _ = stream.write_all(format!("HTTP/1.1 200 OK\r\n\r\n{body}").as_bytes());
            });
            port
        };
        assert!(adding(answer(r#"{"ok":true,"busy":true}"#)));
        assert!(!adding(answer(r#"{"ok":true,"busy":false}"#)));
        assert!(healthy(answer(r#"{"ok":true,"busy":true}"#)));
        let closed = TcpListener::bind(("127.0.0.1", 0)).unwrap().local_addr().unwrap().port();
        assert!(!adding(closed)); // the server did not start: its data folder may be the reason
    }

    #[test]
    fn log_lines_name_no_one() {
        let page = Url::parse("http://127.0.0.1:47800/people/quillon-brevaszky?tab=media").unwrap();
        assert_eq!(page_origin(&page), "http://127.0.0.1:47800/");
        let note = download_note(Path::new("/Users/me/Downloads/Quillon Brevaszky (2).md"));
        assert_eq!(note, "Download into /Users/me/Downloads.");
    }

    #[test]
    fn the_backend_starts_without_the_public_profile() {
        let default = |name: &str| BACKEND_DEFAULTS.iter().find(|(n, _)| *n == name).map(|(_, v)| *v);
        assert_eq!(default("SHOGAI_PUBLIC_PROFILE"), Some("off"));
        assert_eq!(default("SHOGAI_PUBLIC_PORT"), Some("0"));
        assert_eq!(default("SHOGAI_LOCAL_LLM_URL"), Some("http://127.0.0.1:47801/v1"));
    }

    #[test]
    #[cfg(target_os = "linux")]
    fn the_app_is_the_folder_its_program_is_in() {
        let resources = resources_of(Path::new("/opt/shogai/shogai")).unwrap();
        assert_eq!((resources.as_path(), app_of(&resources).as_path()), (Path::new("/opt/shogai"), Path::new("/opt/shogai")));
    }

    #[test]
    fn failure_messages_survive_the_url() {
        assert_eq!(encode("Shōgai's server (1)."), "Sh%C5%8Dgai%27s%20server%20%281%29.");
    }
}
