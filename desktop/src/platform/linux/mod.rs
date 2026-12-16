//! Linux: a GTK window, because WebKitGTK (the system's web engine) lives in no other, and the picture on a
//! WAYLAND SUBSURFACE of its own that the desktop draws UNDER the window. The window has nothing of its own
//! to show (it is transparent), the pages in it are see-through, so the picture is seen through both, put
//! together by the compositor as on Windows: no frame of it is ever copied through GTK.
//!
//! The names are winit's where main.rs uses winit's (see ../mod.rs), and only what it uses of them.
//! WAYLAND ONLY: on X11 a page's window cannot be seen through to a picture under it. cadkit then shows the
//! model in the browser (cadkit/web/desktop.py).
use super::Spec;
use gtk::prelude::*;
use std::cell::{Cell, RefCell};
use std::collections::{HashMap, VecDeque};
use std::rc::Rc;
use std::sync::{Arc, mpsc};
use std::time::{Duration, Instant};
use wayland_client::globals::{GlobalListContents, registry_queue_init};
use wayland_client::protocol::{wl_compositor::WlCompositor, wl_region::WlRegion, wl_registry::WlRegistry, wl_subcompositor::WlSubcompositor, wl_subsurface::WlSubsurface, wl_surface::WlSurface};
use wayland_client::{Connection, Dispatch, EventQueue, Proxy, QueueHandle};
use wayland_protocols::wp::color_management::v1::client::{
    wp_color_management_surface_feedback_v1::{self, WpColorManagementSurfaceFeedbackV1}, wp_color_management_surface_v1::WpColorManagementSurfaceV1, wp_color_manager_v1::{self, Feature, Primaries, RenderIntent, TransferFunction, WpColorManagerV1}, wp_image_description_creator_params_v1::WpImageDescriptionCreatorParamsV1, wp_image_description_info_v1::{self, WpImageDescriptionInfoV1}, wp_image_description_v1::{self, WpImageDescriptionV1},
};
use wayland_protocols::wp::fractional_scale::v1::client::{wp_fractional_scale_manager_v1::WpFractionalScaleManagerV1, wp_fractional_scale_v1::{self, WpFractionalScaleV1}};
use wayland_protocols::wp::viewporter::client::{wp_viewport::WpViewport, wp_viewporter::WpViewporter};
pub use wry::dpi::{PhysicalPosition, PhysicalSize};

pub mod cap;
pub mod dda;
pub mod hdr;
pub mod wgc;

pub const BACKENDS: &[&str] = &["vulkan"];
/// 8 bit, sRGB: what a Wayland surface without a colour description is taken for. (HDR is handed over as
/// floats: main.rs `screen_range` changes the surface when it is chosen.)
pub const FLOAT_SURFACE: bool = false;

/// What the desktop knows the program by: the name of its .desktop file (cadkit/web/desktop.py), whose
/// name and icon the taskbar then shows.
pub const APP_ID: &str = "cadkit-viewer";

// ── the loop ─────────────────────────────────────────────────────────────────────────────────────────
#[derive(Clone, Copy, Debug)]
pub enum ControlFlow {
    WaitUntil(Instant),
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct WindowId(usize);

#[derive(Clone, Debug)]
#[allow(dead_code)] // (Moved's place: no one is told it here, and no one reads it)
pub enum WindowEvent {
    CloseRequested,
    Resized(PhysicalSize<u32>),
    Moved(PhysicalPosition<i32>),
    ScaleFactorChanged { scale_factor: f64 },
    Focused(bool),
    RedrawRequested,
}

pub trait ApplicationHandler<T> {
    fn resumed(&mut self, event_loop: &ActiveEventLoop);
    fn user_event(&mut self, event_loop: &ActiveEventLoop, event: T);
    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop);
    fn window_event(&mut self, event_loop: &ActiveEventLoop, id: WindowId, event: WindowEvent);
}

pub struct ActiveEventLoop {
    exit: Cell<bool>,
    flow: Cell<Option<ControlFlow>>,
}

impl ActiveEventLoop {
    pub fn exit(&self) {
        self.exit.set(true);
    }
    pub fn set_control_flow(&self, f: ControlFlow) {
        self.flow.set(Some(f));
    }
}

pub struct EventLoopProxy<T: 'static>(mpsc::Sender<T>);

impl<T> Clone for EventLoopProxy<T> {
    fn clone(&self) -> Self {
        EventLoopProxy(self.0.clone())
    }
}

impl<T> EventLoopProxy<T> {
    pub fn send_event(&self, e: T) -> Result<(), &'static str> {
        self.0.send(e).map_err(|_| "the loop has ended")?;
        gtk::glib::MainContext::default().wakeup();
        Ok(())
    }
}

pub struct EventLoop<T: 'static> {
    tx: mpsc::Sender<T>,
    rx: mpsc::Receiver<T>,
}

pub struct EventLoopBuilder<T>(std::marker::PhantomData<T>);

impl<T> EventLoopBuilder<T> {
    pub fn build(self) -> Result<EventLoop<T>, String> {
        gtk::glib::set_prgname(Some(APP_ID));
        gtk::glib::set_application_name(crate::app::APP_TITLE);
        gtk::gdk::set_allowed_backends("wayland");
        gtk::init().map_err(|e| format!("no Wayland desktop to put a window on ({e})"))?;
        let (tx, rx) = mpsc::channel();
        Ok(EventLoop { tx, rx })
    }
}

impl<T> EventLoop<T> {
    pub fn with_user_event() -> EventLoopBuilder<T> {
        EventLoopBuilder(std::marker::PhantomData)
    }
    pub fn create_proxy(&self) -> EventLoopProxy<T> {
        EventLoopProxy(self.tx.clone())
    }

    /// GTK's events, then what was sent to the loop, then the window's, then one picture if one is asked for;
    /// then asleep until there is something, or until the time the program gave.
    pub fn run_app(self, app: &mut impl ApplicationHandler<T>) -> Result<(), String> {
        let el = ActiveEventLoop { exit: Cell::new(false), flow: Cell::new(None) };
        app.resumed(&el);
        let ctx = gtk::glib::MainContext::default();
        while !el.exit.get() {
            // (a bound on it: the page is never kept waiting by a picture, nor the picture by a page)
            let t = Instant::now();
            while gtk::events_pending() && t.elapsed() < Duration::from_millis(8) {
                gtk::main_iteration_do(false);
            }
            while let Ok(e) = self.rx.try_recv() {
                app.user_event(&el, e);
            }
            watch_scale();
            while let Some((id, e)) = QUEUE.with(|q| q.borrow_mut().pop_front()) {
                app.window_event(&el, id, e);
            }
            if let Some(id) = REDRAW.with(|r| r.take()) {
                app.window_event(&el, id, WindowEvent::RedrawRequested);
            }
            app.about_to_wait(&el);
            let busy = REDRAW.with(|r| r.get().is_some()) || QUEUE.with(|q| !q.borrow().is_empty());
            if busy || el.exit.get() {
                continue;
            }
            let wait = match el.flow.get() {
                Some(ControlFlow::WaitUntil(t)) => t.saturating_duration_since(Instant::now()),
                None => Duration::from_millis(100),
            };
            if !wait.is_zero() {
                // (a message sent since rx was read has woken the context already: it returns at once)
                let alarm = gtk::glib::timeout_add_local_once(wait.max(Duration::from_millis(1)), || RANG.with(|r| r.set(true)));
                RANG.with(|r| r.set(false));
                ctx.iteration(true);
                if !RANG.with(|r| r.get()) {
                    alarm.remove();
                }
            }
        }
        Ok(())
    }
}

/// The window has come to a screen of another scale (or that screen's was changed).
fn watch_scale() {
    WATCHED.with(|w| {
        let w = w.borrow();
        let Some((win, was)) = w.as_ref().and_then(|(win, was)| Some((win.upgrade()?, was))) else { return };
        let k = win.scale_factor();
        if hdr::changed() {
            // (main.rs asks about the screen when the window has moved)
            QUEUE.with(|q| q.borrow_mut().push_back((win.id(), WindowEvent::Moved(PhysicalPosition::new(0, 0)))));
        }
        if was.replace(k) != k {
            settle(&win.win, &win.over, &win.under);
            QUEUE.with(|q| {
                let mut q = q.borrow_mut();
                q.push_back((win.id(), WindowEvent::ScaleFactorChanged { scale_factor: k }));
                q.push_back((win.id(), WindowEvent::Resized(win.inner_size())));
            });
        }
    });
}

thread_local! {
    static QUEUE: RefCell<VecDeque<(WindowId, WindowEvent)>> = const { RefCell::new(VecDeque::new()) };
    static REDRAW: Cell<Option<WindowId>> = const { Cell::new(None) };
    static RANG: Cell<bool> = const { Cell::new(false) };
    static WATCHED: RefCell<Option<(std::sync::Weak<Window>, Cell<f64>)>> = const { RefCell::new(None) };
    static TOKEN: RefCell<Option<String>> = const { RefCell::new(None) };
}

// ── the picture's surface ────────────────────────────────────────────────────────────────────────────
#[derive(Default)]
struct Wl {
    /// the scale the desktop shows the window at, if it says (1.45, where GTK knows 1 and 2)
    scale: Option<f64>,
    /// what the desktop would like the picture to be: how bright the screen's white is, and its brightest
    light: hdr::Light,
    /// (the same, as it is being told)
    told: hdr::Light,
    /// what can be said of a picture here, of the four things an HDR one needs said
    can: [bool; 4],
    /// the picture's description, once the desktop has taken it
    ready: Option<bool>,
}

// THE SCREEN'S DYNAMIC RANGE, as the desktop says it for the window (and again whenever it changes: another
// screen, HDR turned on, the brightness of white moved).
impl Dispatch<WpColorManagerV1, ()> for Wl {
    fn event(s: &mut Self, _: &WpColorManagerV1, e: wp_color_manager_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wayland_client::WEnum::Value;
        use wp_color_manager_v1::Event as E;
        match e {
            E::SupportedFeature { feature: Value(Feature::Parametric) } => s.can[0] = true,
            E::SupportedFeature { feature: Value(Feature::SetLuminances) } => s.can[1] = true,
            E::SupportedFeature { feature: Value(Feature::SetMasteringDisplayPrimaries) } => s.can[2] = true,
            E::SupportedTfNamed { tf: Value(TransferFunction::ExtLinear) } => s.can[3] = true,
            _ => {}
        }
    }
}
wayland_client::delegate_noop!(Wl: WpColorManagementSurfaceV1);
wayland_client::delegate_noop!(Wl: WpImageDescriptionCreatorParamsV1);
/// (the picture's own description: `Under::dress`)
struct Own;
impl Dispatch<WpImageDescriptionV1, Own> for Wl {
    fn event(s: &mut Self, _: &WpImageDescriptionV1, e: wp_image_description_v1::Event, _: &Own, _: &Connection, _: &QueueHandle<Self>) {
        s.ready = Some(!matches!(e, wp_image_description_v1::Event::Failed { .. }));
    }
}
impl Dispatch<WpColorManagementSurfaceFeedbackV1, ()> for Wl {
    fn event(_: &mut Self, f: &WpColorManagementSurfaceFeedbackV1, e: wp_color_management_surface_feedback_v1::Event, _: &(), c: &Connection, qh: &QueueHandle<Self>) {
        if let wp_color_management_surface_feedback_v1::Event::PreferredChanged { .. } = e {
            f.get_preferred_parametric(qh, ());
            let _ = c.flush();
        }
    }
}
impl Dispatch<WpImageDescriptionV1, ()> for Wl {
    fn event(s: &mut Self, d: &WpImageDescriptionV1, e: wp_image_description_v1::Event, _: &(), c: &Connection, qh: &QueueHandle<Self>) {
        match e {
            wp_image_description_v1::Event::Ready { .. } => {
                s.told = hdr::Light::default();
                d.get_information(qh, ());
                d.destroy();
            }
            wp_image_description_v1::Event::Failed { .. } => d.destroy(),
            _ => {}
        }
        let _ = c.flush();
    }
}
impl Dispatch<WpImageDescriptionInfoV1, ()> for Wl {
    fn event(s: &mut Self, _: &WpImageDescriptionInfoV1, e: wp_image_description_info_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wp_image_description_info_v1::Event as E;
        match e {
            E::Luminances { max_lum, reference_lum, .. } => (s.told.white, s.told.peak) = (reference_lum as f32, s.told.peak.max(max_lum as f32)),
            E::TargetLuminance { max_lum, .. } => s.told.peak = max_lum as f32,
            E::Primaries { r_x, .. } => s.told.wide = r_x >= 700_000,
            E::Done => s.light = s.told,
            _ => {}
        }
    }
}

wayland_client::delegate_noop!(Wl: WpFractionalScaleManagerV1);
wayland_client::delegate_noop!(Wl: WpViewporter);
wayland_client::delegate_noop!(Wl: WpViewport);

impl Dispatch<WpFractionalScaleV1, ()> for Wl {
    fn event(s: &mut Self, _: &WpFractionalScaleV1, e: wp_fractional_scale_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wp_fractional_scale_v1::Event::PreferredScale { scale } = e {
            s.scale = Some(scale as f64 / 120.0);
        }
    }
}

wayland_client::delegate_noop!(Wl: WlCompositor);
wayland_client::delegate_noop!(Wl: WlSubcompositor);
wayland_client::delegate_noop!(Wl: WlSubsurface);
wayland_client::delegate_noop!(Wl: WlRegion);
wayland_client::delegate_noop!(Wl: ignore WlSurface);

impl Dispatch<WlRegistry, GlobalListContents> for Wl {
    fn event(_: &mut Self, _: &WlRegistry, _: <WlRegistry as Proxy>::Event, _: &GlobalListContents, _: &Connection, _: &QueueHandle<Self>) {}
}

/// The surface under the window: GDK's own connection, a queue of ours.
struct Under {
    conn: Connection,
    surface: WlSurface,
    sub: WlSubsurface,
    /// THE PICTURE HAS THE SCREEN'S OWN PIXELS, one for one: its size on the desktop is said apart from its
    /// buffer's. (At GTK's whole scale, 2 for a screen at 1.45, the card drew twice the pixels that were
    /// shown, and the desktop blurred them down.) None: the desktop cannot, and GTK's scale is used.
    port: Option<WpViewport>,
    /// says what the picture's numbers mean (HDR); and the picture's own words to it, once there are any
    colour: Option<WpColorManagerV1>,
    dress: RefCell<Option<WpColorManagementSurfaceV1>>,
    queue: RefCell<(EventQueue<Wl>, Wl)>,
    display: *mut std::ffi::c_void,
}

impl Under {
    fn new(win: &gtk::Window) -> Result<Under, String> {
        let gdk = win.window().ok_or("the window has no surface")?;
        unsafe {
            let display = gdk_wayland_sys::gdk_wayland_display_get_wl_display(gdk.display().as_ptr() as *mut _);
            let parent = gdk_wayland_sys::gdk_wayland_window_get_wl_surface(gdk.as_ptr() as *mut _);
            if display.is_null() || parent.is_null() {
                return Err("the window is not on a Wayland desktop".into());
            }
            let conn = Connection::from_backend(wayland_backend::client::Backend::from_foreign_display(display as *mut _));
            let (globals, mut queue) = registry_queue_init::<Wl>(&conn).map_err(|e| e.to_string())?;
            let qh = queue.handle();
            let compositor: WlCompositor = globals.bind(&qh, 4..=6, ()).map_err(|e| e.to_string())?;
            let subs: WlSubcompositor = globals.bind(&qh, 1..=1, ()).map_err(|e| e.to_string())?;
            let id = wayland_backend::client::ObjectId::from_ptr(WlSurface::interface(), parent as *mut _).map_err(|e| e.to_string())?;
            let parent = WlSurface::from_id(&conn, id).map_err(|e| e.to_string())?;
            let surface = compositor.create_surface(&qh, ());
            let sub = subs.get_subsurface(&surface, &parent, &qh, ());
            sub.place_below(&parent);
            // its frames are shown as they come, not held until GTK next draws
            sub.set_desync();
            // the pointer is the window's, all over
            let none = compositor.create_region(&qh, ());
            surface.set_input_region(Some(&none));
            none.destroy();
            let mut wl = Wl::default();
            let mut port = None;
            let mut colour = None;
            if let (Ok(m), Ok(v)) = (globals.bind::<WpFractionalScaleManagerV1, _, _>(&qh, 1..=1, ()), globals.bind::<WpViewporter, _, _>(&qh, 1..=1, ())) {
                // (asked of the window's own surface: it is on the screen already, so the answer comes at once)
                m.get_fractional_scale(&parent, &qh, ());
                port = Some(v.get_viewport(&surface, &qh, ()));
            }
            if let Ok(m) = globals.bind::<WpColorManagerV1, _, _>(&qh, 1..=1, ()) {
                m.get_surface_feedback(&parent, &qh, ()).get_preferred_parametric(&qh, ());
                colour = Some(m);
                // (the description, then what is in it)
                for _ in 0..2 {
                    queue.roundtrip(&mut wl).map_err(|e| e.to_string())?;
                }
            }
            queue.roundtrip(&mut wl).map_err(|e| e.to_string())?;
            hdr::say(wl.light);
            Ok(Under { conn, surface, sub, port, colour, dress: RefCell::new(None), queue: RefCell::new((queue, wl)), display })
        }
    }
}

impl Under {
    fn can_hdr(&self) -> bool {
        self.colour.is_some() && self.queue.borrow().1.can == [true; 4]
    }

    /// THE PICTURE IS HDR up to `peak` nits (None: an ordinary one again), from its next frame on. It is said
    /// here and not left to the driver (a Vulkan surface in scRGB): NVIDIA's says only that 1.0 is 80 nits, as
    /// the brightest there is, and KWin then cut the picture there, at 0.4 of white (2026-12-16: 253 shown as
    /// 167). The driver says nothing of a surface in plain sRGB, whatever its format, so that is what it has:
    /// the two must never both speak (the desktop ends a program that does).
    fn dress(&self, peak: Option<f32>) -> Result<(), String> {
        let Some(m) = self.colour.as_ref() else { return Err("the desktop has no colour management".into()) };
        let mut q = self.queue.borrow_mut();
        let (queue, wl) = &mut *q;
        let qh = queue.handle();
        let mut dress = self.dress.borrow_mut();
        let Some(peak) = peak else {
            if let Some(d) = dress.take() {
                d.unset_image_description();
                d.destroy();
            }
            return self.conn.flush().map_err(|e| e.to_string());
        };
        let p = m.create_parametric_creator(&qh, ());
        p.set_primaries_named(Primaries::Srgb);
        p.set_tf_named(TransferFunction::ExtLinear);
        p.set_luminances(0, 80, hdr::WHITE as u32);
        p.set_mastering_luminance(0, peak.ceil() as u32);
        p.set_max_cll(peak.ceil() as u32);
        let d = p.create(&qh, Own);
        wl.ready = None;
        while wl.ready.is_none() {
            queue.roundtrip(wl).map_err(|e| e.to_string())?;
        }
        if wl.ready == Some(true) {
            dress.get_or_insert_with(|| m.get_surface(&self.surface, &qh, ())).set_image_description(&d, RenderIntent::Perceptual);
        }
        d.destroy();
        self.conn.flush().map_err(|e| e.to_string())?;
        if wl.ready == Some(true) { Ok(()) } else { Err("the desktop does not take the HDR picture's description".into()) }
    }

    /// The scale as it is now, what the desktop has said since taken in.
    fn scale(&self) -> Option<f64> {
        let mut q = self.queue.borrow_mut();
        let (queue, wl) = &mut *q;
        let _ = queue.dispatch_pending(wl);
        hdr::say(wl.light);
        wl.scale.filter(|_| self.port.is_some())
    }
}

// ── the window ───────────────────────────────────────────────────────────────────────────────────────
type Places = Rc<RefCell<HashMap<gtk::Widget, gtk::gdk::Rectangle>>>;

pub struct Window {
    win: gtk::Window,
    /// the pages' places in it are given, not worked out by GTK
    over: gtk::Overlay,
    places: Places,
    under: Under,
    iconified: Rc<Cell<bool>>,
}

/// A screen: its name, and how often it shows a picture.
pub struct Monitor(gtk::gdk::Monitor);

impl Monitor {
    pub fn name(&self) -> Option<String> {
        let g = self.0.geometry();
        Some(format!("{} {},{}", self.0.model().map(|m| m.to_string()).unwrap_or_default(), g.x(), g.y()))
    }
    pub fn refresh_rate_millihertz(&self) -> Option<u32> {
        Some(self.0.refresh_rate() as u32).filter(|r| *r > 0)
    }
}

impl Window {
    pub fn id(&self) -> WindowId {
        WindowId(self.win.as_ptr() as usize)
    }
    pub fn scale_factor(&self) -> f64 {
        self.under.scale().unwrap_or(self.win.scale_factor() as f64)
    }
    pub fn inner_size(&self) -> PhysicalSize<u32> {
        let (a, s) = (self.over.allocation(), self.scale_factor());
        PhysicalSize::new((a.width() as f64 * s).round() as u32, (a.height() as f64 * s).round() as u32)
    }
    /// (a Wayland window is not told where it is, nor may it say where to be)
    pub fn outer_position(&self) -> Result<PhysicalPosition<i32>, String> {
        Ok(PhysicalPosition::new(0, 0))
    }
    pub fn set_outer_position(&self, _: PhysicalPosition<i32>) {}
    pub fn request_inner_size(&self, s: PhysicalSize<u32>) -> Option<PhysicalSize<u32>> {
        let k = self.scale_factor();
        self.win.resize((s.width as f64 / k).round() as i32, (s.height as f64 / k).round() as i32);
        None
    }
    pub fn title(&self) -> String {
        self.win.title().map(|t| t.to_string()).unwrap_or_default()
    }
    pub fn set_title(&self, t: &str) {
        self.win.set_title(t);
    }
    pub fn is_minimized(&self) -> Option<bool> {
        Some(self.iconified.get())
    }
    pub fn set_minimized(&self, on: bool) {
        if on { self.win.iconify() } else { self.win.deiconify() }
    }
    pub fn is_maximized(&self) -> bool {
        self.win.is_maximized()
    }
    pub fn current_monitor(&self) -> Option<Monitor> {
        self.win.display().monitor_at_window(&self.win.window()?).map(Monitor)
    }
    pub fn request_redraw(&self) {
        REDRAW.with(|r| r.set(Some(self.id())));
        gtk::glib::MainContext::default().wakeup();
    }
    /// In front, with the desktop's leave if this was started with it (`activated`); without, the desktop
    /// shows that the window asks to be seen.
    pub fn focus_window(&self) {
        if let Some(t) = TOKEN.with(|t| t.borrow_mut().take()) {
            self.win.set_startup_id(&t);
        }
        self.win.present();
    }
}

/// The picture stands exactly under the pages: at the window's content, in the window's scale.
fn settle(win: &gtk::Window, over: &gtk::Overlay, u: &Under) {
    if let Some((x, y)) = over.translate_coordinates(win, 0, 0) {
        u.sub.set_position(x, y);
    }
    let a = over.allocation();
    match &u.port {
        Some(p) if a.width() > 0 && a.height() > 0 => p.set_destination(a.width(), a.height()),
        Some(_) => {}
        None => u.surface.set_buffer_scale(win.scale_factor()),
    }
    let _ = u.conn.flush();
    win.queue_draw(); // (a subsurface's place is taken up when its window next draws)
}

pub fn create_window(_: &ActiveEventLoop, spec: &Spec) -> (Arc<Window>, String) {
    let mut said = String::new();
    let win = gtk::Window::new(gtk::WindowType::Toplevel);
    win.set_title(spec.title);
    win.set_app_paintable(true);
    let css = gtk::CssProvider::new();
    let _ = css.load_from_data(b"window, overlay, box { background: transparent; }");
    if let Some(screen) = gtk::gdk::Screen::default() {
        gtk::StyleContext::add_provider_for_screen(&screen, &css, gtk::STYLE_PROVIDER_PRIORITY_APPLICATION);
        match screen.rgba_visual() {
            Some(v) => win.set_visual(Some(&v)),
            None => said += "window: this desktop has no transparency: the picture cannot be seen\n",
        }
    }
    let k = win.scale_factor().max(1);
    let (w, h) = spec.place.as_ref().map(|p| (p.w / k, p.h / k)).unwrap_or((1280, 800));
    win.set_default_size(w, h);
    if let Some(p) = &spec.place {
        said += &format!("window: as it was left: {}x{}{}\n", p.w, p.h, if p.max { ", maximised" } else { "" });
        if p.max {
            win.maximize();
        }
    }
    win.set_keep_above(spec.on_top);
    win.set_accept_focus(!spec.unseen);
    win.set_skip_taskbar_hint(spec.unseen);
    let (over, places) = (gtk::Overlay::new(), Places::default());
    over.add(&gtk::Box::new(gtk::Orientation::Vertical, 0));
    over.connect_get_child_position({
        let places = places.clone();
        move |_, child| places.borrow().get(child).copied()
    });
    win.add(&over);
    win.show_all();
    // the window is there when the desktop has given it its size
    let t = Instant::now();
    while (win.window().is_none() || !win.is_mapped() || over.allocation().width() <= 1) && t.elapsed() < Duration::from_secs(5) {
        gtk::main_iteration_do(false);
    }
    for _ in 0..50 {
        while gtk::events_pending() {
            gtk::main_iteration_do(false);
        }
        std::thread::sleep(Duration::from_millis(2));
    }
    let under = Under::new(&win).unwrap_or_else(|e| panic!("no place for the picture under the window: {e}"));
    let window = Arc::new(Window { win: win.clone(), over: over.clone(), places, under, iconified: Rc::new(Cell::new(false)) });
    // (its size was kept in the screen's pixels, and the screen's scale is known only now)
    if let Some(p) = spec.place.as_ref().filter(|p| !p.max) {
        window.request_inner_size(PhysicalSize::new(p.w as u32, p.h as u32));
    }
    settle(&win, &over, &window.under);
    let id = window.id();
    let push = move |e: WindowEvent| QUEUE.with(|q| q.borrow_mut().push_back((id, e)));
    // CLOSING IS HEARD BEFORE GTK HAS ITS SAY. A drop-down list of a page holds GTK's input ("grab"), on after
    // the desktop has put the list away for a click elsewhere, and GTK throws away a request to close while
    // anything holds it: neither the X nor Alt+F4 did anything (user 2026-12-15).
    gtk::gdk::Event::set_handler(Some({
        let win = win.clone();
        move |e: &mut gtk::gdk::Event| {
            if e.event_type() == gtk::gdk::EventType::Delete && e.window() == win.window() {
                push(WindowEvent::CloseRequested);
            } else {
                gtk::main_do_event(e);
            }
        }
    }));
    // (weak: the window owns the widget that would otherwise own it)
    let me = Arc::downgrade(&window);
    WATCHED.with(|w| *w.borrow_mut() = Some((me.clone(), Cell::new(window.scale_factor()))));
    over.connect_size_allocate({
        let last = Cell::new(window.inner_size());
        let me = me.clone();
        move |_, _| {
            let Some(w) = me.upgrade() else { return };
            let s = w.inner_size();
            if s != last.replace(s) {
                settle(&w.win, &w.over, &w.under);
                push(WindowEvent::Resized(s));
            }
        }
    });
    win.connect_configure_event(move |_, _| {
        push(WindowEvent::Moved(PhysicalPosition::new(0, 0)));
        false
    });
    win.connect_window_state_event({
        let (iconified, was) = (window.iconified.clone(), Cell::new(None));
        move |_, e| {
            let s = e.new_window_state();
            iconified.set(s.contains(gtk::gdk::WindowState::ICONIFIED));
            let f = s.contains(gtk::gdk::WindowState::FOCUSED);
            if was.replace(Some(f)) != Some(f) {
                push(WindowEvent::Focused(f));
            }
            gtk::glib::Propagation::Proceed
        }
    });
    (window, said)
}

/// The window's pixels to one of a page's: the page counts at GTK's whole scale, the window at the screen's.
pub fn page_px(w: &Window) -> f64 {
    w.scale_factor() / w.win.scale_factor() as f64
}

pub fn handle(w: &Window) -> isize {
    w.win.as_ptr() as isize
}

/// Can the picture be HDR here?
pub fn can_hdr(w: &Window) -> bool {
    w.under.can_hdr()
}

/// The picture is HDR up to `peak` nits (floats, 1.0 = 80 nits), or an ordinary one again: see `Under::dress`.
pub fn dress(w: &Window, peak: Option<f32>) -> Result<(), String> {
    w.under.dress(peak)
}

pub fn surface(instance: &wgpu::Instance, window: &Arc<Window>) -> Result<wgpu::Surface<'static>, String> {
    use raw_window_handle::{RawDisplayHandle, RawWindowHandle, WaylandDisplayHandle, WaylandWindowHandle};
    use std::ptr::NonNull;
    let u = &window.under;
    let (d, s) = (NonNull::new(u.display).ok_or("no display")?, NonNull::new(u.surface.id().as_ptr() as *mut _).ok_or("no surface")?);
    // (both outlive it: Gfx holds the surface before the window)
    unsafe {
        instance.create_surface_unsafe(wgpu::SurfaceTargetUnsafe::RawHandle {
            raw_display_handle: Some(RawDisplayHandle::Wayland(WaylandDisplayHandle::new(d))),
            raw_window_handle: RawWindowHandle::Wayland(WaylandWindowHandle::new(s)),
        })
    }
    .map_err(|e| e.to_string())
}

// ── the pages ────────────────────────────────────────────────────────────────────────────────────────
/// A web page in the window, at a place it is given.
pub struct Page {
    web: wry::WebView,
    holder: gtk::Box,
    over: gtk::Overlay,
    places: Places,
    window: std::sync::Weak<Window>,
}

pub fn attach(b: wry::WebViewBuilder, window: &Arc<Window>, at: wry::Rect) -> Result<Page, String> {
    use wry::WebViewBuilderExtUnix;
    let holder = gtk::Box::new(gtk::Orientation::Vertical, 0);
    let web = b.build_gtk(&holder).map_err(|e| e.to_string())?;
    full_rate(&web);
    let p = Page { web, holder, over: window.over.clone(), places: window.places.clone(), window: Arc::downgrade(window) };
    let _ = p.set_bounds(at);
    p.over.add_overlay(&p.holder);
    p.holder.show_all();
    Ok(p)
}

/// WebKit holds a page to about 60 updates a second whatever the screen does. The view is turned by the page
/// and the picture follows it, so it is let go as often as the screen shows a picture.
fn full_rate(web: &wry::WebView) {
    use std::ffi::{CStr, c_char, c_int, c_void};
    use wry::WebViewExtUnix;
    unsafe extern "C" {
        fn webkit_web_view_get_settings(web: *mut c_void) -> *mut c_void;
        fn webkit_settings_get_all_features() -> *mut c_void;
        fn webkit_feature_list_get_length(list: *mut c_void) -> usize;
        fn webkit_feature_list_get(list: *mut c_void, i: usize) -> *mut c_void;
        fn webkit_feature_list_unref(list: *mut c_void);
        fn webkit_feature_get_identifier(f: *mut c_void) -> *const c_char;
        fn webkit_settings_set_feature_enabled(settings: *mut c_void, f: *mut c_void, on: c_int);
    }
    unsafe {
        let settings = webkit_web_view_get_settings(web.webview().as_ptr() as *mut c_void);
        let list = webkit_settings_get_all_features();
        if settings.is_null() || list.is_null() {
            return;
        }
        for i in 0..webkit_feature_list_get_length(list) {
            let f = webkit_feature_list_get(list, i);
            if CStr::from_ptr(webkit_feature_get_identifier(f)).to_bytes() == b"PreferPageRenderingUpdatesNear60FPSEnabled" {
                webkit_settings_set_feature_enabled(settings, f, 0);
            }
        }
        webkit_feature_list_unref(list);
    }
}

impl Page {
    pub fn set_bounds(&self, r: wry::Rect) -> wry::Result<()> {
        let k = self.window.upgrade().map_or(1.0, |w| w.scale_factor());
        let (p, s) = (r.position.to_logical::<i32>(k), r.size.to_logical::<i32>(k));
        self.places.borrow_mut().insert(self.holder.clone().upcast(), gtk::gdk::Rectangle::new(p.x, p.y, s.width.max(1), s.height.max(1)));
        self.over.queue_resize();
        Ok(())
    }
    pub fn set_visible(&self, on: bool) -> wry::Result<()> {
        self.holder.set_visible(on);
        Ok(())
    }
}

impl std::ops::Deref for Page {
    type Target = wry::WebView;
    fn deref(&self) -> &wry::WebView {
        &self.web
    }
}

impl Drop for Page {
    fn drop(&mut self) {
        self.places.borrow_mut().remove(self.holder.upcast_ref::<gtk::Widget>());
        self.over.remove(&self.holder);
    }
}

// ── coming in front ──────────────────────────────────────────────────────────────────────────────────
/// The desktop's leave for what it started to come in front (the launcher puts it in the environment): a
/// second start hands it to the program that is running, which has the window.
pub fn activation() -> Option<String> {
    std::env::var("XDG_ACTIVATION_TOKEN").ok().filter(|t| !t.is_empty())
}

pub fn activated(token: &str) {
    TOKEN.with(|t| *t.borrow_mut() = Some(token.to_string()));
}
