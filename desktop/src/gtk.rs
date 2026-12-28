//! What the shell needs from the desktop on Linux, with the same functions as src/appkit.rs on a Mac:
//!
//! - A clean quit. Ctrl+Q, closing the window and a signal (logging out sends SIGTERM) hide the window and let
//!   `on_quit` stop the server (running jobs get to finish); the app exits once `finish_quit` is called.
//! - Dialogs for the data folder's items in the File menu: a folder picker, a question and a message
//!   (`choose_folder`, `ask`, `tell`).
//! - One app per data folder: opening Shōgai again shows the window that is already open (`show_running`).

use std::cell::Cell;
use std::collections::hash_map::DefaultHasher;
use std::ffi::OsStr;
use std::fs;
use std::hash::{Hash, Hasher};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::sync::atomic::{AtomicU8, Ordering};
use std::{env, thread};

use gtk::prelude::*;
use gtk::{ApplicationWindow, ButtonsType, DialogFlags, FileChooserAction, MessageType, ResponseType, gio, glib};
use tauri::webview::PlatformWebview;
use tauri::{AppHandle, Manager};

/// The name of the installed .desktop file: the desktop finds the window's icon and name through it.
pub const APP_ID: &str = "app.shogai.Shogai";

static APP: OnceLock<AppHandle> = OnceLock::new();
static SOCKET: Mutex<Option<PathBuf>> = Mutex::new(None);

/// Once, when no other app uses `data` (`show_running`) and before the window is made.
pub fn prepare(data: &Path) {
    glib::set_prgname(Some(APP_ID)); // the Wayland app id, and the window class on X11
    glib::set_application_name("Shōgai");
    answer_others(data);
}

/// Once, as soon as there is an app handle: the functions below act on its window.
pub fn attach(app: &AppHandle) {
    let _ = APP.set(app.clone());
}

fn window() -> Option<ApplicationWindow> {
    APP.get()?.get_webview_window("main")?.gtk_window().ok()
}

fn on_main_thread(job: impl FnOnce() + Send + 'static) {
    glib::idle_add_once(job);
}

// ------------------------------------------------------------------------------------------------------ one app

/// Where the app that uses `data` listens. It is in the session's own folder, readable only by the user.
fn socket(data: &Path) -> Option<PathBuf> {
    let dir = env::var_os("XDG_RUNTIME_DIR").map(PathBuf::from).filter(|d| d.is_dir())?;
    let mut hash = DefaultHasher::new();
    data.canonicalize().unwrap_or_else(|_| data.to_path_buf()).hash(&mut hash);
    Some(dir.join(format!("shogai-{:016x}.sock", hash.finish())))
}

/// Asks an app that already uses `data` to show its window. Returns whether there is one.
pub fn show_running(data: &Path) -> bool {
    socket(data).is_some_and(|path| UnixStream::connect(path).is_ok())
}

/// The app uses `data` from now on: it answers there instead. Not if another app does already, whose socket it is.
pub fn data_changed(data: &Path) {
    remove_socket();
    if !show_running(data) {
        answer_others(data);
    }
}

fn remove_socket() {
    if let Some(path) = SOCKET.lock().unwrap_or_else(|e| e.into_inner()).take() {
        let _ = fs::remove_file(path);
    }
}

/// Shows this app's window whenever `show_running` asks for it.
fn answer_others(data: &Path) {
    let Some(path) = socket(data) else { return };
    let _ = fs::remove_file(&path); // left by a run that was killed: show_running found nobody there
    let Ok(listener) = UnixListener::bind(&path) else { return };
    *SOCKET.lock().unwrap_or_else(|e| e.into_inner()) = Some(path);
    thread::spawn(move || {
        for _ in listener.incoming().flatten() {
            on_main_thread(|| {
                if let Some(window) = window().filter(|w| w.is_visible()) {
                    window.present();
                }
            });
        }
    });
}

// ------------------------------------------------------------------------------------------------------ dialogs

/// Nothing to add: WebKitGTK shows JavaScript's alert(), confirm() and prompt() by itself.
pub fn add_js_dialogs(_webview: PlatformWebview) {}

/// Asks for one folder, with a way to make a new one if `create`, starting at `start`, else in the home folder or
/// where the desktop likes to.
/// `then` gets the folder, or None if cancelled. On the main thread.
pub fn choose_folder(
    message: &str,
    prompt: &str,
    create: bool,
    start: Option<&Path>,
    then: impl FnOnce(Option<PathBuf>) + 'static,
) {
    let title = message.split(':').next().unwrap_or(message); // a title bar has no room for the explanation
    let picker = gtk::FileChooserNative::new(
        Some(title),
        window().as_ref(),
        FileChooserAction::SelectFolder,
        Some(prompt),
        Some("Cancel"),
    );
    picker.set_modal(true);
    picker.set_create_folders(create);
    // GTK would open at "Recent", which has no button to make a folder.
    if let Some(start) = start.map(Path::to_path_buf).or_else(|| create.then(glib::home_dir)) {
        picker.set_current_folder(start);
    }
    // GTK keeps no reference to a native picker: this one lives in its own answer until that is given.
    let once = Cell::new(Some((picker.clone(), then)));
    picker.connect_response(move |_, response| {
        if let Some((picker, then)) = once.take() {
            let folder = (response == ResponseType::Accept).then(|| picker.filename()).flatten();
            picker.hide();
            then(folder);
        }
    });
    picker.show();
}

fn alert(message: &str, details: &str, buttons: &[(&str, ResponseType)], then: impl FnOnce(ResponseType) + 'static) {
    let flags = DialogFlags::MODAL | DialogFlags::DESTROY_WITH_PARENT;
    let parent = window().filter(|w| w.is_visible());
    let dialog = gtk::MessageDialog::new(parent.as_ref(), flags, MessageType::Other, ButtonsType::None, message);
    dialog.set_secondary_text(Some(details));
    for (title, response) in buttons {
        dialog.add_button(title, *response);
    }
    dialog.set_default_response(ResponseType::Accept);
    let then = Cell::new(Some(then));
    dialog.connect_response(move |dialog, response| {
        if let Some(then) = then.take() {
            dialog.close();
            then(response);
        }
    });
    dialog.show();
}

/// A question with `yes` and Cancel; `then(true)`, on the main thread, if `yes` was pressed. From any thread.
pub fn ask(message: String, details: String, yes: &'static str, then: impl FnOnce(bool) + Send + 'static) {
    on_main_thread(move || {
        let buttons = [("Cancel", ResponseType::Cancel), (yes, ResponseType::Accept)];
        alert(&message, &details, &buttons, move |response| then(response == ResponseType::Accept));
    });
}

/// A message with OK. From any thread.
pub fn tell(message: String, details: String) {
    on_main_thread(move || alert(&message, &details, &[("OK", ResponseType::Accept)], |_| {}));
}

// ------------------------------------------------------------------------------------------- the rest of the desktop

/// Opens a web address, or a folder, in the program the user has for it.
pub fn open(what: impl AsRef<OsStr>) {
    let mut command = Command::new("/usr/bin/xdg-open");
    command.arg(what).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    crate::unblock_signals_in_child(&mut command); // a browser it starts would never see SIGTERM
    if let Ok(mut child) = command.spawn() {
        thread::spawn(move || child.wait());
    }
}

/// Shows `file` selected in the file manager; where that can't be asked for, opens its folder.
pub fn reveal(file: &Path) {
    let file = file.to_path_buf();
    on_main_thread(move || {
        let folder = file.parent().unwrap_or(Path::new("/")).to_path_buf();
        let Ok(bus) = gio::bus_get_sync(gio::BusType::Session, gio::Cancellable::NONE) else { return open(folder) };
        let files = vec![gio::File::for_path(&file).uri().to_string()];
        bus.call(
            Some("org.freedesktop.FileManager1"),
            "/org/freedesktop/FileManager1",
            "org.freedesktop.FileManager1",
            "ShowItems",
            Some(&(files, "").to_variant()),
            None,
            gio::DBusCallFlags::NONE,
            -1,
            gio::Cancellable::NONE,
            move |shown| {
                if shown.is_err() {
                    open(folder);
                }
            },
        );
    });
}

/// The user's download folder, which has another name in each language (xdg-user-dirs).
pub fn downloads() -> Option<PathBuf> {
    glib::user_special_dir(glib::UserDirectory::Downloads)
}

/// The processes that run `program`.
pub fn running(program: &Path) -> Vec<i32> {
    let Ok(entries) = fs::read_dir("/proc") else { return vec![] };
    entries
        .flatten()
        .filter_map(|entry| entry.file_name().to_str()?.parse().ok())
        .filter(|pid: &i32| fs::read_link(format!("/proc/{pid}/exe")).is_ok_and(|exe| exe == program))
        .collect()
}

// ------------------------------------------------------------------------------------------------------- quitting

const RUNNING: u8 = 0;
const STOPPING: u8 = 1;
const DONE: u8 = 2;
static STATE: AtomicU8 = AtomicU8::new(RUNNING);
static ON_QUIT: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();

/// The first quit from now on hides the window and calls `on_quit`, which must end in `finish_quit`.
pub fn handle_quit(on_quit: impl Fn() + Send + Sync + 'static) -> Result<(), String> {
    ON_QUIT.set(Box::new(on_quit)).map_err(|_| "handle_quit was called twice".into())
}

/// Whether the app has finished stopping and may exit.
pub fn quit_finished() -> bool {
    STATE.load(Ordering::SeqCst) == DONE
}

/// Quits, as closing the window does. From any thread.
pub fn request_quit() {
    if STATE.compare_exchange(RUNNING, STOPPING, Ordering::SeqCst, Ordering::SeqCst).is_err() {
        return; // already stopping
    }
    on_main_thread(|| {
        if let Some(window) = window() {
            window.hide();
        }
    });
    match ON_QUIT.get() {
        Some(on_quit) => on_quit(),
        None => std::process::exit(0), // a signal before the server was started
    }
}

/// The app has stopped and exits now. From any thread.
pub fn finish_quit() {
    STATE.store(DONE, Ordering::SeqCst);
    remove_socket();
    match APP.get() {
        Some(app) => app.exit(0),
        None => std::process::exit(0),
    }
}
