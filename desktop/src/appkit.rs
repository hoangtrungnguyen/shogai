//! Three things Tauri leaves out on macOS that Shōgai needs. The first two are added to the Objective-C classes wry
//! and tao register:
//!
//! - JavaScript `alert()`, `confirm()` and `prompt()`. wry implements none of WebKit's panels for them, so in its
//!   window `confirm()` returns false at once and every "Delete …?" in the UI would silently do nothing. Here they
//!   are sheets on the window, like Safari's.
//! - A clean quit. Cmd+Q, Quit in the Dock, logging out and closing the window all end in AppKit's terminate
//!   request, which tao does not answer: the app would vanish with the server still running. Here the app answers
//!   "later", hides its window, lets `on_quit` stop the server (running jobs get to finish), and quits once
//!   `finish_quit` is called.
//! - Native sheets for the data folder's items in the File menu and for updates: a folder picker, a question and a
//!   message (`choose_folder`, `ask`, `tell`).

use std::cell::Cell;
use std::ffi::{CStr, c_void};
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicU8, Ordering};

use block2::{Block, RcBlock};
use objc2::rc::Retained;
use objc2::runtime::{AnyClass, AnyObject, Bool, Imp, Sel};
use objc2::{MainThreadMarker, MainThreadOnly, ffi, msg_send, sel};
use objc2_app_kit::{
    NSAlert, NSAlertFirstButtonReturn, NSApplication, NSApplicationTerminateReply, NSModalResponse, NSOpenPanel,
    NSTextField, NSWindow,
};
use objc2_foundation::{NSPoint, NSRect, NSSize, NSString, NSURL};

/// Adds `sel` to `class` unless the class already has it. Returns whether it was added.
unsafe fn add_method(class: &AnyClass, sel: Sel, imp: Imp, types: &CStr) -> bool {
    unsafe { ffi::class_addMethod(class as *const AnyClass as *mut AnyClass, sel, imp, types.as_ptr()) }.as_bool()
}

// ------------------------------------------------------------------------------------------- JavaScript dialogs

/// Gives the WKWebView `webview` (from `with_webview`) alert, confirm and prompt panels. WebKit reads which panels
/// its UI delegate offers when the delegate is set, so the delegate is set again after the methods are added.
pub fn add_js_dialogs(webview: tauri::webview::PlatformWebview) {
    let webview = webview.inner().cast::<AnyObject>();
    unsafe {
        let delegate: *mut AnyObject = msg_send![webview, UIDelegate];
        let Some(delegate) = delegate.as_ref() else { return };
        let class = delegate.class();
        let alert: unsafe extern "C-unwind" fn(_, _, _, _, _, _) = js_alert;
        let confirm: unsafe extern "C-unwind" fn(_, _, _, _, _, _) = js_confirm;
        let prompt: unsafe extern "C-unwind" fn(_, _, _, _, _, _, _) = js_prompt;
        add_method(
            class,
            sel!(webView:runJavaScriptAlertPanelWithMessage:initiatedByFrame:completionHandler:),
            std::mem::transmute::<unsafe extern "C-unwind" fn(_, _, _, _, _, _), Imp>(alert),
            c"v@:@@@@?",
        );
        add_method(
            class,
            sel!(webView:runJavaScriptConfirmPanelWithMessage:initiatedByFrame:completionHandler:),
            std::mem::transmute::<unsafe extern "C-unwind" fn(_, _, _, _, _, _), Imp>(confirm),
            c"v@:@@@@?",
        );
        add_method(
            class,
            sel!(webView:runJavaScriptTextInputPanelWithPrompt:defaultText:initiatedByFrame:completionHandler:),
            std::mem::transmute::<unsafe extern "C-unwind" fn(_, _, _, _, _, _, _), Imp>(prompt),
            c"v@:@@@@@?",
        );
        let _: () = msg_send![webview, setUIDelegate: ptr::null_mut::<AnyObject>()];
        let _: () = msg_send![webview, setUIDelegate: delegate];
    }
}

unsafe extern "C-unwind" fn js_alert(
    _this: &AnyObject,
    _cmd: Sel,
    webview: &AnyObject,
    message: &NSString,
    _frame: &AnyObject,
    done: &Block<dyn Fn()>,
) {
    let done = done.copy();
    show_panel(webview, message, false, None, move |_, _| done.call(()));
}

unsafe extern "C-unwind" fn js_confirm(
    _this: &AnyObject,
    _cmd: Sel,
    webview: &AnyObject,
    message: &NSString,
    _frame: &AnyObject,
    done: &Block<dyn Fn(Bool)>,
) {
    let done = done.copy();
    show_panel(webview, message, true, None, move |ok, _| done.call((Bool::new(ok),)));
}

unsafe extern "C-unwind" fn js_prompt(
    _this: &AnyObject,
    _cmd: Sel,
    webview: &AnyObject,
    message: &NSString,
    default_text: Option<&NSString>,
    _frame: &AnyObject,
    done: &Block<dyn Fn(*mut NSString)>,
) {
    let done = done.copy();
    let text = default_text.map_or_else(NSString::new, |t| NSString::from_str(&t.to_string()));
    show_panel(webview, message, true, Some(&text), move |ok, answer| {
        let answer = if ok { answer } else { None };
        done.call((answer.as_ref().map_or(ptr::null_mut(), |a| Retained::as_ptr(a).cast_mut()),));
    });
}

/// OK (and Cancel when `cancel`) with `message`, and a text field when `field` is given; a sheet on the web view's
/// window. `finish(ok, text)` runs once, when it is dismissed.
fn show_panel(
    webview: &AnyObject,
    message: &NSString,
    cancel: bool,
    field: Option<&NSString>,
    finish: impl Fn(bool, Option<Retained<NSString>>) + 'static,
) {
    let mtm = MainThreadMarker::new().expect("WebKit calls its UI delegate on the main thread");
    let alert = NSAlert::new(mtm);
    alert.setMessageText(message);
    alert.addButtonWithTitle(&NSString::from_str("OK"));
    if cancel {
        alert.addButtonWithTitle(&NSString::from_str("Cancel")); // AppKit binds Escape to a "Cancel" button
    }
    let input = field.map(|text| {
        let input =
            NSTextField::initWithFrame(NSTextField::alloc(mtm), NSRect::new(NSPoint::new(0.0, 0.0), NSSize::new(320.0, 24.0)));
        input.setStringValue(text);
        alert.setAccessoryView(Some(&input));
        alert.window().setInitialFirstResponder(Some(&input));
        input
    });
    let answered = move |response: NSModalResponse| {
        finish(response == NSAlertFirstButtonReturn, input.as_ref().map(|input| input.stringValue()));
    };
    let window: Option<Retained<NSWindow>> = unsafe { msg_send![webview, window] };
    match window {
        Some(window) if window.isVisible() => {
            let handler = RcBlock::new(answered);
            alert.beginSheetModalForWindow_completionHandler(&window, Some(&handler));
        }
        _ => answered(alert.runModal()),
    }
}

// ------------------------------------------------------------------------------------------- File menu sheets

const MODAL_OK: NSModalResponse = 1; // NSModalResponseOK

/// The app's window while it is on screen: sheets attach to it (else they show as dialogs of their own).
fn visible_window(mtm: MainThreadMarker) -> Option<Retained<NSWindow>> {
    NSApplication::sharedApplication(mtm).windows().iter().find(|window| window.isVisible())
}

/// Asks for one folder, as a sheet on the window, with a New Folder button if `create`, opened at `start` or where the
/// last one was left. `then` gets the folder, or None if cancelled. On the main thread.
pub fn choose_folder(
    message: &str,
    prompt: &str,
    create: bool,
    start: Option<&Path>,
    then: impl FnOnce(Option<PathBuf>) + 'static,
) {
    let Some(mtm) = MainThreadMarker::new() else { return };
    let panel = NSOpenPanel::openPanel(mtm);
    panel.setCanChooseFiles(false);
    panel.setCanChooseDirectories(true);
    panel.setAllowsMultipleSelection(false);
    panel.setCanCreateDirectories(create);
    if let Some(start) = start {
        panel.setDirectoryURL(Some(&NSURL::fileURLWithPath(&NSString::from_str(&start.to_string_lossy()))));
    }
    panel.setMessage(Some(&NSString::from_str(message)));
    panel.setPrompt(Some(&NSString::from_str(prompt)));
    let then = Cell::new(Some(then));
    let chosen = panel.clone();
    let done = move |response: NSModalResponse| {
        let folder = (response == MODAL_OK)
            .then(|| chosen.URLs().firstObject())
            .flatten()
            .and_then(|url| url.path())
            .map(|path| PathBuf::from(path.to_string()));
        chosen.orderOut(None); // off screen before the next sheet
        if let Some(then) = then.take() {
            then(folder);
        }
    };
    match visible_window(mtm) {
        Some(window) => panel.beginSheetModalForWindow_completionHandler(&window, &RcBlock::new(done)),
        None => done(panel.runModal()),
    }
}

/// `message` and `details` with `buttons` (the first is the default; "Cancel" answers Escape), as a sheet on the
/// window. `then` gets the index of the button pressed. On the main thread.
fn alert(message: &str, details: &str, buttons: &[&str], then: impl FnOnce(usize) + 'static) {
    let Some(mtm) = MainThreadMarker::new() else { return };
    let alert = NSAlert::new(mtm);
    alert.setMessageText(&NSString::from_str(message));
    alert.setInformativeText(&NSString::from_str(details));
    for title in buttons {
        alert.addButtonWithTitle(&NSString::from_str(title));
    }
    let then = Cell::new(Some(then));
    let done = move |response: NSModalResponse| {
        if let Some(then) = then.take() {
            then((response - NSAlertFirstButtonReturn).max(0) as usize);
        }
    };
    match visible_window(mtm) {
        Some(window) => alert.beginSheetModalForWindow_completionHandler(&window, Some(&RcBlock::new(done))),
        None => done(alert.runModal()),
    }
}

/// A question with `yes` and Cancel; `then(true)`, on the main thread, if `yes` was pressed. From any thread.
pub fn ask(message: String, details: String, yes: &'static str, then: impl FnOnce(bool) + Send + 'static) {
    on_main_thread(move |_| alert(&message, &details, &[yes, "Cancel"], move |button| then(button == 0)));
}

/// A message with OK. From any thread.
pub fn tell(message: String, details: String) {
    on_main_thread(move |_| alert(&message, &details, &["OK"], |_| {}));
}

// ------------------------------------------------------------------------------------------------------- quitting

const RUNNING: u8 = 0;
const STOPPING: u8 = 1;
const DONE: u8 = 2;
static STATE: AtomicU8 = AtomicU8::new(RUNNING);
static ON_QUIT: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();

/// Answers AppKit's terminate requests from now on: the first one hides the windows and calls `on_quit`, which
/// must end in `finish_quit`. Call once, on the main thread, after tao has set up the application.
pub fn handle_quit(on_quit: impl Fn() + Send + Sync + 'static) -> Result<(), String> {
    let _ = ON_QUIT.set(Box::new(on_quit));
    let mtm = MainThreadMarker::new().ok_or("handle_quit must run on the main thread")?;
    let app = NSApplication::sharedApplication(mtm);
    let delegate = app.delegate().ok_or("the application has no delegate")?;
    let object: &AnyObject = delegate.as_ref();
    let should_terminate: unsafe extern "C-unwind" fn(_, _, _) -> _ = should_terminate;
    let added = unsafe {
        add_method(
            object.class(),
            sel!(applicationShouldTerminate:),
            std::mem::transmute::<unsafe extern "C-unwind" fn(_, _, _) -> _, Imp>(should_terminate),
            c"Q@:@",
        )
    };
    if !added {
        return Err("the application delegate already answers applicationShouldTerminate".into());
    }
    // Set it again so AppKit sees the new method.
    app.setDelegate(None);
    app.setDelegate(Some(&delegate));
    Ok(())
}

unsafe extern "C-unwind" fn should_terminate(
    _this: &AnyObject,
    _cmd: Sel,
    app: &NSApplication,
) -> NSApplicationTerminateReply {
    match STATE.compare_exchange(RUNNING, STOPPING, Ordering::SeqCst, Ordering::SeqCst) {
        Ok(_) => {
            for window in app.windows().iter() {
                window.orderOut(None);
            }
            if let Some(on_quit) = ON_QUIT.get() {
                on_quit();
            }
            NSApplicationTerminateReply::TerminateLater
        }
        Err(DONE) => NSApplicationTerminateReply::TerminateNow,
        Err(_) => NSApplicationTerminateReply::TerminateLater, // already stopping; the answer comes with finish_quit
    }
}

/// Whether the app has finished stopping and may exit.
pub fn quit_finished() -> bool {
    STATE.load(Ordering::SeqCst) == DONE
}

/// Asks AppKit to quit, as Cmd+Q does. From any thread. Through the run loop, not the main dispatch queue: AppKit
/// waits for `finish_quit` inside the call to terminate, and `finish_quit` comes through that queue, which runs one
/// block at a time.
pub fn request_quit() {
    unsafe {
        let Some(class) = AnyClass::get(c"NSApplication") else { return };
        let app: *mut AnyObject = msg_send![class, sharedApplication];
        let _: () = msg_send![app, performSelectorOnMainThread: sel!(terminate:),
                              withObject: ptr::null_mut::<AnyObject>(), waitUntilDone: Bool::NO];
    }
}

/// Tells AppKit the app has stopped and may quit now. From any thread.
pub fn finish_quit() {
    STATE.store(DONE, Ordering::SeqCst);
    on_main_thread(|mtm| {
        let app = NSApplication::sharedApplication(mtm);
        app.replyToApplicationShouldTerminate(true);
        app.terminate(None); // in case no terminate request was waiting: quits now (STATE is DONE)
    });
}

// The main dispatch queue runs in every run loop mode, including the one AppKit waits in after "terminate later".
#[repr(C)]
struct DispatchQueue {
    _private: [u8; 0],
}

unsafe extern "C" {
    static _dispatch_main_q: DispatchQueue;
    fn dispatch_async_f(queue: *const DispatchQueue, context: *mut c_void, work: extern "C" fn(*mut c_void));
}

type MainThreadJob = Box<dyn FnOnce(MainThreadMarker) + Send>;

fn on_main_thread(job: impl FnOnce(MainThreadMarker) + Send + 'static) {
    extern "C" fn run(context: *mut c_void) {
        let job = unsafe { Box::from_raw(context.cast::<MainThreadJob>()) };
        job(MainThreadMarker::new().expect("the main queue runs on the main thread"));
    }
    let job: Box<MainThreadJob> = Box::new(Box::new(job));
    unsafe { dispatch_async_f(&raw const _dispatch_main_q, Box::into_raw(job).cast(), run) };
}
