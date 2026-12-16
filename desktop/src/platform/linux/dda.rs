//! Captures of the window as the desktop shows it, for the checks: not on Wayland, where that is the
//! desktop's own to do (Spectacle and the like), not a program's.
pub fn init(_: isize) -> Result<String, String> {
    Err("no capture of the window from here on a Wayland desktop".into())
}
pub fn capture(h: isize, _: Option<[f64; 4]>) -> Result<(u32, u32, Vec<u8>), String> {
    init(h).map(|_| (0, 0, vec![]))
}
