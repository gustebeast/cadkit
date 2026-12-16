//! The screen's dynamic range, as the desktop tells it for the window (wp_color_manager_v1, asked in mod.rs).
//!
//! An HDR picture goes over as scRGB (linear floats, 1.0 = 80 nits), whose white the desktop takes to be at 203
//! nits and puts where its own white is. So the numbers here are in THAT picture's nits; `real` makes the
//! screen's of them.
use std::cell::Cell;

/// scRGB's white on a Wayland desktop, nits (the protocol's, from BT.2408).
pub(super) const WHITE: f32 = 203.0;

#[derive(Clone, Copy, Default, PartialEq, Debug)]
pub struct Light {
    /// the desktop's white on this screen, nits; 0: it does not say
    pub white: f32,
    /// the brightest the screen shows, nits
    pub peak: f32,
    /// its colours are told within BT.2020's, as an HDR screen's are
    pub wide: bool,
}

thread_local! {
    static NOW: Cell<Light> = const { Cell::new(Light { white: 0.0, peak: 0.0, wide: false }) };
    static NEWS: Cell<bool> = const { Cell::new(false) };
}

/// (DESK_LIGHT=white,peak stands in for the screen: the hidden test desktop has no HDR)
pub(super) fn say(l: Light) {
    let set = std::env::var("DESK_LIGHT").ok().and_then(|v| {
        let (w, p) = v.split_once(',')?;
        Some(Light { white: w.parse().ok()?, peak: p.parse().ok()?, wide: true })
    });
    let l = set.unwrap_or(l);
    if NOW.with(|n| n.replace(l)) != l {
        NEWS.with(|n| n.set(true));
    }
}

/// Has it changed since this was last asked?
pub(super) fn changed() -> bool {
    NEWS.with(|n| n.replace(false))
}

/// The screen is in HDR mode. (Its white may be set as bright as it goes: it is then in HDR mode all the same,
/// with nothing above white but still finer shades than 8 bits; the settings window says so.)
pub fn on_hdr(_: isize) -> bool {
    let l = NOW.with(|n| n.get());
    l.white > 0.0 && (l.wide || l.peak > l.white * 1.01)
}

pub fn peak_nits(_: isize) -> Option<f32> {
    let l = NOW.with(|n| n.get());
    (l.white > 0.0).then(|| WHITE * (l.peak / l.white).max(1.0))
}

/// In scRGB's units.
pub fn sdr_white(_: isize) -> Option<f32> {
    Some(WHITE / 80.0)
}

/// The screen's nits to one of the picture's.
pub fn real(_: isize) -> f32 {
    let l = NOW.with(|n| n.get());
    if l.white > 0.0 { l.white / WHITE } else { 1.0 }
}
