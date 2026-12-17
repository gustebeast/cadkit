//! THE GRAPHICS SETTINGS: what the page's settings window sets (viewer.native.gfx), kept between runs in a
//! file of their own (the app: graphics.json in its data folder; one page of a server: desk-graphics.json
//! beside the program; the selftest: none, it runs on the defaults). DLSS, its enlarging, the tracer's own
//! denoiser, the dynamic range and the light level (the page's) are changed at once; the graphics API and the surface when the
//! program is next started (DESK_SURFACE and --backend still override them).
use crate::gpu::Upscale;
use serde_json::{Value, json};
use std::path::PathBuf;

#[derive(Clone, Debug, PartialEq)]
pub struct Prefs {
    /// DLSS Ray Reconstruction cleans the moving picture, where the card has it
    pub dlss: bool,
    /// ("off" in the file is "auto" in the settings window, as it was before there was a real off: "none")
    pub upscale: Upscale,
    pub no_upscale: bool,
    /// the tracer's own denoiser (when DLSS is not cleaning the picture)
    pub denoise: bool,
    /// "auto" (Vulkan, else DX12), "vulkan" or "dx12": at the next start
    pub backend: String,
    /// "auto" (float where there is one: exact on an HDR desktop, and HDR can be had), "float" or "8bit": at
    /// the next start. Not in the settings window (the dynamic range is); DESK_SURFACE, the file
    pub surface: String,
    /// "hdr": HDR whenever the window's screen is in HDR mode (all of its range); "sdr": the SDR picture on any
    /// screen (on an HDR one: nothing brighter than the desktop's white)
    pub range: String,
    /// the page's light level: 0..2 the browser's own (the page draws the model; nothing is traced), 3 path traced
    pub light: u8,
    /// the printed look: each part's layers drawn on its surfaces (appearance only)
    pub layers: bool,
}

impl Default for Prefs {
    fn default() -> Self {
        Prefs { dlss: true, upscale: Upscale::Off, no_upscale: false, denoise: true, backend: "auto".into(), surface: "auto".into(), range: "hdr".into(), layers: false, light: 3 }
    }
}

impl Prefs {
    pub fn load(file: &Option<PathBuf>) -> Prefs {
        let v = file.as_ref().and_then(|f| std::fs::read_to_string(f).ok()).and_then(|t| serde_json::from_str::<Value>(&t).ok());
        Prefs::default().merged(&v.unwrap_or(Value::Null))
    }

    /// These settings with what `v` says over them (what it says wrongly is left as it was).
    pub fn merged(&self, v: &Value) -> Prefs {
        let mut p = self.clone();
        if let Some(b) = v["dlss"].as_bool() {
            p.dlss = b;
        }
        if let Some(u) = v["upscale"].as_str().and_then(Upscale::parse) {
            p.upscale = u;
            p.no_upscale = false;
        }
        if v["upscale"] == "none" {
            p.upscale = Upscale::Off;
            p.no_upscale = true;
        }
        if let Some(b) = v["denoise"].as_bool() {
            p.denoise = b;
        }
        if let Some(s) = v["backend"].as_str().filter(|s| ["auto", "vulkan", "dx12"].contains(s)) {
            p.backend = s.into();
        }
        if let Some(s) = v["surface"].as_str().filter(|s| ["auto", "float", "8bit"].contains(s)) {
            p.surface = s.into();
        }
        if let Some(s) = v["range"].as_str().filter(|s| ["sdr", "hdr"].contains(s)) {
            p.range = s.into();
        }
        if let Some(l) = v["light"].as_u64().filter(|l| *l <= 3) {
            p.light = l as u8;
        }
        if let Some(b) = v["layers"].as_bool() {
            p.layers = b;
        }
        p
    }

    pub fn to_json(&self) -> Value {
        json!({
            "dlss": self.dlss, "upscale": if self.no_upscale { "none" } else { self.upscale.name() }, "denoise": self.denoise,
            "backend": self.backend, "surface": self.surface, "range": self.range, "light": self.light, "layers": self.layers,
        })
    }

    pub fn save(&self, file: &Option<PathBuf>) {
        if let Some(f) = file {
            if let Some(d) = f.parent() {
                let _ = std::fs::create_dir_all(d);
            }
            let _ = std::fs::write(f, serde_json::to_string_pretty(&self.to_json()).unwrap_or_default());
        }
    }
}
