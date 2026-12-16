//! The desktop's favours to a program, and input for the checks. A Wayland desktop lets no program see
//! another's windows, type into them or move the pointer: what the checks (--selftest, --probe) do that way
//! on Windows is refused here, and they say so; a page is driven through its own script instead.
pub fn client_to_screen(_: isize, x: i32, y: i32) -> (i32, i32) {
    (x, y)
}
pub fn children(_: isize) -> Vec<(isize, String)> {
    vec![]
}
pub fn child_at(_: isize, _: &str, _: i32, _: i32) -> Option<(isize, i32, i32)> {
    None
}
pub fn class_name(_: isize) -> String {
    String::new()
}
pub fn post_mouse(_: isize, _: u32, _: usize, _: i32, _: i32) {}
pub fn post(_: isize, _: u32, _: usize, _: isize) {}
pub fn post_key(_: isize, _: u32, _: bool) {}
pub fn type_key(_: u32, _: bool) {}
pub fn type_button(_: bool) {}
pub fn type_move(_: (i32, i32)) {}
pub fn type_wheel(_: i32) {}
pub fn cursor() -> (i32, i32) {
    (0, 0)
}
pub fn set_cursor(_: (i32, i32)) {}

/// The window that has the keyboard: GTK gives it to the window's focused page itself, so the shell's own.
pub fn focus_of(h: isize) -> isize {
    h
}
/// (not told: 0 is no window's)
pub fn foreground() -> isize {
    0
}

/// (the desktop's leave is a token here, platform::activation)
pub fn allow_foreground(_: u32) {}
/// (the program is known by platform::APP_ID, set before GTK starts)
pub fn set_app_id(_: &str) {}
pub fn attach_console() {}
pub fn keep_display_awake() {}

/// End this process now with this exit code (no library gets to run an exit handler and choose another).
pub fn end_process(code: u32) -> ! {
    unsafe { libc::_exit(code as i32) }
}
