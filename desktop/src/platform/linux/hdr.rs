//! The screen's dynamic range. The picture is handed over as 8-bit sRGB here (platform FLOAT_SURFACE), which
//! the desktop places right on a screen of either kind: there is nothing to correct, and no HDR to offer yet.
pub fn on_hdr(_: isize) -> bool {
    false
}
pub fn peak_nits(_: isize) -> Option<f32> {
    None
}
pub fn sdr_white(_: isize) -> Option<f32> {
    None
}
