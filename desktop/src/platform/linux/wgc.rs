//! (see dda.rs)
pub static OVER_WHITE: std::sync::Mutex<(u64, f32)> = std::sync::Mutex::new((0, 0.0));
pub fn wanted() -> bool {
    true
}
