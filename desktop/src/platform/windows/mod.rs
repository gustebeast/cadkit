//! Windows: winit's window, WebView2 pages as child windows of it, the picture on the window itself.
use super::Spec;
use std::sync::Arc;
pub use winit::application::ApplicationHandler;
pub use winit::dpi::{PhysicalPosition, PhysicalSize};
pub use winit::event::WindowEvent;
pub use winit::event_loop::{ActiveEventLoop, ControlFlow, EventLoop, EventLoopProxy};
use winit::platform::windows::{IconExtWindows, WindowAttributesExtWindows};
use winit::raw_window_handle::{HasWindowHandle, RawWindowHandle};
pub use winit::window::{Window, WindowId};
use winit::window::WindowLevel;

pub mod cap;
pub mod dda;
pub mod hdr;
pub mod wgc;

/// Vulkan first (user, 2026-10-16): the one backend on every platform, and NVIDIA's DLSS through it; DX12 is
/// the fallback.
pub const BACKENDS: &[&str] = &["vulkan", "dx12"];
pub const FLOAT_SURFACE: bool = true;

pub type Page = wry::WebView;

pub fn create_window(event_loop: &ActiveEventLoop, spec: &Spec) -> (Arc<Window>, String) {
    let mut said = String::new();
    // with_clip_children(false) is REQUIRED: with WS_CLIPCHILDREN the picture under the webview is white
    let mut attrs = Window::default_attributes().with_title(spec.title).with_inner_size(PhysicalSize::new(1280u32, 800u32)).with_clip_children(false);
    // the program's own icon (build.rs puts it in the file): on the window, and on its taskbar button
    if let Ok(icon) = winit::window::Icon::from_resource(1, None) {
        attrs = attrs.with_window_icon(Some(icon.clone())).with_taskbar_icon(Some(icon));
    }
    if spec.on_top {
        attrs = attrs.with_window_level(WindowLevel::AlwaysOnTop);
    }
    if spec.corner {
        attrs = attrs.with_position(PhysicalPosition::new(60, 60));
    } else if let Some(p) = &spec.place {
        // where it was last time, if that is still on a screen
        let on_screen = event_loop.available_monitors().any(|m| {
            let (o, s) = (m.position(), m.size());
            p.x + 80 < o.x + s.width as i32 && p.x + p.w - 80 > o.x && p.y >= o.y - 8 && p.y + 40 < o.y + s.height as i32
        });
        attrs = attrs.with_inner_size(PhysicalSize::new(p.w as u32, p.h as u32)).with_maximized(p.max);
        if on_screen {
            attrs = attrs.with_position(PhysicalPosition::new(p.x, p.y));
        }
        said = format!("window: as it was left: {}x{} at {},{}{}{}\n", p.w, p.h, p.x, p.y, if p.max { ", maximised" } else { "" }, if on_screen { "" } else { " (that place is on no screen now: placed by the desktop)" });
    }
    // TESTS ARE NOT SEEN (user, 2026-10-16): put past the right edge of the desktop, without a taskbar
    // button, and not made the active window. Windows still composes it, so Windows Graphics Capture takes
    // it as it would on a screen; only what needs the window in front (typed keys, a drag by the pointer
    // itself) is withheld, and the tests say so.
    if spec.unseen {
        let right = event_loop.available_monitors().map(|m| m.position().x + m.size().width as i32).max().unwrap_or(0);
        attrs = attrs.with_position(PhysicalPosition::new(right + 200, 0)).with_skip_taskbar(true).with_active(false).with_window_level(WindowLevel::Normal);
    }
    let window = Arc::new(event_loop.create_window(attrs).unwrap());
    if spec.unseen {
        cap::never_active(handle(&window));
    }
    (window, said)
}

/// The window's pixels to one of a page's.
pub fn page_px(_: &Window) -> f64 {
    1.0
}

pub fn handle(w: &Window) -> isize {
    match w.window_handle().unwrap().as_raw() {
        RawWindowHandle::Win32(h) => h.hwnd.get(),
        _ => 0,
    }
}

pub fn surface(instance: &wgpu::Instance, window: &Arc<Window>) -> Result<wgpu::Surface<'static>, String> {
    instance.create_surface(window.clone()).map_err(|e| e.to_string())
}

pub fn attach(b: wry::WebViewBuilder, window: &Arc<Window>, at: wry::Rect) -> Result<Page, String> {
    b.with_bounds(at).build_as_child(&**window).map_err(|e| format!("{e} (is the WebView2 runtime installed?)"))
}

/// (the leave to come in front is given by cap::allow_foreground here, not carried)
pub fn activation() -> Option<String> {
    None
}
pub fn activated(_: &str) {}

/// (Windows' surface is a float one always, and what it is to be taken for is the driver's to say)
pub fn can_hdr(_: &Window) -> bool {
    false
}
pub fn dress(_: &Window, _: Option<f32>) -> Result<(), String> {
    Ok(())
}
