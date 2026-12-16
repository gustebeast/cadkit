//! WHAT DIFFERS FROM ONE SYSTEM TO ANOTHER, and nothing else: the window, the loop that brings its events,
//! how a page is put in it over the picture, and the desktop's own favours (captures, HDR, coming forward).
//! The rest of the program (the renderer, the tabs, the pages, the door, the settings) is the same code
//! everywhere and knows only the names below, which each half offers alike:
//!
//!   EventLoop, EventLoopProxy, ActiveEventLoop, ControlFlow, ApplicationHandler, Window, WindowId,
//!   WindowEvent, PhysicalSize, PhysicalPosition     winit's on Windows; on Linux the part of them used here
//!   create_window(loop, &Spec)     the window, and what there is to say about it
//!   handle(&Window)                what `cap`, `dda`, `wgc` and `hdr` know the window by
//!   surface(&Instance, &Window)    the card's surface the picture goes to, UNDER the pages
//!   Page, attach(builder, ..)      a web page in the window, over the picture, see-through
//!   page_px(&Window)               how many of the window's pixels one of a page's is
//!   BACKENDS                       the graphics APIs there are here, best first
//!   FLOAT_SURFACE                  whether the picture is best handed over as linear floats here
//!   can_hdr(..), dress(..)        an 8-bit picture made an HDR one and back, where FLOAT_SURFACE is false
//!   activation(), activated(..)    the desktop's leave to come in front, carried from one process to another
//!   cap, dda, wgc, hdr             captures and input for the checks; the screen's dynamic range
//!
//! A further system is a further folder here.
use std::path::PathBuf;

/// The window that is asked for. (Not every desktop takes a place: the fields a system cannot use are unread.)
#[cfg_attr(not(windows), allow(dead_code))]
pub struct Spec {
    pub title: &'static str,
    /// (w, h), and (x, y) where the desktop takes a place: as it was left
    pub place: Option<Place>,
    /// above others (a test whose capture is of the screen)
    pub on_top: bool,
    /// a test nobody is to see
    pub unseen: bool,
    /// at the corner the captures of the selftest expect
    pub corner: bool,
}

#[cfg_attr(not(windows), allow(dead_code))]
pub struct Place {
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
    pub max: bool,
}

impl Place {
    /// What a run left behind (App::save_place).
    pub fn read(file: Option<PathBuf>) -> Option<Place> {
        let v = serde_json::from_str::<serde_json::Value>(&std::fs::read_to_string(file?).ok()?).ok()?;
        let n = |k: &str| v[k].as_i64().unwrap_or(0) as i32;
        Some(Place { x: n("x"), y: n("y"), w: n("w").clamp(320, 16384), h: n("h").clamp(240, 16384), max: v["max"].as_bool().unwrap_or(false) })
    }
}

#[cfg(windows)]
mod windows;
#[cfg(windows)]
pub use windows::*;

#[cfg(target_os = "linux")]
mod linux;
#[cfg(target_os = "linux")]
pub use linux::*;
