//! The desktop viewer: the REAL web viewer page (cadkit/web/viewer/index.html), transparent, in the system's
//! web engine (WebView2, WebKitGTK) over a native path tracer in one window. Windows and Linux: what differs
//! between them is in platform/, the rest is one program. The page is the whole UI and says what the picture is of; this
//! draws the picture.
//!   desk.exe                    THE APP (installed as CadkitViewer.exe): one window, a tab a project
//!   desk.exe <url>              one page of a cadkit server (python3.12 -m cadkit.web.view --serve), no tabs
//!   desk.exe [url] --selftest   that one page driven through its own controls, captures into ./out, exits
//!                               (--selftest=quality,idle,...: only those parts of it; url defaults to
//!                               http://127.0.0.1:8161/)
//!
//! THE APP stands on its own: no Python, no server. It serves each tab's page itself (the page built into
//! this program, tabs.rs) with the files of the project's model folder read from disk, under an address of
//! the project's own; reads the model for its picture from the same folder; and remembers, in a `data`
//! folder beside the folder the program is in (<home>/app/CadkitViewer.exe -> <home>/data), the tabs that
//! were open, every project ever opened, and the window's place. There is ONE of it: it listens on
//! 127.0.0.1:8136 (door.rs), a second start hands over what it was asked to open and ends, and a build
//! (cadkit.web.view.show) says through the same door that a project has a new model.
//!   --open <model folder>   that project's tab, in front      --data-root <dir>   the data folder
//!   --page <file>           the viewer page from this file, for working on the page (it reloads on edit)
//!   --probe                 answers /test/... through the door too (state, captures, input): for checks.
//!                           Its door is 127.0.0.1:18136, not the app's, so a test runs beside the user's
//!                           window and never closes it (with its own --data-root, never their tabs)
//!   --port <n>              the door on another port (else CADKIT_DESKTOP_PORT, else 8136, or 18136 for --probe)
//! One content webview a tab, made when the tab is first shown and hidden while another is; ONE renderer.
//! A tab that is left keeps its model ON THE CARD (the last few: KEEP_SCENES), so coming back to it is a
//! picture at once; its page is then asked to say its whole state again.
//!
//! Options: --out <dir>; --backend vulkan|dx12 (default: vulkan, else dx12 if it can trace, which needs the
//! dxcompiler.dll of an installed Windows SDK, or --dxc <path>); --state <file> where the window's place is kept
//! (default: desk-window.json beside the exe).
//! DESK_LAYERS=1 in the environment: the layer lines on, for a --selftest, which keeps no settings.
//! DESK_TRACE=1 in the environment: every message, frame and key the shell sees, with its time, written to
//! trace.txt in the --out folder at the end.
//! DLSS (on unless DESK_DLSS=0): NVIDIA's Ray Reconstruction cleans the picture while it moves, on Vulkan with an RTX card,
//! if this was built with it (cargo feature `dlss`: cadkit/web/desktop.py turns it on when NVIDIA's SDK is on
//! the machine). It costs ~3.5 ms a frame (RTX 5090, 1280x800, 2026-10-16: 218 -> 147 fps at rest).
//! With it a moving frame never falls under 24 fps: it is traced smaller and enlarged when it would
//! (gpu.rs `note_frame`; DESK_FLOOR_FPS=n tries another floor, to see that on a card too fast to need it).
//!
//! What the page sends (window.ipc.postMessage, JSON, at most one a frame, only what changed):
//!   {t:"view", cam:[16], fov, near, far, w, h,      the page camera's matrixWorld; the size it projects onto
//!    hidden:[names], sel:[names],                   whole lists
//!    poses:{name:[16]},                             matrixWorld of each part the rig has moved (merged)
//!    clip:[nx,ny,nz,c]|null,                        section plane, CAD frame, kept where n.p + c >= 0
//!    sun:[3], sun_strength, bg:[3],                 the page's light and backdrop
//!    glb:"http://.../assembly.glb?v=..."}           the model file, whenever the page has (re)loaded one
// (no console window when it is started from the taskbar; see cap::attach_console)
#![cfg_attr(windows, windows_subsystem = "windows")]

mod app;
mod door;
mod gpu;
mod http;
mod platform;
mod prefs;
mod scene;
mod tabs;

use app::APP_TITLE;
use glam::Vec3;
use gpu::{Camera, Renderer};
use platform::{ActiveEventLoop, ApplicationHandler, ControlFlow, EventLoop, EventLoopProxy, Page, PhysicalPosition, PhysicalSize, Window, WindowEvent, WindowId, cap, dda, hdr, wgc};
use prefs::Prefs;
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// The program's version, and when this copy of it was built (build.rs): what /ping answers.
const VERSION: &str = concat!(env!("CARGO_PKG_VERSION"), "+", env!("CADKIT_BUILT"));

/// DESK_TRACE=1: what happened when (ms since the epoch, as the page's clock has it too), kept in memory
/// and written to <out>/trace.txt at the end. For finding out who waits for whom.
static TRACE: std::sync::Mutex<Option<Vec<(f64, String)>>> = std::sync::Mutex::new(None);

fn tr(f: impl FnOnce() -> String) {
    if let Ok(mut t) = TRACE.lock() {
        if let Some(v) = t.as_mut() {
            let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64() * 1e3).unwrap_or(0.0);
            v.push((now % 1e7, f()));
        }
    }
}

enum Ev {
    Ipc(String),
    /// (url, the model or why not, ms to fetch and read)
    Model(String, Result<scene::Scene, String>, f64),
    /// a selftest service has finished: (request id, its result as JSON)
    Done(u64, String),
    /// the page's title has changed
    Title(String),
    /// the app: a message from the page of the tab with this id
    TabIpc(u64, String),
    /// the app: a message from the tab strip
    Strip(String),
    /// the app: a request through the control door
    Door(door::Req),
}

struct Gfx {
    /// the one page of a cadkit server (None in the app: there the pages are the tabs')
    webview: Option<Page>,
    /// the app's tab strip and projects list
    strip: Option<Page>,
    ctx: wry::WebContext,
    /// whose files each page address is for (tabs::key -> the project's folder, the page's own file if not built in)
    hosts: tabs::Hosts,
    surface: wgpu::Surface<'static>,
    config: wgpu::SurfaceConfiguration,
    r: Renderer,
    window: Arc<Window>,
    hwnd: isize,
    backend: String,
    /// how long the view must have stood still before the picture is refined: see redraw
    hold: Duration,
    /// the screen the window was last seen on (see `screen_curve`)
    monitor: Option<String>,
    info: wgpu::AdapterInfo,
    /// DLSS here: "ok", or why not -- "build" (built without it), "backend" (not Vulkan), "env" (DESK_DLSS=0),
    /// "vendor" (not an NVIDIA card), "driver" (the driver or the card does not offer Ray Reconstruction)
    dlss_why: &'static str,
    /// a moving frame's time on the card, ms, when the settings leave it to the display's refresh
    budget_auto: f32,
    /// an 8-bit surface that can be made a float one for HDR: the 8-bit format it has otherwise
    hdr_surface: Option<wgpu::TextureFormat>,
    /// prefs `range`, for `screen_range`
    range: String,
}

/// Vulkan on an HDR Windows screen: the picture is decoded with a plain 2.4 power there, so the renderer
/// encodes for it (hdr.rs). Looked at when the window reaches another screen. DESK_POWER_OUT=1|0 forces it.
fn with_curve(mut g: Gfx, mut said: String) -> (Gfx, String) {
    screen_curve(&mut g);
    if g.r.power_out {
        said += "
screen: HDR, so the picture is encoded for a plain 2.4 power (Vulkan)";
    }
    if g.config.format == wgpu::TextureFormat::Rgba16Float {
        said += &format!("
float surface: linear x {:.3} (the screen's SDR white, 1.0 = 80 nits)", g.r.white);
        if g.r.hdr {
            said += &format!("; HDR up to {:.0} nits", g.r.peak * 80.0);
        }
    }
    (g, said)
}

fn screen_curve(g: &mut Gfx) -> bool {
    let m = g.window.current_monitor().and_then(|m| m.name());
    if g.monitor.is_some() && g.monitor == m {
        // (the same screen, but it may have been put into or out of HDR: Linux says so, as a move)
        return !platform::FLOAT_SURFACE && screen_range(g);
    }
    g.monitor = m;
    let was = (g.r.power_out, g.r.white);
    if g.config.format == wgpu::TextureFormat::Rgba16Float {
        g.r.set_white(hdr::sdr_white(g.hwnd).unwrap_or(1.0));
        screen_range(g);
    } else {
        let on = match std::env::var("DESK_POWER_OUT").as_deref() {
            Ok("1") => true,
            Ok("0") => false,
            _ => platform::FLOAT_SURFACE && g.backend == "vulkan" && !g.r.linear_out && hdr::on_hdr(g.hwnd),
        };
        g.r.set_power_out(on);
        screen_range(g);
    }
    was != (g.r.power_out, g.r.white)
}

/// HDR when it is wanted (prefs `range`, kept in `g.range`), the surface is float and the window's screen is in
/// HDR mode; up to that screen's peak (a screen that does not say: 1000 nits). True when that changed.
///
/// Where the picture is otherwise handed over in 8 bits (Linux), the surface is changed to floats for HDR and
/// back again for SDR.
fn screen_range(g: &mut Gfx) -> bool {
    let mut want = g.range == "hdr" && hdr::on_hdr(g.hwnd);
    if let Some(peak) = hdr::peak_nits(g.hwnd).filter(|p| g.hdr_surface.is_some() && want && (!g.r.hdr || g.r.peak != p / 80.0)) {
        if let Err(e) = platform::dress(&g.window, Some(peak)) {
            eprintln!("HDR: {e}");
            want = false;
        }
    }
    if let Some(f) = g.hdr_surface.filter(|_| want != (g.config.format == wgpu::TextureFormat::Rgba16Float)) {
        if !want {
            let _ = platform::dress(&g.window, None);
        }
        // (plain sRGB to the driver in either case: what the floats are is said by `dress`)
        (g.config.format, g.config.color_space) = if want { (wgpu::TextureFormat::Rgba16Float, wgpu::SurfaceColorSpace::Srgb) } else { (f, wgpu::SurfaceColorSpace::Auto) };
        g.surface.configure(&g.r.device, &g.config);
        g.r.set_surface(g.config.format);
        g.r.set_white(if want { hdr::sdr_white(g.hwnd).unwrap_or(1.0) } else { 1.0 });
    }
    let on = g.range == "hdr" && g.config.format == wgpu::TextureFormat::Rgba16Float && hdr::on_hdr(g.hwnd);
    let peak = if on { hdr::peak_nits(g.hwnd).unwrap_or(1000.0) / 80.0 } else { g.r.peak };
    let was = (g.r.hdr, g.r.peak);
    g.r.set_hdr(on, peak);
    was != (g.r.hdr, g.r.peak)
}

/// The webview covers the whole client area (DESK_WV_FRAC=0.8 leaves the right fifth bare: a control for captures).
fn wv_rect(w: u32, h: u32) -> wry::Rect {
    let frac = std::env::var("DESK_WV_FRAC").ok().and_then(|v| v.parse::<f64>().ok()).unwrap_or(1.0);
    wry::Rect { position: wry::dpi::PhysicalPosition::new(0, 0).into(), size: wry::dpi::PhysicalSize::new((w as f64 * frac) as u32, h).into() }
}

fn rect(x: u32, y: u32, w: u32, h: u32) -> wry::Rect {
    wry::Rect { position: wry::dpi::PhysicalPosition::new(x, y).into(), size: wry::dpi::PhysicalSize::new(w.max(1), h.max(1)).into() }
}

struct Args {
    /// the page of a cadkit server, shown alone; None: the tabbed app
    url: Option<String>,
    /// app: a model folder whose tab to open, in front
    open: Option<String>,
    /// app: where it keeps what it remembers (default: `data` beside the folder the program is in)
    data_root: Option<PathBuf>,
    /// app: the viewer page from this file instead of the one built in
    page: Option<PathBuf>,
    /// app: /test/... is answered through the door, and the window stays above others (for captures)
    probe: bool,
    /// the door's port (--port), over CADKIT_DESKTOP_PORT and the default (door::port)
    port: Option<u16>,
    selftest: bool,
    /// a test run (--selftest, --probe) nobody is to see: off every screen, no taskbar button, never brought
    /// forward (DESK_SHOW=1: seen). The window capture sees it all the same.
    unseen: bool,
    /// the parts of the selftest to run (empty: all)
    only: String,
    out: PathBuf,
    /// "dx12" or "vulkan"; None: dx12 if it can trace rays here, else vulkan
    backend: Option<String>,
    /// dxcompiler.dll for dx12 (ray queries need DXC); found in the Windows SDK if not given
    dxc: Option<String>,
    /// where the window's size and place are kept between runs
    state: Option<PathBuf>,
    /// the webview's data folder (default: webview-data beside the exe)
    data: Option<PathBuf>,
    /// selftest: (from, to) a model folder to copy over the served one, as a rebuild would rewrite it
    recopy: Option<(PathBuf, PathBuf)>,
}

/// The newest dxcompiler.dll of an installed Windows SDK.
fn find_dxc() -> Option<String> {
    let root = PathBuf::from(std::env::var("ProgramFiles(x86)").ok()?).join("Windows Kits").join("10").join("bin");
    let mut found: Vec<PathBuf> = std::fs::read_dir(root).ok()?.filter_map(|e| e.ok()).map(|e| e.path().join("x64").join("dxcompiler.dll")).filter(|p| p.is_file()).collect();
    found.sort();
    found.pop().map(|p| p.to_string_lossy().to_string())
}

/// What the page has said, kept by NAME so it outlives a reload of the model.
#[derive(Default)]
struct View {
    /// its size, in its own pixels (platform::page_px)
    page: Option<(f32, f32)>,
    cam: Option<Camera>,
    hidden: HashSet<String>,
    sel: HashSet<String>,
    poses: HashMap<String, [f32; 12]>,
}

/// A tab's half of the picture while another tab is the one shown: what its page has said, and its model,
/// left on the card (see KEEP_SCENES).
#[derive(Default)]
struct Held {
    view: View,
    names: HashMap<String, usize>,
    part_names: Vec<String>,
    glb_have: String,
    look: Option<gpu::Look>,
    scene: Option<gpu::Parked>,
}

struct Tab {
    id: u64,
    /// the project's model folder
    dir: PathBuf,
    title: String,
    /// its page: made when the tab is first shown
    webview: Option<Page>,
    shown: bool,
    /// its model has been built again since the tab was last looked at
    dot: bool,
    /// the model's stamp (tabs::stamp) when the tab was last looked at
    seen: u128,
    held: Held,
    used: Instant,
}

/// How long a change of tab took, for the log and the checks.
struct Switch {
    to: u64,
    t0: Instant,
    /// its model was still on the card
    kept: bool,
    unpark_ms: f64,
    first_ms: Option<f64>,
    rest_ms: Option<f64>,
}

/// HOW MANY MODELS ARE KEPT ON THE CARD besides the one shown. A kept one comes back in the time of one
/// frame (its buffers and its ray-tracing structures are as they were); one that was let go is read from
/// disk and built again, a second or so for a large assembly. Each costs the card its triangles twice
/// over (a few hundred MB for the largest here), so: the last three left, and no more however many tabs.
const KEEP_SCENES: usize = 3;

/// The tabbed app's own state (None when the program shows one page of a server).
struct Shell {
    data: PathBuf,
    tabs: Vec<Tab>,
    active: Option<usize>,
    /// the projects list is up (always, while no tab is open)
    list: bool,
    /// every project ever opened: [{dir, name, opened}]
    projects: Vec<Value>,
    /// a model's title, read once per build of it: dir -> (the model file's time, title)
    titles: HashMap<String, (u128, String)>,
    next_id: u64,
    /// the strip's height, device px
    top: u32,
    poll_t: Instant,
    switch: Option<Switch>,
    last_switch: Value,
    /// the strip's page is up, and what it was last told
    ready: bool,
    pushed: String,
    note: String,
    /// a capture a probe has asked for, taken once the picture is at rest
    pshot: Option<(String, door::Req, Instant)>,
}

impl Shell {
    fn title(&mut self, dir: &Path) -> String {
        let (k, t) = (tabs::norm(dir), tabs::glb_time(dir));
        match self.titles.get(&k) {
            Some((at, name)) if *at == t => name.clone(),
            _ => {
                let name = tabs::title(dir);
                self.titles.insert(k, (t, name.clone()));
                name
            }
        }
    }
}

/// The page that is the UI now: the server's one page, or the active tab's.
fn page_of<'a>(g: &'a Gfx, shell: &'a Option<Shell>) -> Option<&'a Page> {
    match shell {
        Some(s) => s.active.and_then(|i| s.tabs[i].webview.as_ref()),
        None => g.webview.as_ref(),
    }
}

/// Where the app's webviews stand: the strip along the top (the whole window while the list is up), the
/// active tab's page under it, every other page hidden. A hidden page draws no frames and sends nothing.
fn layout(g: &Gfx, s: &mut Shell) {
    let (w, h) = (g.config.width, g.config.height);
    if let Some(strip) = &g.strip {
        let _ = strip.set_bounds(if s.list { rect(0, 0, w, h) } else { rect(0, 0, w, s.top) });
    }
    let (active, list, top) = (s.active, s.list, s.top);
    for (i, t) in s.tabs.iter_mut().enumerate() {
        let Some(wv) = &t.webview else { continue };
        let on = active == Some(i) && !list;
        if on {
            let _ = wv.set_bounds(rect(0, top, w, h.saturating_sub(top)));
        }
        if on != t.shown {
            let _ = wv.set_visible(on);
            t.shown = on;
        }
    }
}

/// What the app puts into each tab's page before the page's own script: that it is in the shell, and the
/// app's own keys (the page has the keyboard: they are caught there, before the page's handlers, and handed over).
const APP_INIT: &str = "window.cadkitNative = true;
addEventListener('keydown', e => {
  if (e.ctrlKey && !e.altKey && (e.key === 'Tab' || e.key.toLowerCase() === 'w')) {
    e.preventDefault(); e.stopImmediatePropagation();
    window.ipc.postMessage(JSON.stringify({ t: 'Akey', k: e.key === 'Tab' ? (e.shiftKey ? 'prev' : 'next') : 'close' }));
  }
}, true);
";

/// A tab's page: the viewer page from this program, the project's files from its folder, under the
/// project's own address (tabs::respond, tabs::url). The files are read off the window's thread.
fn tab_view(g: &mut Gfx, proxy: &EventLoopProxy<Ev>, id: u64, dir: &Path, page: Option<&Path>, at: wry::Rect) -> Result<Page, String> {
    let proxy = proxy.clone();
    g.hosts.lock().unwrap().insert(tabs::key(dir), (dir.to_path_buf(), page.map(Path::to_path_buf)));
    // WebKitGTK has the protocol once for all the pages of the context (a second one is refused, and the tab
    // would have no page), WebView2 for each page: so whichever page's handler is asked, the address says
    // whose files they are.
    let there = g.ctx.is_custom_protocol_registered("cadkit");
    let mut b = wry::WebViewBuilder::new_with_web_context(&mut g.ctx).with_transparent(true).with_initialization_script(APP_INIT);
    if !there {
        let hosts = g.hosts.clone();
        b = b.with_asynchronous_custom_protocol("cadkit".into(), move |_, req, responder| {
            let host = req.uri().host().and_then(|h| h.split('.').next()).unwrap_or("").to_string();
            let whose = hosts.lock().unwrap().get(&host).cloned();
            std::thread::spawn(move || responder.respond(tabs::respond_for(whose, &req)));
        });
    }
    let b = b
        .with_url(tabs::url(dir))
        .with_ipc_handler(move |req: wry::http::Request<String>| {
            tr(|| format!("ipc in tab {id} {}", kind(req.body())));
            let _ = proxy.send_event(Ev::TabIpc(id, req.into_body()));
        });
    platform::attach(b, &g.window, at)
}

#[derive(Default)]
struct Meas {
    on: bool,
    t_first: Option<Instant>,
    t_last: Option<Instant>,
    msgs: u32,
    gpu: Vec<f64>,
    frame: Vec<f64>,
    spf: Vec<f64>,
}

fn summ(v: &[f64]) -> String {
    if v.is_empty() {
        return "n/a".into();
    }
    let mut s = v.to_vec();
    s.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let q = |p: f64| s[((s.len() - 1) as f64 * p).round() as usize];
    format!("avg {:.2}  p50 {:.2}  p95 {:.2}  max {:.2} (n={})", s.iter().sum::<f64>() / s.len() as f64, q(0.5), q(0.95), s[s.len() - 1], s.len())
}

/// A capture the selftest page has asked for; taken once the picture has come to rest.
struct Shot {
    id: u64,
    name: String,
    req: Value,
    t0: Instant,
}

/// A moving frame to compare with the same view at rest: taken `left` changed frames from now.
struct Snap {
    id: u64,
    name: String,
    left: u32,
}

#[derive(Default)]
struct Test {
    log: String,
    shot: Option<Shot>,
    resize: Option<(u64, u32, u32, Instant)>,
    chrome: isize,
    kept: HashMap<String, Vec<u8>>,
    done: bool,
    snap: Option<Snap>,
    pings: Vec<f64>,
}

struct App {
    args: Args,
    proxy: EventLoopProxy<Ev>,
    /// (before gfx: the tabs' webviews go before the window does)
    shell: Option<Shell>,
    gfx: Option<Gfx>,
    view: View,
    names: HashMap<String, usize>,
    part_names: Vec<String>,
    glb_want: String,
    glb_have: String,
    loading: u32,
    dirty: bool,
    rigid: bool,
    start: Instant,
    last_msg: Instant,
    /// when to go on refining the picture, if that was put off
    refine_at: Option<Instant>,
    /// the enlarging and the picture's size the settings window was last told of: told again when they change
    gfx_said: Option<(gpu::Upscale, (u32, u32))>,
    /// how long the view must have stood still before the picture at rest is begun, if longer than `Gfx::hold`
    rest_hold: Duration,
    last_present: Instant,
    t_dirty: Instant,
    converge_ms: f64,
    stat_t: Instant,
    stat_frames: u32,
    stat_gpu: f64,
    stat_last: String,
    meas: Meas,
    t: Test,
    quit: bool,
    presents: u64,
    stat_sent: u64,
    resizes: u64,
    /// (the shell's own keys: only where the window can have the keyboard and not a page, on Windows)
    #[cfg_attr(not(windows), allow(dead_code))]
    ctrl: bool,
    #[cfg_attr(not(windows), allow(dead_code))]
    shift: bool,
    /// the window's last un-maximised, un-minimised place: [x, y, w, h]
    place: [i32; 4],
    /// the graphics settings (prefs.rs)
    prefs: Prefs,
    /// the page draws the picture itself (one of the browser's light levels): nothing is traced
    raster: bool,
}

fn state_file(args: &Args) -> Option<PathBuf> {
    if let Some(p) = &args.state {
        return Some(p.clone());
    }
    if args.selftest {
        return None; // the selftest's window is where its captures expect it
    }
    if args.url.is_none() {
        return Some(data_root(args).join("window.json"));
    }
    Some(std::env::current_exe().ok()?.parent()?.join("desk-window.json"))
}

/// Where the app keeps what it remembers: BESIDE THE PROGRAM (<home>/app/CadkitViewer.exe -> <home>/data),
/// not at a place worked out from the environment, which a packaged Python and the desktop do not agree on.
fn data_root(args: &Args) -> PathBuf {
    if let Some(d) = &args.data_root {
        return d.clone();
    }
    let exe = std::env::current_exe().unwrap_or_default();
    exe.parent().and_then(|p| p.parent()).unwrap_or(Path::new(".")).join("data")
}

/// Where the graphics settings are kept (prefs.rs). The selftest keeps none: it runs on the defaults.
fn prefs_file(args: &Args) -> Option<PathBuf> {
    if args.selftest {
        return None;
    }
    if args.url.is_none() {
        return Some(data_root(args).join("graphics.json"));
    }
    Some(std::env::current_exe().ok()?.parent()?.join("desk-graphics.json"))
}

/// what NVIDIA's DLSS knows this program by
#[cfg(feature = "dlss")]
const DLSS_PROJECT: uuid::Uuid = uuid::uuid!("5f9b8e8f-918f-4f44-8d80-c8b582cd0550");

/// A Vulkan instance that DLSS can be used on, if this program is built with it and the card has it.
/// (the dlss feature: cadkit/web/desktop.py builds it in when NVIDIA's SDK is on the machine)
#[cfg(feature = "dlss")]
fn dlss_instance(idesc: &wgpu::InstanceDescriptor, said: &mut String) -> Option<wgpu::Instance> {
    // (on by default; ~3.5 ms a frame, measured 2026-10-16 on an RTX 5090 at 1280x800)
    if std::env::var("DESK_DLSS").is_ok_and(|v| v == "0") {
        return None;
    }
    let mut has = dlss_wgpu::FeatureSupport::default();
    match dlss_wgpu::create_instance(DLSS_PROJECT, idesc, &mut has) {
        Ok(i) if has.ray_reconstruction_supported => Some(i),
        Ok(_) => {
            *said += "; DLSS: not used: the driver does not offer Ray Reconstruction";
            None
        }
        Err(e) => {
            *said += &format!("; DLSS: not used: {e}");
            None
        }
    }
}
#[cfg(not(feature = "dlss"))]
fn dlss_instance(_: &wgpu::InstanceDescriptor, _: &mut String) -> Option<wgpu::Instance> {
    None
}

/// ... and the device on it.
#[cfg(feature = "dlss")]
fn dlss_device(adapter: &wgpu::Adapter, ddesc: &wgpu::DeviceDescriptor, said: &mut String) -> Option<(wgpu::Device, wgpu::Queue)> {
    let mut has = dlss_wgpu::FeatureSupport::default();
    match dlss_wgpu::request_device(DLSS_PROJECT, adapter, ddesc, &mut has, None) {
        Ok(d) if has.ray_reconstruction_supported => Some(d),
        Ok(_) => {
            *said += "; DLSS: not used: the card does not offer Ray Reconstruction";
            None
        }
        Err(e) => {
            *said += &format!("; DLSS: not used: {e}");
            None
        }
    }
}
#[cfg(not(feature = "dlss"))]
fn dlss_device(_: &wgpu::Adapter, _: &wgpu::DeviceDescriptor, _: &mut String) -> Option<(wgpu::Device, wgpu::Queue)> {
    None
}

/// One way of getting pictures out of the card. Err: why not.
type Made = (wgpu::Surface<'static>, wgpu::SurfaceConfiguration, Renderer, String, wgpu::AdapterInfo, &'static str, Option<wgpu::TextureFormat>);

/// `surface`: "auto", "float" or "8bit" (prefs.rs), or DESK_SURFACE's "srgb".
fn try_backend(window: &Arc<Window>, which: &str, args: &Args, size: PhysicalSize<u32>, surface_want: &str) -> Result<Made, String> {
    let mut idesc = wgpu::InstanceDescriptor::new_without_display_handle();
    let mut note = String::new();
    if which == "dx12" {
        idesc.backends = wgpu::Backends::DX12;
        let p = args.dxc.clone().or_else(find_dxc).ok_or("no dxcompiler.dll in an installed Windows SDK (or --dxc <path>)")?;
        if !std::path::Path::new(&p).is_file() {
            return Err(format!("no dxcompiler.dll at {p}"));
        }
        note = format!("; shader compiler {p}");
        idesc.backend_options.dx12.shader_compiler = wgpu::Dx12Compiler::DynamicDxc { dxc_path: p };
    } else {
        idesc.backends = wgpu::Backends::VULKAN;
    }
    // (DLSS is had through Vulkan alone)
    let made = if which == "vulkan" { dlss_instance(&idesc, &mut note) } else { None };
    let mut dlss = made.is_some();
    let instance = made.unwrap_or_else(|| wgpu::Instance::new(idesc));
    let surface = platform::surface(&instance, window)?;
    let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions { power_preference: wgpu::PowerPreference::HighPerformance, compatible_surface: Some(&surface), ..Default::default() })).map_err(|e| format!("no adapter: {e}"))?;
    let info = adapter.get_info();
    if !adapter.features().contains(wgpu::Features::EXPERIMENTAL_RAY_QUERY) {
        return Err(format!("{} does not offer ray queries there", info.name));
    }
    let ddesc = wgpu::DeviceDescriptor {
        label: None,
        required_features: wgpu::Features::EXPERIMENTAL_RAY_QUERY,
        required_limits: adapter.limits(),
        experimental_features: unsafe { wgpu::ExperimentalFeatures::enabled() },
        memory_hints: wgpu::MemoryHints::Performance,
        trace: wgpu::Trace::Off,
    };
    let for_dlss = if dlss { dlss_device(&adapter, &ddesc, &mut note) } else { None };
    dlss = for_dlss.is_some();
    let (device, queue) = match for_dlss {
        Some(d) => d,
        None => pollster::block_on(adapter.request_device(&ddesc)).map_err(|e| e.to_string())?,
    };
    let caps = surface.get_capabilities(&adapter);
    let mut config = surface.get_default_config(&adapter, size.width.max(1), size.height.max(1)).ok_or("no surface configuration")?;
    // A FLOAT surface where there is one (linear, scaled by the screen's SDR white: screen_curve): Windows shows
    // an 8-bit Vulkan picture on an HDR desktop with a ~2.2 curve at ~0.63 of its white (measured 2026-10-16),
    // which no 8-bit encoding can undo, and only a float one can be HDR (prefs `range`). Else values go to the
    // surface already sRGB-encoded: a format that does not encode them again. (DESK_SURFACE=srgb|float|8bit
    // picks one, for finding out.)
    let _ = which;
    let want = if surface_want != "auto" { surface_want } else if platform::FLOAT_SURFACE { "float" } else { "8bit" };
    config.format = match want {
        "srgb" => caps.formats.iter().copied().find(|f| f.is_srgb()),
        "float" => caps.formats.iter().copied().find(|f| *f == wgpu::TextureFormat::Rgba16Float),
        _ => None,
    }
    .or_else(|| caps.formats.iter().copied().find(|f| !f.is_srgb() && *f != wgpu::TextureFormat::Rgba16Float))
    .unwrap_or(caps.formats[0]);
    config.present_mode = [wgpu::PresentMode::Mailbox, wgpu::PresentMode::Immediate].iter().copied().find(|m| caps.present_modes.contains(m)).unwrap_or(wgpu::PresentMode::AutoNoVsync);
    surface.configure(&device, &config);
    // the shaders are compiled here: a compiler that cannot do them shows now, not at the first frame
    let scope = device.push_error_scope(wgpu::ErrorFilter::Validation);
    let mut r = Renderer::new(device, queue, config.format);
    if let Some(e) = pollster::block_on(scope.pop()) {
        eprintln!("{e}"); // the whole of it (the message below keeps one line)
        return Err(format!("its shaders do not compile: {}", e.to_string().lines().next().unwrap_or("")));
    }
    if config.format == wgpu::TextureFormat::Rgba16Float {
        r.linear_out = true;
    }
    r.settings.temporal = true;
    r.resize(config.width, config.height);
    #[cfg(feature = "dlss")]
    if dlss {
        note += &format!("; {}", r.enable_dlss(&adapter, DLSS_PROJECT));
    }
    let _ = dlss;
    let why = if r.dlss_ready() {
        "ok"
    } else if !cfg!(feature = "dlss") {
        "build"
    } else if which != "vulkan" {
        "backend"
    } else if std::env::var("DESK_DLSS").is_ok_and(|v| v == "0") {
        "env"
    } else if info.vendor != 0x10de {
        "vendor"
    } else {
        "driver"
    };
    let line = format!("{:?} / {} / driver {}{note}; surface {:?} {:?} (offered: {:?})", info.backend, info.name, info.driver_info, config.format, config.present_mode, caps.formats);
    // (8 bits now, floats when HDR is chosen: screen_range)
    let float = caps.color_spaces(wgpu::TextureFormat::Rgba16Float).contains(wgpu::SurfaceColorSpaces::SRGB) && platform::can_hdr(window);
    let hdr_surface = Some(config.format).filter(|f| !platform::FLOAT_SURFACE && float && *f != wgpu::TextureFormat::Rgba16Float);
    Ok((surface, config, r, line, info, why, hdr_surface))
}


fn init_gfx(event_loop: &ActiveEventLoop, args: &Args, prefs: &Prefs, proxy: EventLoopProxy<Ev>) -> (Gfx, String) {
    let app = args.url.is_none();
    // (on top only for desktop duplication: the window capture sees the window wherever it stands)
    let corner = args.selftest && args.state.is_none();
    let spec = platform::Spec {
        title: if app { APP_TITLE } else { "cadkit desk" },
        place: if corner { None } else { platform::Place::read(state_file(args)) },
        on_top: (args.probe || args.selftest) && !wgc::wanted() && !args.unseen,
        unseen: args.unseen,
        corner,
    };
    let (window, mut said) = platform::create_window(event_loop, &spec);
    let hwnd = platform::handle(&window);
    let size = window.inner_size();
    // --backend, else the settings window's choice, else the best there is here (platform::BACKENDS)
    let pick = args.backend.clone().or_else(|| (prefs.backend != "auto").then(|| prefs.backend.clone()));
    let surface_want = std::env::var("DESK_SURFACE").unwrap_or_else(|_| prefs.surface.clone());
    let range = prefs.range.clone();
    let order: Vec<&str> = match pick.as_deref() {
        Some(b) if platform::BACKENDS.contains(&b) => vec![b],
        _ => platform::BACKENDS.to_vec(),
    };
    let mut got = None;
    for (i, which) in order.iter().enumerate() {
        match try_backend(&window, which, args, size, &surface_want) {
            Ok(x) => {
                got = Some((x, which.to_string()));
                break;
            }
            Err(e) if i + 1 < order.len() => said += &format!("{which} is not used: {e}; falling back to {}\n", order[i + 1]),
            Err(e) => panic!("{which} cannot be used: {e}"),
        }
    }
    let ((surface, config, mut r, line, info, dlss_why, hdr_surface), backend) = got.unwrap();
    said += &format!("adapter: {line}\n");
    // A MOVING FRAME GETS A THIRD OF THE CARD, not all of it: its samples are fitted to about 36% of the time
    // the display shows a frame for (1.5 ms at 240 Hz, 3 ms at 120, 6 ms at 60). Filling the whole frame bought
    // a little less grain while moving for a card at full power, fans and all, whenever anything moved.
    let hz = window.current_monitor().and_then(|m| m.refresh_rate_millihertz()).unwrap_or(60000) as f32 / 1000.0;
    let budget_auto = std::env::var("DESK_BUDGET_MS").ok().and_then(|v| v.parse().ok()).unwrap_or((360.0 / hz.max(1.0)).clamp(1.2, 6.0));
    r.settings.budget_ms = budget_auto;
    said += &format!("display {hz:.0} Hz: a moving frame gets as many samples as the card does in {:.1} ms", r.settings.budget_ms);

    // the UI: the page itself over the whole client area, transparent. It is told
    // where it is before any of its own script runs.
    // the page's own storage (it keeps its view there between runs): one folder a window, as two programs
    // cannot share one
    let data_dir = args.data.clone().unwrap_or_else(|| if app { data_root(args).join("webview") } else { std::env::current_exe().unwrap().parent().unwrap().join("webview-data") });
    let mut ctx = wry::WebContext::new(Some(data_dir));
    if app {
        // THE APP: no page yet (the tabs bring theirs), the strip along the top, the picture below it
        let top = (tabs::STRIP_CSS_PX * window.scale_factor()).round() as u32;
        r.top = top;
        r.resize(size.width, size.height.saturating_sub(top));
        let strip = wry::WebViewBuilder::new_with_web_context(&mut ctx)
            .with_background_color((0x16, 0x18, 0x1c, 255))
            .with_html(tabs::STRIP)
            .with_ipc_handler(move |req: wry::http::Request<String>| {
                let _ = proxy.send_event(Ev::Strip(req.into_body()));
            });
        let strip = platform::attach(strip, &window, rect(0, 0, size.width, size.height)).expect("no web page can be made");
        if args.probe {
            match dda::init(hwnd) {
                Ok(s) | Err(s) => said += &format!("\n{s}"),
            }
        }
        if !args.unseen {
            let _ = strip.focus();
        }
        let hold = Duration::from_secs_f32(2.5 / hz.max(1.0));
        return with_curve(Gfx { webview: None, strip: Some(strip), ctx, hosts: Default::default(), surface, config, r, window, hwnd, backend, hold, monitor: None, info, dlss_why, budget_auto, hdr_surface, range: range.clone() }, said);
    }
    let mut init = String::from("window.cadkitNative = true;\n");
    if args.selftest {
        init += &format!("window.__tOnly = {};
", json!(args.only));
        init += include_str!("selftest.js");
    }
    let webview = wry::WebViewBuilder::new_with_web_context(&mut ctx)
        .with_transparent(true)
        .with_initialization_script(init)
        .with_url(args.url.as_deref().unwrap_or(""))
        .with_document_title_changed_handler({
            let proxy = proxy.clone();
            move |t| {
                let _ = proxy.send_event(Ev::Title(t));
            }
        })
        .with_ipc_handler(move |req: wry::http::Request<String>| {
            tr(|| format!("ipc in {}", kind(req.body())));
            let _ = proxy.send_event(Ev::Ipc(req.into_body()));
        });
    let webview = platform::attach(webview, &window, wv_rect(size.width, size.height)).expect("no web page can be made");
    if args.selftest {
        match dda::init(hwnd) {
            Ok(s) | Err(s) => said += &format!("\n{s}"),
        }
    }
    // the keys are the page's: it has the keyboard from the start (a test nobody sees is not given it: giving
    // a webview the keyboard can make its window the active one)
    if !args.unseen {
        let _ = webview.focus();
    }
    let hold = Duration::from_secs_f32(2.5 / hz.max(1.0));
    with_curve(Gfx { webview: Some(webview), strip: None, ctx, hosts: Default::default(), surface, config, r, window, hwnd, backend, hold, monitor: None, info, dlss_why, budget_auto, hdr_surface, range }, said)
}

/// A message's kind, for the trace.
fn kind(body: &str) -> String {
    if body.ends_with("\"t\":\"view\"}") {
        return format!("view{}", if body.contains("\"poses\"") { "+poses" } else { "" });
    }
    body.chars().take(24).collect()
}

/// How soon a frame the surface would not give is asked for again (about one display frame).
const SKIP_RETRY: Duration = Duration::from_millis(16);

/// The page's size as it says it (in its own pixels), in the window's.
fn page_size(w: &Window, page: Option<(f32, f32)>) -> Option<(f32, f32)> {
    let k = platform::page_px(w) as f32;
    page.map(|(x, y)| (x * k, y * k))
}

fn acquire(g: &Gfx) -> Option<wgpu::SurfaceTexture> {
    match g.surface.get_current_texture() {
        wgpu::CurrentSurfaceTexture::Success(t) | wgpu::CurrentSurfaceTexture::Suboptimal(t) => Some(t),
        wgpu::CurrentSurfaceTexture::Outdated | wgpu::CurrentSurfaceTexture::Lost => {
            g.surface.configure(&g.r.device, &g.config);
            match g.surface.get_current_texture() {
                wgpu::CurrentSurfaceTexture::Success(t) | wgpu::CurrentSurfaceTexture::Suboptimal(t) => Some(t),
                other => {
                    tr(|| format!("no frame from the surface: {other:?}"));
                    None
                }
            }
        }
        other => {
            tr(|| format!("no frame from the surface: {other:?}"));
            None
        }
    }
}

fn save_png(path: &std::path::Path, w: u32, h: u32, rgba: &[u8]) {
    let f = std::io::BufWriter::new(std::fs::File::create(path).unwrap());
    let mut e = png::Encoder::new(f, w, h);
    e.set_color(png::ColorType::Rgba);
    e.set_depth(png::BitDepth::Eight);
    e.write_header().unwrap().write_image_data(rgba).unwrap();
}

fn nums<const N: usize>(v: &Value) -> Option<[f32; N]> {
    let a = v.as_array()?;
    if a.len() < N {
        return None;
    }
    let mut o = [0.0; N];
    for i in 0..N {
        o[i] = a[i].as_f64()? as f32;
    }
    Some(o)
}

/// The box round every pixel that is not the backdrop: [x0, y0, x1, y1], pixel edges.
/// (The outermost pixels are left out: the desktop rounds the window's corners.)
fn bbox(px: &[u8], w: u32, h: u32, bg: [u8; 3]) -> Option<[u32; 4]> {
    let (mut x0, mut y0, mut x1, mut y1) = (u32::MAX, u32::MAX, 0, 0);
    for y in 12..h.saturating_sub(12) {
        for x in 12..w.saturating_sub(12) {
            let i = ((y * w + x) * 4) as usize;
            if (0..3).any(|c| px[i + c].abs_diff(bg[c]) > 10) {
                x0 = x0.min(x);
                y0 = y0.min(y);
                x1 = x1.max(x + 1);
                y1 = y1.max(y + 1);
            }
        }
    }
    (x1 > 0).then_some([x0, y0, x1, y1])
}

impl App {
    fn say(&mut self, s: String) {
        println!("{s}");
        // (the app is started from the taskbar, with nobody to read that: it keeps a log beside its data)
        if let Some(sh) = &self.shell {
            use std::io::Write;
            if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(sh.data.join("log.txt")) {
                let _ = writeln!(f, "{s}");
            }
        }
        self.t.log.push_str(&s);
        self.t.log.push('\n');
    }

    fn eval(&self, js: &str) {
        if let Some(wv) = self.gfx.as_ref().and_then(|g| page_of(g, &self.shell)) {
            let _ = wv.evaluate_script(js);
        }
    }

    fn resume(&self, id: u64, result: &str) {
        self.eval(&format!("window.__t&&__t.resume({id},{result})"));
    }

    /// The model the page shows: fetched from the server the page came from, off this thread.
    /// In the app there is no server: it is read from the active tab's folder, and told apart not by the
    /// page's address for it but by the folder and the file's own time, so that it can be read as soon as
    /// the tab is shown, without waiting for the page to have read it too and say so.
    fn fetch_model(&mut self, url: String) {
        let (url, file) = match self.shell.as_ref() {
            Some(s) => {
                let Some(i) = s.active else { return };
                let d = &s.tabs[i].dir;
                (format!("{}|{}", d.display(), tabs::glb_time(d)), Some(d.join("assembly.glb")))
            }
            None => (url, None),
        };
        if url == self.glb_want {
            return;
        }
        self.glb_want = url.clone();
        self.loading += 1;
        let proxy = self.proxy.clone();
        std::thread::spawn(move || {
            let t = Instant::now();
            let bytes = match &file {
                Some(f) => std::fs::read(f).map_err(|e| format!("{}: {e}", f.display())),
                None => http::get(&url),
            };
            let r = bytes.and_then(|b| scene::load(&b));
            let _ = proxy.send_event(Ev::Model(url, r, t.elapsed().as_secs_f64() * 1e3));
        });
    }

    fn on_model(&mut self, url: String, r: Result<scene::Scene, String>, ms: f64) {
        self.loading = self.loading.saturating_sub(1);
        if url != self.glb_want {
            return; // the page has moved on to a newer one
        }
        let sc = match r {
            Ok(s) => s,
            Err(e) => {
                self.say(format!("model: {e}"));
                if self.shell.is_some() {
                    // (a file read while a build was still writing it: asked for again when the page says so)
                    self.glb_want = self.glb_have.clone();
                }
                return;
            }
        };
        let Some(g) = self.gfx.as_mut() else { return };
        let (up, blas) = g.r.set_scene(&sc);
        self.part_names = sc.parts.iter().map(|p| p.name.clone()).collect();
        self.names = self.part_names.iter().enumerate().map(|(i, n)| (n.clone(), i)).collect();
        // what the page has already said applies to the new model too
        for (i, n) in self.part_names.iter().enumerate() {
            g.r.set_hidden(i, self.view.hidden.contains(n));
            g.r.set_selected(i, self.view.sel.contains(n));
            if let Some(x) = self.view.poses.get(n) {
                g.r.set_xf(i, *x);
            }
        }
        self.glb_have = url;
        if let Some(sw) = self.shell.as_mut().and_then(|s| s.switch.as_mut()) {
            sw.unpark_ms = ms + up + blas; // (not kept: this is what it cost to have it again)
        }
        let s = format!("model: {} parts, {} triangles; fetched and read in {ms:.0} ms, uploaded in {up:.0} ms, BLAS built in {blas:.0} ms", sc.parts.len(), sc.indices.len() / 3);
        self.say(s);
        self.touch(false);
        // asked for, not drawn here: drawn inside this message, a frame the surface was not ready to give
        // was lost with nothing to ask for it again (see redraw)
        if let Some(g) = self.gfx.as_ref() {
            g.window.request_redraw();
        }
    }

    /// The picture is no longer what is on screen. `rigid`: it is still a picture of the same things in the
    /// same light from nearby (the camera moved, the rig moved parts, parts were picked). Parts shown or
    /// hidden are NOT rigid: the picture's history holds what is no longer there.
    fn touch(&mut self, rigid: bool) {
        self.rigid = if self.dirty { self.rigid && rigid } else { rigid };
        self.dirty = true;
    }

    fn on_view(&mut self, v: &Value) {
        self.last_msg = Instant::now();
        self.meas.msgs += self.meas.on as u32;
        if let Some(u) = v["glb"].as_str() {
            self.fetch_model(u.to_string());
        }
        if let Some(b) = v["raster"].as_bool() {
            if self.raster != b {
                self.raster = b;
                if let Some(g) = self.gfx.as_mut() {
                    g.r.invalidate();
                }
                self.say(format!("the page {} the picture", if b { "draws" } else { "no longer draws" }));
            }
        }
        let Some(g) = self.gfx.as_mut() else { return };
        let mut rigid = true;
        if let Some(m) = nums::<16>(&v["cam"]) {
            self.view.cam = Some(Camera::from_page(&m, v["fov"].as_f64().unwrap_or(40.0) as f32, v["near"].as_f64().unwrap_or(1.0) as f32));
        }
        if let (Some(w), Some(h)) = (v["w"].as_f64(), v["h"].as_f64()) {
            self.view.page = Some((w as f32, h as f32));
            let vs = page_size(&g.window, self.view.page);
            rigid &= g.r.look.vsize == vs;
            g.r.look.vsize = vs;
        }
        let set = |a: &Value| -> HashSet<String> { a.as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default() };
        if v["hidden"].is_array() {
            self.view.hidden = set(&v["hidden"]);
            let mut shown_changed = false;
            for (i, n) in self.part_names.iter().enumerate() {
                shown_changed |= g.r.set_hidden(i, self.view.hidden.contains(n));
            }
            // A PART SHOWN OR HIDDEN IS NOT THE SAME PICTURE. Taken as rigid, DLSS kept its history (no reset:
            // the camera had not moved) and rebuilt the hidden part from it, and at rest `hold` kept that
            // picture up until DLSS_UNTIL samples: the deck stayed on screen while the page, which picks, had
            // already hidden it -- visible but not clickable (user, 2026-11-14).
            rigid &= !shown_changed;
        }
        if v["sel"].is_array() {
            self.view.sel = set(&v["sel"]);
            for (i, n) in self.part_names.iter().enumerate() {
                g.r.set_selected(i, self.view.sel.contains(n));
            }
        }
        if let Some(p) = v["poses"].as_object() {
            for (n, m) in p {
                let Some(m) = nums::<16>(m) else { continue };
                let x = gpu::page_to_cad(&m);
                if let Some(&i) = self.names.get(n) {
                    g.r.set_xf(i, x);
                }
                self.view.poses.insert(n.clone(), x);
            }
        }
        if let Some(c) = v.get("clip") {
            g.r.look.clip = nums::<4>(c);
            rigid = false;
        }
        if let Some(s) = nums::<3>(&v["sun"]) {
            g.r.look.sun = Vec3::new(s[0], -s[2], s[1]).normalize();
            rigid = false;
        }
        if let Some(s) = v["sun_strength"].as_f64() {
            g.r.look.sun_strength = s as f32;
        }
        if let Some(b) = nums::<3>(&v["bg"]) {
            g.r.look.bg = b.map(gpu::srgb_to_linear);
            rigid = false;
        }
        self.touch(rigid);
        // THE FRAME IS DRAWN WHEN THE WINDOW'S QUEUE IS EMPTY (a redraw request: the desktop hands it out
        // after every message and all input waiting for this thread), not here inside the message. Drawn
        // here, a frame a message with a frame taking as long as the page takes to say the next, this
        // thread never once found its queue empty while anything moved, and so never took its INPUT. And
        // input left untaken here holds up the page's: see listen_device_events in main. It also means
        // messages that arrive during a frame make ONE frame, of the newest view, instead of a queue of
        // frames each later than the last when the card is slower than the page.
        if let Some(g) = self.gfx.as_ref() {
            g.window.request_redraw();
        }
    }

    fn redraw(&mut self) {
        let Some(g) = self.gfx.as_mut() else { return };
        if g.window.is_minimized() == Some(true) {
            return; // nothing to show it on: drawn when the window is back
        }
        if self.shell.as_ref().is_some_and(|s| s.list) {
            return; // the projects list covers the picture: drawn when the list is put away
        }
        if self.raster {
            self.dirty = false;
            return; // the page draws the picture (a light level of its own): the card is left alone
        }
        let changed = self.dirty;
        let Some(cam) = self.view.cam.filter(|_| g.r.has_scene()) else {
            // nothing to trace yet: the backdrop
            if changed || self.stat_frames == 0 {
                let Some(frame) = acquire(g) else {
                    self.refine_at = Some(Instant::now() + SKIP_RETRY);
                    return;
                };
                {
                    g.r.clear(&frame.texture.create_view(&Default::default()));
                    g.r.queue.present(frame);
                    self.stat_frames += 1;
                    // (the app may stand like this for good, with no tab open: the backdrop is drawn
                    // once, not again and again until a model comes)
                    if self.shell.is_some() {
                        self.dirty = false;
                        self.last_present = Instant::now();
                    }
                }
            }
            return;
        };
        if !changed && g.r.n >= gpu::MAX_SPP {
            return;
        }
        // REFINING WAITS FOR THE VIEW TO STOP (two and a half of the display's frames with nothing new from
        // the page). A moving frame is done a moment before the page says the next view; a refining frame
        // begun in that moment kept the window's thread, and the view after it, waiting for a picture that
        // was thrown away at once: a moving frame in every few was lost to one.
        // AND AT LEAST ABOUT AS LONG AS SUCH A FRAME TAKES (`rest_hold`): with a moving frame traced at a ninth of
        // the picture, the frame at rest is 100 ms against its 15, and the page, kept waiting by the moving
        // frame, says its next view 20 ms on: 15 of them got in between the frames of a four second drag, each
        // a hitch, the more the DLSS setting enlarges (user, 2026-12-17).
        let hold = g.hold.max(self.rest_hold);
        if !changed && self.last_msg.elapsed() < hold {
            self.refine_at = Some(self.last_msg + hold);
            return;
        }
        let t0 = Instant::now();
        // A FRAME THE SURFACE WOULD NOT GIVE IS TRIED AGAIN, not dropped. It was dropped: the picture
        // stayed whatever it was (black, on a tab just shown) until something else asked for a frame --
        // the mouse, a key -- which is how a tab came up black for seconds and then at a touch.
        let Some(frame) = acquire(g) else {
            self.refine_at = Some(Instant::now() + SKIP_RETRY);
            return;
        };
        let view = frame.texture.create_view(&Default::default());
        let spf = if changed { g.r.settings.spf_moving } else { g.r.settings.spf_still };
        let Some(idx) = g.r.render(&cam, changed, self.rigid, Some((&view, g.config.width, g.config.height))) else { return };
        self.dirty = false;
        let t1 = Instant::now();
        g.r.wait(idx);
        let gm = t1.elapsed().as_secs_f64() * 1e3;
        if changed {
            self.rest_hold = Duration::from_secs_f64((1.5e-3 * g.r.rest_ms(gm, spf)).min(0.25));
        }
        g.r.note_frame(changed, gm);
        g.r.queue.present(frame);
        tr(|| format!("frame {:.2} ms (gpu {gm:.2}){}", t0.elapsed().as_secs_f64() * 1e3, if changed { "" } else { " still" }));
        self.presents += 1;
        let now = Instant::now();
        self.last_present = now;
        self.stat_frames += 1;
        self.stat_gpu += gm;
        if changed {
            self.t_dirty = now;
            if self.meas.on {
                let m = &mut self.meas;
                m.t_first.get_or_insert(now);
                m.t_last = Some(now);
                m.gpu.push(gm);
                m.frame.push((now - t0).as_secs_f64() * 1e3);
                m.spf.push(spf as f64);
            }
        }
        let rest = g.r.n >= gpu::MAX_SPP;
        if rest {
            self.converge_ms = (now - self.t_dirty).as_secs_f64() * 1e3;
        } else {
            g.window.request_redraw();
        }
        // ("auto" has gone to another mode, or the window to another size: the settings window says the new one)
        let is = (g.r.moving_upscale(), g.r.size());
        if self.gfx_said.is_some_and(|s| s != is) {
            self.push_gfx();
        }
        // a change of tab: when its first picture was on screen, and when its resting one
        if let Some(s) = self.shell.as_mut() {
            if let Some(sw) = s.switch.as_mut() {
                let ms = (now - sw.t0).as_secs_f64() * 1e3;
                sw.first_ms.get_or_insert(ms);
                if rest && sw.rest_ms.is_none() {
                    sw.rest_ms = Some(ms);
                    s.last_switch = json!({"to": sw.to, "kept_on_card": sw.kept, "model_ms": sw.unpark_ms, "first_frame_ms": sw.first_ms, "rest_ms": ms});
                    let line = format!("tab {}: first picture {:.0} ms after the switch, at rest after {ms:.0} ms ({})", sw.to, sw.first_ms.unwrap_or(0.0), if sw.kept { format!("its model was on the card: back in {:.1} ms", sw.unpark_ms) } else { format!("its model read and built again: {:.0} ms", sw.unpark_ms) });
                    s.switch = None;
                    self.say(line);
                }
            }
        }
        if changed && self.t.snap.as_mut().is_some_and(|s| {
            s.left = s.left.saturating_sub(1);
            s.left == 0
        }) {
            let s = self.t.snap.take().unwrap();
            self.t_snap(s, cam, spf);
        }
    }

    /// A MOVING frame (the one just shown) against the same view AT REST: the scene as it stands this
    /// instant, traced afresh to the full count. Both saved; how far apart they are is the answer.
    fn t_snap(&mut self, sn: Snap, cam: Camera, spf: u32) {
        let dir = self.args.out.join("motion");
        let _ = std::fs::create_dir_all(&dir);
        let Some(g) = self.gfx.as_mut() else { return };
        let (w, h) = g.r.size();
        let moving = g.r.read_pixels();
        let still = g.r.settings.spf_still;
        g.r.settings.spf_still = 16;
        let mut first = true;
        while let Some(i) = g.r.render(&cam, first, false, None) {
            g.r.wait(i);
            first = false;
        }
        g.r.settings.spf_still = still;
        let rest = g.r.read_pixels();
        save_png(&dir.join(format!("{}_moving.png", sn.name)), w, h, &moving);
        save_png(&dir.join(format!("{}_rest.png", sn.name)), w, h, &rest);
        let lum = |p: &[u8]| 0.2126 * p[0] as f64 + 0.7152 * p[1] as f64 + 0.0722 * p[2] as f64;
        let (mut sum, mut big, mut sl, mut model, mut msum) = (0u64, 0u64, 0.0f64, 0u64, 0u64);
        let bg = [rest[0], rest[1], rest[2]];
        for (a, b) in moving.chunks_exact(4).zip(rest.chunks_exact(4)) {
            let d: u64 = (0..3).map(|c| a[c].abs_diff(b[c]) as u64).sum();
            sum += d;
            big += ((0..3).map(|c| a[c].abs_diff(b[c])).max().unwrap() > 24) as u64;
            sl += lum(a) - lum(b);
            if b[..3] != bg || a[..3] != bg {
                model += 1;
                msum += d;
            }
        }
        let n = (w * h) as f64;
        let res = json!({"mean": sum as f64 / (3.0 * n), "mean_on_model": msum as f64 / (3.0 * model.max(1) as f64), "model_share": model as f64 / n, "changed_share": big as f64 / n, "lum_bias": sl / n, "spf": spf, "size": [w, h]});
        self.resume(sn.id, &res.to_string());
        // (the tracer's buffers now hold the resting picture, the screen the moving one: drawn again)
        self.touch(true);
        if let Some(g) = self.gfx.as_ref() {
            g.window.request_redraw();
        }
    }

    /// The page's status line: said only when it changes, so a picture at rest costs nothing here either.
    /// What the settings say that can change while running, put into the renderer.
    fn apply_prefs(&mut self) {
        let Some(g) = self.gfx.as_mut() else { return };
        let p = &self.prefs;
        g.r.set_dlss_on(p.dlss);
        g.r.set_upscale(p.upscale);
        if g.r.settings.denoise != p.denoise {
            g.r.settings.denoise = p.denoise;
            g.r.invalidate();
        }
        if g.r.settings.layers != p.layers {
            g.r.settings.layers = p.layers;
            g.r.invalidate();
        }
        g.r.settings.budget_ms = g.budget_auto;
        g.range = p.range.clone();
        screen_range(g);
        g.window.request_redraw();
        self.touch(false);
    }

    /// The settings window is told what this program and this card can do, what is set, and what is in use.
    fn push_gfx(&mut self) {
        // (the screen may have been put into or out of HDR mode since: asked again whenever the window asks)
        if let Some(g) = self.gfx.as_mut() {
            if screen_range(g) {
                g.window.request_redraw();
            }
            // (the size a moving frame is traced at, known though none has been drawn since the mode or the
            // window's size changed: it said "full size" beside "ultra performance", user 2026-12-17)
            g.r.ready_moving();
        }
        let Some(g) = self.gfx.as_ref() else { return };
        self.gfx_said = Some((g.r.moving_upscale(), g.r.size()));
        let s = json!({
            "prefs": self.prefs.to_json(),
            "backend": g.backend,
            "surface": if g.hdr_surface.is_some() || g.config.format == wgpu::TextureFormat::Rgba16Float { "float" } else { "8bit" },
            "adapter": g.info.name,
            "vendor": g.info.vendor,
            "dlss": g.dlss_why,
            "size": [g.r.size().0, g.r.size().1],
            "moving": g.r.moving_size().map(|(w, h)| [w, h]),
            "auto_up": g.r.moving_upscale().name(),
            "range": if g.r.hdr { "hdr" } else { "sdr" },
            "hdr_screen": hdr::on_hdr(g.hwnd),
            "peak_nits": hdr::peak_nits(g.hwnd).map(|n| n * hdr::real(g.hwnd)),
            "white_nits": if g.hdr_surface.is_some() { hdr::sdr_white(g.hwnd).unwrap_or(1.0) } else { g.r.white } * 80.0 * hdr::real(g.hwnd),
            "system": std::env::consts::OS,
            "framegen": framegen_on(),
            "framegen_why": if framegen_there() { "" } else { "needs NVIDIA's Smooth Motion in the Linux driver" },
        });
        self.eval(&format!("window.viewer&&viewer.native&&viewer.native.gfx&&viewer.native.gfx({s})"));
    }

    fn push_stats(&mut self) {
        let el = self.stat_t.elapsed().as_secs_f64();
        if el < 0.25 {
            return;
        }
        let Some(g) = self.gfx.as_ref() else { return };
        let n = self.stat_frames.max(1) as f64;
        let state = if !g.r.has_scene() {
            if self.loading > 0 { "loading the model" } else { "no model" }
        } else if g.r.n >= gpu::MAX_SPP {
            "at rest"
        } else {
            "refining"
        };
        // (at rest nothing is being drawn: no frame time to give)
        let rest = g.r.n >= gpu::MAX_SPP || !g.r.has_scene();
        let js = format!("window.viewer&&viewer.native&&viewer.native.stats({{spp:{},state:'{}',fps:{:.0},gpu_ms:{:.1},w:{},h:{}}})", g.r.n, state, if rest { 0.0 } else { self.stat_frames as f64 / el }, if rest { 0.0 } else { self.stat_gpu / n }, g.config.width, g.config.height);
        self.stat_t = Instant::now();
        self.stat_frames = 0;
        self.stat_gpu = 0.0;
        if js != self.stat_last {
            let Some(wv) = page_of(g, &self.shell) else { return };
            let _ = wv.evaluate_script(&js);
            self.stat_last = js;
            self.stat_sent += 1;
        }
    }

    fn on_ipc(&mut self, body: &str) {
        let Ok(v) = serde_json::from_str::<Value>(body) else { return };
        let t = v["t"].as_str().unwrap_or("");
        if t == "view" {
            return self.on_view(&v);
        }
        // the settings window: {t: 'gfx'} asks what there is, {t: 'gfx', set: {...}} changes some of it
        if t == "gfx" {
            if v["set"].is_object() {
                let p = self.prefs.merged(&v["set"]);
                if p != self.prefs {
                    self.prefs = p;
                    self.prefs.save(&prefs_file(&self.args));
                    self.apply_prefs();
                }
            }
            return self.push_gfx();
        }
        if !self.args.selftest {
            return;
        }
        let id = v["id"].as_u64().unwrap_or(0);
        match t {
            "Tlog" => self.say(v["s"].as_str().unwrap_or("").to_string()),
            "Tmouse" => self.t_mouse(id, &v),
            "Tshot" => self.t.shot = Some(Shot { id, name: v["name"].as_str().unwrap_or("").to_string(), req: v, t0: Instant::now() }),
            "Tresize" => {
                let (w, h) = (v["w"].as_u64().unwrap_or(1280) as u32, v["h"].as_u64().unwrap_or(800) as u32);
                if let Some(g) = self.gfx.as_ref() {
                    let _ = g.window.request_inner_size(PhysicalSize::new(w, h));
                }
                self.t.resize = Some((id, w, h, Instant::now()));
            }
            "Tmeas" => {
                if v["on"].as_bool().unwrap_or(false) {
                    self.meas = Meas { on: true, ..Default::default() };
                    self.resume(id, "null");
                } else {
                    let m = std::mem::take(&mut self.meas);
                    let el = match (m.t_first, m.t_last) {
                        (Some(a), Some(b)) => (b - a).as_secs_f64(),
                        _ => 0.0,
                    };
                    let fps = if el > 0.0 { (m.gpu.len().max(1) - 1) as f64 / el } else { 0.0 };
                    let s = format!("  view messages {}, frames traced and presented {} in {el:.2} s = {fps:.1} fps\n  GPU ms a frame (submit -> done, trace + denoise + blit): {}\n  whole native frame ms (acquire -> present returned):   {}\n  samples a pixel in each moving frame:                  {}", m.msgs, m.gpu.len(), summ(&m.gpu), summ(&m.frame), summ(&m.spf));
                    self.resume(id, &json!(s).to_string());
                }
            }
            "Tquality" => self.t_quality(id, &v),
            "Tkey" => self.t_key(id, &v),
            "Tsize" => self.t_size(id, &v),
            "Tdrag" => {
                // a drag by the pointer itself (the desktop's input queue, as a hand's): taken to the start,
                // the button down, moved in steps, the button up, and put back. Only while in front.
                // `wheel`: no button; the wheel turned instead, a notch every `ms`, n/2 in and n/2 back out.
                if let Some(g) = self.gfx.as_ref() {
                    let (hwnd, proxy) = (g.hwnd, self.proxy.clone());
                    let p = |k: &str| v[k].as_f64().unwrap_or(0.0);
                    let (a, b) = (cap::client_to_screen(hwnd, p("x0") as i32, p("y0") as i32), cap::client_to_screen(hwnd, p("x1") as i32, p("y1") as i32));
                    let (n, step, wheel) = (v["n"].as_u64().unwrap_or(100) as i32, v["ms"].as_u64().unwrap_or(4), v["wheel"].as_bool().unwrap_or(false));
                    std::thread::spawn(move || {
                        let ok = cap::foreground() == hwnd;
                        if ok {
                            let was = cap::cursor();
                            cap::type_move(a);
                            std::thread::sleep(Duration::from_millis(60));
                            if !wheel {
                                cap::type_button(true);
                                tr(|| "typed button down".into());
                            }
                            for i in 1..=n {
                                if wheel {
                                    cap::type_wheel(if i <= n / 2 { 1 } else { -1 });
                                } else {
                                    cap::type_move((a.0 + (b.0 - a.0) * i / n, a.1 + (b.1 - a.1) * i / n));
                                }
                                std::thread::sleep(Duration::from_millis(step));
                            }
                            if !wheel {
                                cap::type_button(false);
                                tr(|| "typed button up".into());
                            }
                            std::thread::sleep(Duration::from_millis(60));
                            cap::set_cursor(was);
                        }
                        let _ = proxy.send_event(Ev::Done(id, json!(ok).to_string()));
                    });
                }
            }
            // how long a message from the page waits before it is read here: the page says when it sent it
            "Tping" => {
                let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64() * 1e3).unwrap_or(0.0);
                self.t.pings.push(now - v["at"].as_f64().unwrap_or(now));
            }
            "Tpings" => {
                let s = summ(&std::mem::take(&mut self.t.pings));
                self.resume(id, &json!(s).to_string());
            }
            "Tdbl" => {
                // a double-click by the pointer itself (the desktop's input queue): the pointer is taken to
                // the place, clicked twice, and put back. Only while this window is in front.
                if let Some(g) = self.gfx.as_ref() {
                    let (hwnd, proxy) = (g.hwnd, self.proxy.clone());
                    let at = cap::client_to_screen(hwnd, v["x"].as_f64().unwrap_or(0.0) as i32, v["y"].as_f64().unwrap_or(0.0) as i32);
                    std::thread::spawn(move || {
                        let ok = cap::foreground() == hwnd;
                        if ok {
                            let was = cap::cursor();
                            cap::set_cursor(at);
                            std::thread::sleep(Duration::from_millis(60));
                            for down in [true, false, true, false] {
                                cap::type_button(down);
                                std::thread::sleep(Duration::from_millis(40));
                            }
                            std::thread::sleep(Duration::from_millis(60));
                            cap::set_cursor(was);
                        }
                        let _ = proxy.send_event(Ev::Done(id, json!(ok).to_string()));
                    });
                }
            }
            "Tsnap" => self.t.snap = Some(Snap { id, name: v["name"].as_str().unwrap_or("snap").to_string(), left: v["after"].as_u64().unwrap_or(1).max(1) as u32 }),
            "Twin" => {
                let r = self.win_info();
                self.resume(id, &r.to_string());
            }
            "Tmin" => {
                if let Some(g) = self.gfx.as_ref() {
                    g.window.set_minimized(v["on"].as_bool().unwrap_or(false));
                }
                self.resume(id, "null");
            }
            "Tplace" => {
                if let Some(g) = self.gfx.as_ref() {
                    g.window.set_outer_position(PhysicalPosition::new(v["x"].as_i64().unwrap_or(60) as i32, v["y"].as_i64().unwrap_or(60) as i32));
                    let _ = g.window.request_inner_size(PhysicalSize::new(v["w"].as_u64().unwrap_or(1280) as u32, v["h"].as_u64().unwrap_or(800) as u32));
                }
                self.resume(id, "null");
            }
            "Tfocus" => {
                if let Some(wv) = self.gfx.as_ref().and_then(|g| page_of(g, &self.shell)) {
                    let _ = if v["who"].as_str() == Some("shell") { wv.focus_parent() } else { wv.focus() };
                }
                self.resume(id, "null");
            }
            "Trecopy" => {
                // the served model folder written again, as a rebuild writes it: every file, the stamp last and new
                let r = match &self.args.recopy {
                    None => json!("no --recopy <from> <to> given"),
                    Some((from, to)) => {
                        let mut n = 0;
                        let mut err = String::new();
                        for name in ["assembly.glb", "assembly.geo.json", "rig.json", "colors.json"] {
                            match std::fs::copy(from.join(name), to.join(name)) {
                                Ok(_) => n += 1,
                                Err(e) => err += &format!("{name}: {e}; "),
                            }
                        }
                        let stamp = std::fs::read_to_string(from.join("stamp.json")).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok());
                        if let Some(mut st) = stamp {
                            st["t"] = json!(std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0));
                            match std::fs::write(to.join("stamp.json"), st.to_string()) {
                                Ok(_) => n += 1,
                                Err(e) => err += &format!("stamp.json: {e}"),
                            }
                        }
                        json!(format!("{n} files written again into {}{}", to.display(), if err.is_empty() { String::new() } else { format!(" ({err})") }))
                    }
                };
                self.resume(id, &r.to_string());
            }
            "Tdone" => self.t.done = true,
            _ => {}
        }
    }

    /// Real mouse messages to the WebView2 input window (not the user's cursor): [msg, wparam, x, y, ms to wait after].
    fn t_mouse(&mut self, id: u64, v: &Value) {
        let Some(g) = self.gfx.as_ref() else { return };
        if self.t.chrome == 0 {
            self.t.chrome = cap::children(g.hwnd).iter().find(|k| k.1 == "Chrome_RenderWidgetHostHWND").map(|k| k.0).unwrap_or(0);
        }
        let (chrome, hwnd, proxy) = (self.t.chrome, g.hwnd, self.proxy.clone());
        let ops: Vec<(u32, usize, i32, i32, u64)> = v["ops"].as_array().map(|a| a.iter().map(|o| (o[0].as_u64().unwrap_or(0) as u32, o[1].as_u64().unwrap_or(0) as usize, o[2].as_f64().unwrap_or(0.0) as i32, o[3].as_f64().unwrap_or(0.0) as i32, o[4].as_u64().unwrap_or(0))).collect()).unwrap_or_default();
        std::thread::spawn(move || {
            for (msg, wp, x, y, wait) in ops {
                // the wheel message alone carries SCREEN coordinates
                let (x, y) = if msg == 0x020A { cap::client_to_screen(hwnd, x, y) } else { (x, y) };
                if chrome != 0 {
                    cap::post_mouse(chrome, msg, wp, x, y);
                }
                std::thread::sleep(Duration::from_millis(wait));
            }
            let _ = proxy.send_event(Ev::Done(id, json!(chrome != 0).to_string()));
        });
    }

    fn quiet(&self) -> bool {
        let Some(g) = self.gfx.as_ref() else { return false };
        if self.shell.as_ref().is_some_and(|s| s.list) {
            return self.last_present.elapsed() > Duration::from_millis(250); // (nothing is drawn under the list)
        }
        let conv = !g.r.has_scene() || self.view.cam.is_none() || g.r.n >= gpu::MAX_SPP;
        conv && !self.dirty && self.loading == 0 && self.last_msg.elapsed() > Duration::from_millis(500) && self.last_present.elapsed() > Duration::from_millis(250)
    }

    /// The picture has come to rest: capture the window as the desktop shows it and the native image, and
    /// answer what the page asked about them.
    fn t_shot(&mut self, s: Shot) {
        let timed_out = !self.quiet();
        let converge_ms = self.converge_ms;
        let part_names = &self.part_names;
        let Some(g) = self.gfx.as_mut() else { return };
        let (rw, rh) = g.r.size();
        let native = g.r.read_pixels();
        let guide = g.r.read_guide();
        let green = nums::<4>(&s.req["green"]).map(|r| r.map(|x| x as f64));
        let (dw, dh, dda, dda_err) = match dda::capture(g.hwnd, green) {
            Ok((w, h, px)) => (w, h, px, String::new()),
            Err(e) => (0, 0, vec![], e),
        };
        if !s.name.is_empty() {
            if !native.is_empty() {
                save_png(&self.args.out.join(format!("{}_native.png", s.name)), rw, rh, &native);
            }
            if !dda.is_empty() {
                save_png(&self.args.out.join(format!("{}_dda.png", s.name)), dw, dh, &dda);
            }
        }
        let bgc = g.r.look.bg.map(|v| (gpu::linear_to_srgb(v) * 255.0).round() as u8);
        let at = |px: &[u8], w: u32, h: u32, x: i64, y: i64| -> Option<[u8; 3]> {
            if x < 0 || y < 0 || x >= w as i64 || y >= h as i64 || px.is_empty() {
                return None;
            }
            let i = ((y as u32 * w + x as u32) * 4) as usize;
            Some([px[i], px[i + 1], px[i + 2]])
        };
        // the page's own picks against the first hit of the native picture, pixel by pixel
        let (mut agree, mut page_only, mut native_only, mut skipped, mut far, mut other) = (0, 0, 0, 0, 0, 0);
        let mut worst: Vec<Value> = vec![];
        let probes = s.req["probe"].as_array().cloned().unwrap_or_default();
        for p in &probes {
            let (x, y, d) = (p[0].as_u64().unwrap_or(0) as u32, p[1].as_u64().unwrap_or(0) as u32, p[2].as_f64().unwrap_or(-1.0) as f32);
            if p[3].as_u64().unwrap_or(0) != 0 || x >= rw || y >= rh || guide.is_empty() {
                skipped += 1;
                continue;
            }
            let (gd, gi) = guide[(y * rw + x) as usize];
            let gname = part_names.get(gi as usize).map(|s| s.as_str()).unwrap_or("");
            let ok = match (d >= 0.0, gd >= 0.0) {
                (false, false) => true,
                (true, false) => {
                    page_only += 1;
                    false
                }
                (false, true) => {
                    native_only += 1;
                    false
                }
                (true, true) => {
                    let near = (gd - d).abs() <= 0.05 + 2e-3 * d;
                    if !near {
                        far += 1;
                    } else if p[4].as_str().unwrap_or("") != gname {
                        other += 1; // two parts face to face at the same depth
                    }
                    near
                }
            };
            agree += ok as u32;
            if !ok && worst.len() < 4 {
                worst.push(json!([x, y, d, p[4], gd, gname]));
            }
        }
        let depth: Vec<Value> = s.req["depth"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|p| {
                        let (x, y) = (p[0].as_f64().unwrap_or(0.0) as i64, p[1].as_f64().unwrap_or(0.0) as i64);
                        let mut o = vec![];
                        for dy in -1..=1 {
                            for dx in -1..=1 {
                                let (xx, yy) = (x + dx, y + dy);
                                if xx >= 0 && yy >= 0 && xx < rw as i64 && yy < rh as i64 && !guide.is_empty() {
                                    o.push(guide[(yy as u32 * rw + xx as u32) as usize].0);
                                }
                            }
                        }
                        json!(o)
                    })
                    .collect()
            })
            .unwrap_or_default();
        let sample: Vec<Value> = s.req["sample"].as_array().map(|a| a.iter().map(|p| {
            let (x, y) = (p[0].as_f64().unwrap_or(0.0) as i64, p[1].as_f64().unwrap_or(0.0) as i64);
            json!({"native": at(&native, rw, rh, x, y), "dda": at(&dda, dw, dh, x, y)})
        }).collect()).unwrap_or_default();
        // marks the page drew: the centre of the pixels near a colour, round where the page says it put one
        let found: Vec<Value> = s.req["find"].as_array().map(|a| a.iter().map(|f| {
            let (rgb, c, r, tol) = (nums::<3>(&f["rgb"]).unwrap_or([0.0; 3]), nums::<2>(&f["at"]).unwrap_or([0.0; 2]), f["r"].as_f64().unwrap_or(30.0) as i64, f["tol"].as_f64().unwrap_or(40.0) as f32);
            let (mut sx, mut sy, mut n) = (0.0f64, 0.0f64, 0.0f64);
            for y in c[1] as i64 - r..=c[1] as i64 + r {
                for x in c[0] as i64 - r..=c[0] as i64 + r {
                    if let Some(p) = at(&dda, dw, dh, x, y) {
                        if (0..3).all(|k| (p[k] as f32 - rgb[k]).abs() <= tol) {
                            sx += x as f64 + 0.5;
                            sy += y as f64 + 0.5;
                            n += 1.0;
                        }
                    }
                }
            }
            if n > 0.0 { json!([sx / n, sy / n, n]) } else { json!(null) }
        }).collect()).unwrap_or_default();
        let diff = s.req["diff"].as_str().and_then(|k| self.t.kept.get(k)).filter(|o| o.len() == native.len() && !native.is_empty()).map(|o| {
            let (mut sum, mut big) = (0u64, 0u64);
            for (a, b) in o.chunks_exact(4).zip(native.chunks_exact(4)) {
                let d = (0..3).map(|c| a[c].abs_diff(b[c]) as u64).max().unwrap();
                sum += d;
                big += (d > 24) as u64;
            }
            let n = (native.len() / 4) as f64;
            json!({"mean": sum as f64 / n, "changed_share": big as f64 / n})
        });
        let (hid, posed, sel) = g.r.counts();
        let res = json!({
            "spp": g.r.n, "timed_out": timed_out, "converge_ms": converge_ms, "native": [rw, rh], "dda": [dw, dh], "dda_err": dda_err,
            "probe": {"n": probes.len(), "agree": agree, "page_only": page_only, "native_only": native_only, "far": far, "other_part": other, "skipped": skipped, "worst": worst},
            "depth": depth, "sample": sample, "found": found, "diff": diff,
            "bbox_native": if native.is_empty() { None } else { bbox(&native, rw, rh, bgc) },
            // the desktop may show the native picture at another brightness: its backdrop is read off a corner
            "bbox_dda": at(&dda, dw, dh, 24, 24).and_then(|c| bbox(&dda, dw, dh, c)),
            "counts": {"hidden": hid, "posed": posed, "sel": sel, "clip": g.r.look.clip},
            "bg": bgc,
        });
        if !s.name.is_empty() {
            self.t.kept.insert(s.name.clone(), native);
        }
        self.resume(s.id, &res.to_string());
    }

    /// One view for judging the picture: at a fixed size, off screen.
    fn t_quality(&mut self, id: u64, v: &Value) {
        let (name, req) = (v["name"].as_str().unwrap_or("q").to_string(), v["req"].clone());
        let (w, h) = (req["w"].as_u64().unwrap_or(1920) as u32, req["h"].as_u64().unwrap_or(1200) as u32);
        let dir = self.args.out.join("quality");
        let _ = std::fs::create_dir_all(&dir);
        let mut line = String::new();
        if let (Some(g), Some(m)) = (self.gfx.as_mut(), nums::<16>(&req["cam"])) {
            let cam = Camera::from_page(&m, req["fov"].as_f64().unwrap_or(40.0) as f32, req["near"].as_f64().unwrap_or(1.0) as f32);
            let (keep, vs, still) = (g.r.size(), g.r.look.vsize, g.r.settings.spf_still);
            g.r.look.vsize = None;
            g.r.resize(w, h);
            g.r.settings.spf_still = 16;
            let t0 = Instant::now();
            let mut first = true;
            while let Some(i) = g.r.render(&cam, first, false, None) {
                g.r.wait(i);
                first = false;
            }
            let ms = t0.elapsed().as_secs_f64() * 1e3;
            let px = g.r.read_pixels();
            save_png(&dir.join(format!("{name}_native.png")), w, h, &px);
            let _ = std::fs::write(dir.join(format!("{name}_req.json")), req.to_string());
            line = format!("native {w}x{h}, {} spp in {ms:.0} ms", g.r.n);
            g.r.look.vsize = vs;
            g.r.settings.spf_still = still;
            g.r.resize(keep.0, keep.1);
        }
        self.touch(false);
        self.resume(id, &json!(line).to_string());
    }

    /// The window, and the work done so far, as the selftest asks after them.
    fn win_info(&self) -> Value {
        let Some(g) = self.gfx.as_ref() else { return json!(null) };
        let (s, p) = (g.window.inner_size(), g.window.outer_position().unwrap_or_default());
        if self.t.chrome == 0 {
            // (found on first use by t_mouse / t_key)
        }
        let chrome = cap::children(g.hwnd).iter().find(|k| k.1 == "Chrome_RenderWidgetHostHWND").map(|k| k.0).unwrap_or(0);
        let focus = cap::focus_of(if chrome != 0 { chrome } else { g.hwnd });
        json!({
            "title": g.window.title(), "client": [s.width, s.height], "outer": [p.x, p.y],
            "minimized": g.window.is_minimized(), "maximized": g.window.is_maximized(),
            "renders": g.r.n_renders, "dispatches": g.r.n_dispatches, "presents": self.presents, "status_lines": self.stat_sent, "resizes": self.resizes,
            "foreground": cap::foreground() == g.hwnd, "focus_class": cap::class_name(focus), "focus_is_shell": focus == g.hwnd,
            "backend": g.backend, "spf_moving": g.r.settings.spf_moving, "spf_still": g.r.settings.spf_still, "budget_ms": g.r.settings.budget_ms, "upscale": g.r.upscale().name(), "auto_up": g.r.moving_upscale().name(), "moving_size": g.r.moving_size().map(|(w, h)| [w, h]),
            "spp": g.r.n, "cap": gpu::MAX_SPP,
        })
    }

    /// Real key messages: [where, virtual key, down?, ms to wait after].
    /// where 0: posted to the window that HAS the keyboard in the webview (as the desktop delivers a key
    ///          when the page has focus); 1: posted to the shell's own window (as when it has focus);
    ///          2: typed, through the desktop's own input queue (SendInput), only while this window is in front.
    fn t_key(&mut self, id: u64, v: &Value) {
        let Some(g) = self.gfx.as_ref() else { return };
        if self.t.chrome == 0 {
            self.t.chrome = cap::children(g.hwnd).iter().find(|k| k.1 == "Chrome_RenderWidgetHostHWND").map(|k| k.0).unwrap_or(0);
        }
        let (chrome, hwnd, proxy) = (self.t.chrome, g.hwnd, self.proxy.clone());
        let ops: Vec<(u64, u32, bool, u64)> = v["ops"].as_array().map(|a| a.iter().map(|o| (o[0].as_u64().unwrap_or(0), o[1].as_u64().unwrap_or(0) as u32, o[2].as_u64().unwrap_or(0) != 0, o[3].as_u64().unwrap_or(0))).collect()).unwrap_or_default();
        std::thread::spawn(move || {
            let (mut sent, mut skipped, mut class) = (0, 0, String::new());
            for (mode, vk, down, wait) in ops {
                match mode {
                    2 => {
                        if cap::foreground() == hwnd {
                            cap::type_key(vk, down);
                            tr(|| format!("typed key {vk:#x} {}", if down { "down" } else { "up" }));
                            sent += 1;
                        } else {
                            skipped += 1;
                        }
                    }
                    _ => {
                        let mut to = hwnd;
                        if mode == 0 {
                            to = cap::focus_of(chrome);
                            if to == 0 || to == hwnd {
                                to = chrome;
                            }
                        }
                        class = cap::class_name(to);
                        cap::post_key(to, vk, down);
                        sent += 1;
                    }
                }
                std::thread::sleep(Duration::from_millis(wait));
            }
            let _ = proxy.send_event(Ev::Done(id, json!({"sent": sent, "skipped": skipped, "to": class}).to_string()));
        });
    }

    /// The window sized as a person sizes it: the desktop's own sizing loop (the one a drag of the border
    /// runs: WM_ENTERSIZEMOVE, WM_SIZING and WM_SIZE as it goes, WM_EXITSIZEMOVE), entered by the system
    /// command and steered with arrow keys, which it takes as it takes the mouse. `keys`: [virtual key, ms].
    fn t_size(&mut self, id: u64, v: &Value) {
        let Some(g) = self.gfx.as_ref() else { return };
        let (hwnd, proxy) = (g.hwnd, self.proxy.clone());
        let keys: Vec<(u32, u64)> = v["keys"].as_array().map(|a| a.iter().map(|o| (o[0].as_u64().unwrap_or(0) as u32, o[1].as_u64().unwrap_or(30))).collect()).unwrap_or_default();
        std::thread::spawn(move || {
            let cur = cap::cursor();
            cap::post(hwnd, 0x0112, 0xF000, 0); // WM_SYSCOMMAND, SC_SIZE
            std::thread::sleep(Duration::from_millis(250));
            for (vk, wait) in keys {
                cap::post_key(hwnd, vk, true);
                cap::post_key(hwnd, vk, false);
                std::thread::sleep(Duration::from_millis(wait));
            }
            cap::post_key(hwnd, 0x0D, true); // Enter: done
            cap::post_key(hwnd, 0x0D, false);
            std::thread::sleep(Duration::from_millis(250));
            cap::set_cursor(cur); // (the sizing loop takes the pointer to the border: put back)
            let _ = proxy.send_event(Ev::Done(id, "true".into()));
        });
    }

    fn note_place(&mut self) {
        let Some(g) = self.gfx.as_ref() else { return };
        if g.window.is_maximized() || g.window.is_minimized() == Some(true) {
            return;
        }
        if let (Ok(p), s) = (g.window.outer_position(), g.window.inner_size()) {
            if s.width > 0 && s.height > 0 {
                self.place = [p.x, p.y, s.width as i32, s.height as i32];
            }
        }
    }

    /// The window's place, kept for the next run.
    fn save_place(&self) {
        let (Some(f), Some(g)) = (state_file(&self.args), self.gfx.as_ref()) else { return };
        let p = self.place;
        if p[2] > 0 {
            let _ = std::fs::write(f, json!({"x": p[0], "y": p[1], "w": p[2], "h": p[3], "max": g.window.is_maximized()}).to_string());
        }
    }

    fn selftest(&mut self) {
        if self.start.elapsed() > Duration::from_secs(900) {
            self.say("TIMEOUT: the selftest did not finish".into());
            self.t.done = true;
        }
        if self.t.shot.as_ref().is_some_and(|s| self.quiet() || s.t0.elapsed() > Duration::from_secs(25)) {
            let s = self.t.shot.take().unwrap();
            self.t_shot(s);
        }
        if let Some((id, w, h, t0)) = self.t.resize {
            let now = self.gfx.as_ref().map(|g| (g.config.width, g.config.height)).unwrap_or((0, 0));
            if (now == (w, h) && t0.elapsed() > Duration::from_millis(500)) || t0.elapsed() > Duration::from_secs(4) {
                self.t.resize = None;
                self.resume(id, &json!([now.0, now.1]).to_string());
            }
        }
        if self.t.done {
            let _ = std::fs::write(self.args.out.join(if self.args.only.is_empty() { "selftest.txt".to_string() } else { format!("selftest_{}.txt", self.args.only.replace(',', "_")) }), &self.t.log);
            self.quit = true;
        }
    }
}

impl ApplicationHandler<Ev> for App {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.gfx.is_some() {
            return;
        }
        let (g, said) = init_gfx(event_loop, &self.args, &self.prefs, self.proxy.clone());
        g.window.request_redraw();
        if let (Ok(p), s) = (g.window.outer_position(), g.window.inner_size()) {
            self.place = [p.x, p.y, s.width as i32, s.height as i32];
        }
        self.gfx = Some(g);
        self.say(said);
        self.apply_prefs();
        self.start = Instant::now();
        self.app_start();
    }

    fn user_event(&mut self, event_loop: &ActiveEventLoop, ev: Ev) {
        match ev {
            Ev::Ipc(body) => {
                tr(|| format!("ipc handled {}", kind(&body)));
                self.on_ipc(&body)
            }
            Ev::Model(url, r, ms) => self.on_model(url, r, ms),
            Ev::Done(id, r) => self.resume(id, &r),
            Ev::Title(t) => {
                if let Some(g) = self.gfx.as_ref() {
                    g.window.set_title(if t.is_empty() { "cadkit desk" } else { &t });
                }
            }
            Ev::TabIpc(id, body) => self.on_tab_ipc(id, &body),
            Ev::Strip(body) => self.on_strip(&body),
            Ev::Door(r) => self.on_door(event_loop, r),
        }
    }

    fn about_to_wait(&mut self, event_loop: &ActiveEventLoop) {
        if self.gfx.is_none() {
            return;
        }
        self.push_stats();
        // a change that could not be drawn when it came (the window was minimised): drawn once it can be
        if self.dirty && self.gfx.as_ref().is_some_and(|g| g.window.is_minimized() != Some(true)) && !self.shell.as_ref().is_some_and(|s| s.list) && self.last_present.elapsed() > Duration::from_millis(100) {
            self.redraw();
        }
        if self.args.selftest && !self.quit {
            self.selftest();
            if self.quit {
                event_loop.exit();
            }
        }
        if self.shell.as_ref().is_some_and(|s| s.poll_t.elapsed() > Duration::from_secs(1)) {
            self.poll_projects();
        }
        if self.args.probe {
            self.probe_tick();
        }
        let now = Instant::now();
        let mut wake = now + Duration::from_millis(if self.args.selftest || self.args.probe { 5 } else { 100 });
        if let Some(t) = self.refine_at {
            if t <= now {
                self.refine_at = None;
                if let Some(g) = self.gfx.as_ref() {
                    g.window.request_redraw();
                }
            } else {
                wake = wake.min(t);
            }
        }
        event_loop.set_control_flow(ControlFlow::WaitUntil(wake));
    }

    fn window_event(&mut self, event_loop: &ActiveEventLoop, id: WindowId, event: WindowEvent) {
        let Some(g) = self.gfx.as_mut() else { return };
        if id != g.window.id() {
            return;
        }
        match &event {
            #[cfg(windows)]
            WindowEvent::KeyboardInput { event, .. } => tr(|| format!("shell key {:?} {:?} repeat {}", event.physical_key, event.state, event.repeat)),
            WindowEvent::Focused(f) => tr(|| format!("shell focused {f}")),
            #[cfg(windows)]
            WindowEvent::MouseInput { state, .. } => tr(|| format!("shell mouse button {state:?}")),
            _ => {}
        }
        match event {
            WindowEvent::CloseRequested => {
                self.save_session();
                self.save_place();
                event_loop.exit()
            }
            WindowEvent::Resized(s) => {
                // (0 x 0: minimised. Nothing is resized for that, and nothing drawn until it is back.)
                if s.width > 0 && s.height > 0 {
                    if (g.config.width, g.config.height) != (s.width, s.height) {
                        g.config.width = s.width;
                        g.config.height = s.height;
                        g.surface.configure(&g.r.device, &g.config);
                        // (the app's picture is the window less the tab strip)
                        g.r.resize(s.width, s.height.saturating_sub(g.r.top));
                        if let Some(wv) = &g.webview {
                            let _ = wv.set_bounds(wv_rect(s.width, s.height));
                        }
                        if let Some(sh) = self.shell.as_mut() {
                            layout(g, sh);
                        }
                        self.resizes += 1;
                    }
                    self.touch(false);
                    self.note_place();
                    self.redraw();
                }
            }
            WindowEvent::Moved(_) => {
                if screen_curve(g) {
                    self.touch(false);
                    self.redraw();
                }
                self.note_place()
            }
            // another screen's scale: the strip is as many of ITS pixels high (the resize that follows
            // lays everything out again)
            WindowEvent::ScaleFactorChanged { scale_factor, .. } => {
                if let Some(sh) = self.shell.as_mut() {
                    sh.top = (tabs::STRIP_CSS_PX * scale_factor).round() as u32;
                    g.r.top = sh.top;
                    g.r.resize(g.config.width, g.config.height.saturating_sub(sh.top));
                    g.r.look.vsize = page_size(&g.window, self.view.page);
                    layout(g, sh);
                    self.touch(false);
                }
            }
            // the keys are the page's: when the window is given the keyboard it passes it on
            // (only when the shell's own window holds it: handing it over while the page already has it, or
            // on every key, takes the keyboard from the page and gives it back for nothing)
            WindowEvent::Focused(true) => {
                if cap::focus_of(g.hwnd) == g.hwnd {
                    if self.shell.is_some() {
                        self.focus_ui();
                    } else if let Some(wv) = &g.webview {
                        let _ = wv.focus();
                    }
                }
            }
            #[cfg(windows)]
            WindowEvent::ModifiersChanged(m) => {
                self.ctrl = m.state().control_key();
                self.shift = m.state().shift_key();
            }
            // a key that reached the shell's own window all the same (the page had not yet taken the keyboard):
            // it is handed to the page as the key it was, and the keyboard with it
            // (GTK gives every key to the page that has the focus: there is none to hand over on Linux)
            #[cfg(windows)]
            WindowEvent::KeyboardInput { event, .. } => {
                use winit::keyboard::{Key, NamedKey, PhysicalKey};
                use winit::platform::modifier_supplement::KeyEventExtModifierSupplement;
                // the app's own keys, when it is the shell's window that has the keyboard
                if self.shell.is_some() && self.ctrl && event.state.is_pressed() && !event.repeat {
                    let k = match event.key_without_modifiers() {
                        Key::Named(NamedKey::Tab) => Some(if self.shift { "prev" } else { "next" }),
                        Key::Character(c) if c.eq_ignore_ascii_case("w") => Some("close"),
                        _ => None,
                    };
                    if let Some(k) = k {
                        return self.app_key(k);
                    }
                }
                let key = match event.key_without_modifiers() {
                    Key::Character(c) => Some(c.to_string()),
                    Key::Named(NamedKey::Space) => Some(" ".to_string()),
                    Key::Named(NamedKey::Escape) => Some("Escape".to_string()),
                    _ => None,
                };
                if let Some(k) = key {
                    let code = match event.physical_key {
                        PhysicalKey::Code(c) => format!("{c:?}"),
                        _ => String::new(),
                    };
                    let js = format!(
                        "window.dispatchEvent(new KeyboardEvent('{}',{{key:{},code:{},ctrlKey:{},shiftKey:{},repeat:{},bubbles:true,cancelable:true}}))",
                        if event.state.is_pressed() { "keydown" } else { "keyup" },
                        json!(k),
                        json!(code),
                        self.ctrl,
                        self.shift,
                        event.repeat
                    );
                    if let Some(wv) = page_of(g, &self.shell) {
                        let _ = wv.evaluate_script(&js);
                    }
                }
                if event.state.is_pressed() && !event.repeat && cap::focus_of(g.hwnd) == g.hwnd {
                    if self.shell.is_some() {
                        self.focus_ui();
                    } else if let Some(wv) = &g.webview {
                        let _ = wv.focus();
                    }
                }
            }
            WindowEvent::RedrawRequested => self.redraw(),
            _ => {}
        }
    }
}

/// The app, before it has a window: IS ONE RUNNING ALREADY? Then it is told what this start was asked to
/// open (or just to come forward), and this one ends. True: that was done.
fn hand_over(args: &Args, port: u16) -> bool {
    let Some(pong) = door::ask(port, "/ping", Duration::from_secs(2)).and_then(|t| serde_json::from_str::<Value>(&t).ok()) else { return false };
    if pong["app"] != "cadkit-desktop" {
        return false;
    }
    // (this start has the desktop's leave to come in front; the running one is given it)
    cap::allow_foreground(pong["pid"].as_u64().unwrap_or(0) as u32);
    let path = match &args.open {
        Some(d) => format!("/open?dir={}&focus=1", door::encode(&std::path::absolute(d).unwrap_or(PathBuf::from(d)).to_string_lossy())),
        None => "/open?focus=1".to_string(),
    };
    let path = path + &platform::activation().map(|t| format!("&token={}", door::encode(&t))).unwrap_or_default();
    let r = door::ask(port, &path, Duration::from_secs(15));
    println!("cadkit desktop is running already (pid {}): {}", pong["pid"], r.as_deref().unwrap_or("it did not answer"));
    r.is_some()
}

const FRAMEGEN: &str = "NVPRESENT_ENABLE_SMOOTH_MOTION";

/// NVIDIA's Smooth Motion: a Vulkan layer of its Linux driver that puts a picture of its own between every two
/// the program shows. (DLSS Frame Generation itself is a Windows library; NVIDIA has none for Linux.)
fn framegen_there() -> bool {
    cfg!(target_os = "linux") && ["/usr/share", "/etc"].iter().any(|d| std::fs::read_to_string(format!("{d}/vulkan/implicit_layer.d/nvidia_layers.json")).is_ok_and(|s| s.contains(FRAMEGEN)))
}

fn framegen_on() -> bool {
    framegen_there() && std::env::var(FRAMEGEN).is_ok_and(|v| v == "1")
}

fn main() {
    cap::attach_console();
    let mut a = std::env::args().skip(1);
    let mut args = Args { url: None, open: None, data_root: None, page: None, probe: false, port: None, selftest: false, only: String::new(), out: PathBuf::from("out"), backend: None, dxc: None, state: None, data: None, recopy: None, unseen: false };
    while let Some(x) = a.next() {
        match x.as_str() {
            "--selftest" => args.selftest = true,
            "--out" => args.out = PathBuf::from(a.next().expect("--out <dir>")),
            "--backend" => args.backend = Some(a.next().expect("--backend dx12|vulkan")),
            "--dxc" => args.dxc = a.next(),
            "--state" => args.state = a.next().map(PathBuf::from),
            "--data" => args.data = a.next().map(PathBuf::from),
            "--recopy" => args.recopy = Some((PathBuf::from(a.next().expect("--recopy <from> <to>")), PathBuf::from(a.next().expect("--recopy <from> <to>")))),
            "--open" => args.open = a.next(),
            "--data-root" => args.data_root = a.next().map(PathBuf::from),
            "--page" => args.page = a.next().map(PathBuf::from),
            "--probe" => args.probe = true,
            "--port" => args.port = a.next().and_then(|v| v.parse().ok()),
            "-h" | "--help" => {
                eprintln!("usage: desk                    the app: [--open <model folder>] [--data-root <dir>] [--page <index.html>] [--probe] [--port <n>]\n       desk <url> | --selftest[=parts] [url]     one page of a cadkit server (url defaults to http://127.0.0.1:8161/)\n       either: [--out <dir>] [--backend dx12|vulkan] [--dxc <dxcompiler.dll>] [--state <file>] [--data <dir>]");
                return;
            }
            _ if x.starts_with("--selftest=") => {
                args.selftest = true;
                args.only = x["--selftest=".len()..].to_string();
            }
            _ => args.url = Some(x),
        }
    }
    args.unseen = (args.selftest || args.probe) && std::env::var("DESK_SHOW").map_or(true, |v| v != "1");
    if args.selftest && args.url.is_none() {
        args.url = Some("http://127.0.0.1:8161/".into());
    }
    let app = args.url.is_none();
    // (Vulkan looks for its layers once, when it is first loaded: before anything else, and no other thread runs)
    if app && framegen_there() && std::env::var(FRAMEGEN).is_err() && Prefs::load(&prefs_file(&args)).framegen {
        unsafe { std::env::set_var(FRAMEGEN, "1") };
    }
    let port = door::port(args.port, args.probe);
    if app {
        if hand_over(&args, port) {
            cap::end_process(0);
        }
        // ONE BUTTON ON THE TASKBAR: the pinned icon and the running window are the same thing to the
        // desktop when the program says who it is, the same every run
        cap::set_app_id("cadkit.viewer");
    }
    if std::env::var("DESK_TRACE").is_ok_and(|v| v == "1") {
        *TRACE.lock().unwrap() = Some(vec![]);
    }
    if args.selftest {
        std::fs::create_dir_all(&args.out).unwrap();
        cap::keep_display_awake();
    }
    let event_loop = EventLoop::<Ev>::with_user_event().build().unwrap_or_else(|e| {
        eprintln!("CADkit Viewer cannot start: {e}");
        cap::end_process(3)
    });
    // NO RAW INPUT. winit asks the desktop for every key and mouse report as raw input (WM_INPUT, for its
    // device events, which nothing here uses), delivered to this thread even while the page has the
    // keyboard. The desktop holds a key's ordinary message back until its raw one has been taken, and
    // the pointer's behind it: with this thread drawing and not taking input, a key pressed during a drag
    // reached the page half a second late, and then one event every half second (the desktop's patience
    // with a thread that does not answer): no key-up, no mouse-up, a pedal stuck down and the camera dead.
    #[cfg(windows)]
    event_loop.listen_device_events(winit::event_loop::DeviceEvents::Never);
    let now = Instant::now();
    let shell = app.then(|| {
        let data = data_root(&args);
        let _ = std::fs::create_dir_all(&data);
        // the log starts again when it has grown long
        if std::fs::metadata(data.join("log.txt")).is_ok_and(|m| m.len() > 1 << 20) {
            let _ = std::fs::remove_file(data.join("log.txt"));
        }
        let mut note = String::new();
        let ping = json!({"app": "cadkit-desktop", "version": VERSION, "pid": std::process::id(), "exe": std::env::current_exe().unwrap_or_default().to_string_lossy(), "data": data.to_string_lossy(), "probe": args.probe}).to_string();
        let proxy = event_loop.create_proxy();
        if let Err(e) = door::listen(port, ping, args.probe, move |r| proxy.send_event(Ev::Door(r)).is_ok()) {
            // (two started in the same moment: the other has the door by now)
            if hand_over(&args, port) {
                cap::end_process(0);
            }
            note = format!("the door is shut ({e}): builds cannot reach this window");
        }
        Shell { data, tabs: vec![], active: None, list: true, projects: vec![], titles: HashMap::new(), next_id: 0, top: 0, poll_t: now, switch: None, last_switch: Value::Null, ready: false, pushed: String::new(), note, pshot: None }
    });
    let prefs = Prefs::load(&prefs_file(&args)).merged(&serde_json::json!({ "layers": std::env::var("DESK_LAYERS").map(|v| v == "1").ok() }));
    let mut app = App {
        args,
        proxy: event_loop.create_proxy(),
        shell,
        gfx: None,
        view: View::default(),
        names: HashMap::new(),
        part_names: vec![],
        glb_want: String::new(),
        glb_have: String::new(),
        loading: 0,
        dirty: true,
        rigid: false,
        start: now,
        last_msg: now,
        refine_at: None,
        gfx_said: None,
        rest_hold: Duration::ZERO,
        last_present: now,
        t_dirty: now,
        converge_ms: 0.0,
        stat_t: now,
        stat_frames: 0,
        stat_gpu: 0.0,
        stat_last: String::new(),
        meas: Meas::default(),
        t: Test::default(),
        quit: false,
        presents: 0,
        stat_sent: 0,
        resizes: 0,
        ctrl: false,
        shift: false,
        place: [0; 4],
        prefs,
        raster: false,
    };
    event_loop.run_app(&mut app).unwrap();
    app.save_session();
    app.save_place();
    if let Some(t) = TRACE.lock().unwrap().take() {
        let text: String = t.iter().map(|(at, s)| format!("{at:.1} {s}\n")).collect();
        let _ = std::fs::write(app.args.out.join("trace.txt"), text);
    }
    // drop the webview (and its browser processes) before the window goes away
    drop(app.shell.take());
    drop(app.gfx.take());
    println!("closed");
    use std::io::Write;
    let _ = std::io::stdout().flush();
    // Left to unwind by itself the process came out with exit code 122 although everything had gone well
    // (something in the teardown of the webview's or the card's DLLs: not tracked down). It is ended here,
    // with the code that is true.
    cap::end_process(0);
}
