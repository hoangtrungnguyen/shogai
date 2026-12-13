//! Shōgai's macOS app (TSK-009.3). It starts the backend bundled in Contents/Resources (its own Python, see
//! scripts/macos-app.sh) on 127.0.0.1, shows the UI that backend serves in a WebKit window, and on quit stops the
//! backend, which stops the local model (llama-server) it started, giving running jobs SHOGAI_SHUTDOWN_GRACE seconds
//! to finish.
//!
//! The window shows the backend's own page, http://127.0.0.1:47800/, so the UI is the same as in a browser. The port
//! is fixed because WebKit keeps the UI's saved chats per origin; if another program holds it, a free port is used
//! for that run. Links to other sites open in the default browser. Data: SHOGAI_DATA_DIR, else
//! ~/Library/Application Support/Shogai. Log: ~/Library/Logs/Shogai/shogai.log (the previous run's is kept as
//! shogai.previous.log).

mod appkit;

use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};
use std::{env, thread};

use tauri::webview::{DownloadEvent, NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent};

const APP_PORT: u16 = 47800;
const START_TIMEOUT: Duration = Duration::from_secs(90);
const DEFAULT_GRACE: f64 = 240.0; // as in backend/shogai/config.py
const SPLASH: &str = "tauri://localhost/index.html";

// window.open() in the UI (the Google Calendar button) reports a blocked tab when it returns null. The app hands the
// address to the default browser (on_new_window below) and WebKit returns null, so report the tab as opened.
const OPEN_SHIM: &str = r#"(() => {
  const open = window.open.bind(window);
  window.open = (...args) => open(...args) ?? { closed: false, opener: null, close() {}, focus() {}, blur() {} };
})();"#;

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
struct Paths {
    version: String,
    python: PathBuf,
    llama_server: PathBuf,
    data: PathBuf,
    log: PathBuf,
}

impl Paths {
    fn find() -> Result<Self, String> {
        let exe = env::current_exe().map_err(|e| format!("cannot find this program: {e}"))?;
        let resources = exe
            .parent()
            .and_then(Path::parent)
            .map(|contents| contents.join("Resources"))
            .and_then(|r| r.canonicalize().ok())
            .filter(|r| r.join("python").is_dir())
            .ok_or("Resources/python is missing: run the built app (./scripts/macos-app.sh), not this binary alone")?;
        let home = PathBuf::from(env::var_os("HOME").ok_or("HOME is not set")?);
        let data = match env::var_os("SHOGAI_DATA_DIR").filter(|d| !d.is_empty()) {
            Some(dir) => PathBuf::from(dir),
            None => home.join("Library/Application Support/Shogai"),
        };
        Ok(Paths {
            version: fs::read_to_string(resources.join("app/VERSION")).unwrap_or_default().trim().to_string(),
            python: resources.join("python/bin/python3"),
            llama_server: resources.join("app/bin/llama-server"),
            data,
            log: home.join("Library/Logs/Shogai/shogai.log"),
        })
    }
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

fn start_backend(paths: &Paths, port: u16, log_file: &File) -> Result<Child, String> {
    fs::create_dir_all(&paths.data).map_err(|e| format!("cannot create {}: {e}", paths.data.display()))?;
    let output = || log_file.try_clone().map(Stdio::from).map_err(|e| e.to_string());
    let mut command = Command::new(&paths.python);
    // -I: ignore PYTHON* variables and the user's site-packages; -B: never write into the signed bundle;
    // -u: log lines reach the log file at once.
    command
        .args(["-I", "-B", "-u", "-m", "shogai"])
        .current_dir(&paths.data)
        .env("SHOGAI_DATA_DIR", &paths.data)
        .env("SHOGAI_HOST", "127.0.0.1") // never another interface: port 8000's API has no login
        .env("SHOGAI_PORT", port.to_string())
        .env("SHOGAI_DESKTOP", "1")
        .env("SHOGAI_PARENT_PID", std::process::id().to_string())
        .stdin(Stdio::null())
        .stdout(output()?)
        .stderr(output()?)
        .process_group(0);
    if env::var_os("SHOGAI_PUBLIC_PORT").is_none() {
        command.env("SHOGAI_PUBLIC_PORT", "0"); // the public page stays off unless asked for
    }
    unblock_signals_in_child(&mut command);
    command.spawn().map_err(|e| format!("cannot start {}: {e}", paths.python.display()))
}

/// Whether the backend on `port` answers /api/health.
fn healthy(port: u16) -> bool {
    let address = SocketAddr::from(([127, 0, 0, 1], port));
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_millis(500)) else { return false };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    if stream.write_all(b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n").is_err() {
        return false;
    }
    let mut reply = String::new();
    let _ = stream.read_to_string(&mut reply);
    reply.split_whitespace().nth(1) == Some("200") && reply.contains("\"ok\":true")
}

fn show_failure(app: &AppHandle, message: &str) {
    log(message);
    let mut url = Url::parse(SPLASH).expect("valid URL");
    url.set_fragment(Some(&format!("failed={}", encode(message))));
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

/// Runs the backend until a quit: shows its UI once it answers, a failure page if it does not start or stops, and on
/// quit stops it (and any llama-server of this app left behind), then lets AppKit quit.
fn supervise(app: AppHandle, mut backend: Child, port: u16, llama_server: PathBuf, quit: mpsc::Receiver<()>) {
    let started = Instant::now();
    let mut shown = false;
    let mut exited: Option<ExitStatus> = None;
    loop {
        match quit.recv_timeout(Duration::from_millis(if shown { 500 } else { 100 })) {
            Ok(()) | Err(RecvTimeoutError::Disconnected) => break,
            Err(RecvTimeoutError::Timeout) => {}
        }
        if exited.is_some() {
            continue;
        }
        if let Ok(Some(status)) = backend.try_wait() {
            exited = Some(status);
            let what = if shown { "Shōgai's server stopped" } else { "Shōgai's server did not start" };
            show_failure(&app, &format!("{what} ({status})."));
            shown = true;
        } else if !shown && healthy(port) {
            shown = true;
            log(format!("Server ready on 127.0.0.1:{port} after {:.1} s.", started.elapsed().as_secs_f64()));
            let url = Url::parse(&format!("http://127.0.0.1:{port}/")).expect("valid URL");
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.navigate(url);
            }
        } else if !shown && started.elapsed() > START_TIMEOUT {
            shown = true;
            show_failure(&app, &format!("Shōgai's server did not answer within {} s.", START_TIMEOUT.as_secs()));
        }
    }
    if exited.is_none() {
        stop_backend(&mut backend);
    }
    stop_leftovers(backend.id() as i32, &llama_server);
    log("Stopped.");
    appkit::finish_quit();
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
    let pids = || -> Vec<i32> {
        let Ok(out) = Command::new("/bin/ps").args(["-axo", "pid=,comm="]).output() else { return vec![] };
        String::from_utf8_lossy(&out.stdout)
            .lines()
            .filter_map(|line| {
                let (pid, comm) = line.trim_start().split_once(' ')?;
                (Path::new(comm.trim()) == llama_server).then(|| pid.parse().ok()).flatten()
            })
            .collect()
    };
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

/// SIGTERM, SIGINT and SIGHUP (kill, Ctrl-C in a terminal) quit the app the same way Cmd+Q does. Blocked here,
/// before any thread starts, so that every thread inherits the mask and only the waiting thread receives them.
fn quit_on_signals() {
    let mut set: libc::sigset_t = 0;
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
                appkit::request_quit();
            }
        }
    });
}

/// The app blocks SIGTERM, SIGINT and SIGHUP (quit_on_signals), and a child inherits blocked signals: Rust's spawn
/// does not clear them on macOS. Without this the server would ignore the SIGTERM that stops it.
fn unblock_signals_in_child(command: &mut Command) {
    unsafe {
        command.pre_exec(|| {
            let mut none: libc::sigset_t = 0;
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
        let _ = Command::new("/usr/bin/open").arg(url.as_str()).spawn();
    }
}

/// ~/Downloads/<name>, or <name> (2), (3)… if taken.
fn download_path(suggested: &Path) -> PathBuf {
    let dir = env::var_os("HOME").map(PathBuf::from).unwrap_or_default().join("Downloads");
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

fn main() {
    quit_on_signals();
    let paths = match Paths::find() {
        Ok(paths) => paths,
        Err(e) => {
            eprintln!("Shōgai: {e}");
            std::process::exit(1);
        }
    };
    let log_file = match open_log(&paths.log) {
        Ok(file) => file,
        Err(e) => {
            eprintln!("Shōgai: {e}");
            std::process::exit(1);
        }
    };
    let backend_log = log_file.try_clone().ok();
    let _ = LOG.set(Mutex::new(log_file));
    log(format!("Shōgai {} starting; data in {}.", paths.version, paths.data.display()));

    let port = pick_port();
    let backend = backend_log.ok_or("cannot share the log file".to_string()).and_then(|f| start_backend(&paths, port, &f));
    let (quit_tx, quit_rx) = mpsc::channel::<()>();
    let hidden = env::var_os("SHOGAI_APP_HIDDEN").is_some_and(|v| v == "1"); // for scripts/macos-app.sh check
    let llama_server = paths.llama_server.clone();
    let downloads: &'static Mutex<Vec<(Url, PathBuf)>> = Box::leak(Box::default());

    let app = tauri::Builder::default()
        .setup(move |app| {
            let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("Shōgai")
                .inner_size(1320.0, 880.0)
                .min_inner_size(720.0, 520.0)
                .visible(!hidden)
                .disable_drag_drop_handler() // files dropped on the Consume page reach the page
                .initialization_script(OPEN_SHIM)
                .on_navigation(move |url| {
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
                            log(format!("Download to {}.", destination.display()));
                            downloads.lock().unwrap().push((url, destination.clone()));
                        }
                        DownloadEvent::Finished { url, success, .. } => {
                            let mut list = downloads.lock().unwrap();
                            if let Some(i) = list.iter().position(|(u, _)| *u == url) {
                                let (_, path) = list.remove(i);
                                if success {
                                    let _ = Command::new("/usr/bin/open").arg("-R").arg(&path).spawn();
                                }
                            }
                        }
                        _ => {}
                    }
                    true
                })
                .on_page_load(move |_window, payload| {
                    if payload.event() == PageLoadEvent::Finished && payload.url().scheme() == "http" {
                        log(format!("UI loaded from {}.", payload.url()));
                    }
                })
                .build()?;
            let _ = window.with_webview(|webview| appkit::add_js_dialogs(webview.inner()));
            if let Err(e) = appkit::handle_quit(move || {
                let _ = quit_tx.send(());
            }) {
                log(format!("Quit handling not installed: {e}"));
            }
            let handle = app.handle().clone();
            match backend {
                Ok(child) => {
                    log(format!("Server starting (pid {}) on 127.0.0.1:{port}.", child.id()));
                    thread::spawn(move || supervise(handle, child, port, llama_server, quit_rx));
                }
                Err(e) => {
                    show_failure(&handle, &format!("Shōgai's server did not start: {e}"));
                    thread::spawn(move || {
                        let _ = quit_rx.recv();
                        appkit::finish_quit();
                    });
                }
            }
            Ok(())
        })
        .on_window_event(|_window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close(); // closing the window quits the app, by the same path as Cmd+Q
                appkit::request_quit();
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
            if !appkit::quit_finished() {
                api.prevent_exit();
                appkit::request_quit();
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
    fn failure_messages_survive_the_url() {
        assert_eq!(encode("Shōgai's server (1)."), "Sh%C5%8Dgai%27s%20server%20%281%29.");
    }
}
