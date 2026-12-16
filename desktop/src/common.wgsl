struct Globals {
  cam_pos: vec4f,   // xyz eye, w = tan(half fov y)
  cam_r: vec4f,     // xyz right, w = tan(half fov x)
  cam_u: vec4f,
  cam_f: vec4f,
  prev_pos: vec4f,
  prev_r: vec4f,
  prev_u: vec4f,
  prev_f: vec4f,
  size: vec2u,
  frame: u32,
  n: u32,           // samples in accum after the trace of this frame
  reset: u32,
  mode: u32,        // pre pass: 0 plain, 1 temporal reprojection, 2 still with history prior
  spf: u32,
  flags: u32,       // bit0: resolve raw (no denoise), bit1: section cut on, bit3: the surface wants linear values, bit4: the screen decodes a plain 2.4 power, bit5: DLSS, bit6: HDR, bit7: layer lines, bit8: HDR for a desktop of a plain 2.2 power
  denoise: f32,     // 1 = fully denoised, 0 = raw accumulation
  hist_w: f32,
  max_hist: f32,
  near: f32,        // the page camera's near plane
  surf: vec2u,
  vsize: vec2f,     // the size the PAGE projects onto, device px (its canvas may be a pixel larger than ours)
  sun: vec4f,       // xyz towards the sun (CAD frame), w strength
  bg: vec4f,        // backdrop, linear
  clip: vec4f,      // section plane: kept where dot(xyz, p) + w >= 0
  off: vec2u,       // where on the surface the picture's first pixel is (the tabbed app: below its tab strip)
  white: f32,       // a float surface: its 1.0 is 80 nits (scRGB), so linear values x the screen's SDR white
  peak: f32,        // HDR (flags bit 6): the screen's brightest, in the same scRGB units as `white`
  jit: vec2f,       // DLSS (flags bit 5) while the picture moves: where in the pixel this frame's rays leave
  out: vec2u,       // the picture's own size: `size` is what is traced, smaller while DLSS enlarges it (gpu.rs `Upscale`)
}

struct Guide {
  n: u32,       // octahedral normal 16+16
  depth: f32,   // ray distance of first hit; < 0 = background
  albedo: u32,  // rgba8 demodulation albedo
  id: u32,      // part index
}

const PI = 3.14159265358979;
const OTHER_NONE = 0xffffffffu;
const OTHER_MIXED = 0xfffffffeu;
const OTHER_BACKDROP = 0xfffffffdu;

fn oct_wrap(v: vec2f) -> vec2f {
  return (1.0 - abs(v.yx)) * select(vec2f(-1.0), vec2f(1.0), v.xy >= vec2f(0.0));
}
fn oct_enc(n_in: vec3f) -> u32 {
  let n = n_in / (abs(n_in.x) + abs(n_in.y) + abs(n_in.z));
  var o = n.xy;
  if (n.z < 0.0) { o = oct_wrap(o); }
  let q = vec2u(round(clamp(o * 0.5 + 0.5, vec2f(0.0), vec2f(1.0)) * 65535.0));
  return q.x | (q.y << 16u);
}
fn oct_dec(e: u32) -> vec3f {
  let f = vec2f(f32(e & 0xffffu), f32(e >> 16u)) / 65535.0 * 2.0 - 1.0;
  var n = vec3f(f.x, f.y, 1.0 - abs(f.x) - abs(f.y));
  if (n.z < 0.0) { let w = oct_wrap(n.xy); n.x = w.x; n.y = w.y; }
  return normalize(n);
}
fn lum(c: vec3f) -> f32 { return dot(c, vec3f(0.2126, 0.7152, 0.0722)); }

// HDR (flags bit 6): linear light (1.0 the white an SDR picture stops at) to scRGB for a float surface. Up to
// the knee it is the SDR picture exactly, its white as bright as the desktop's (`white`); everything brighter,
// which SDR clips, goes on up the screen's range, rolled off so it meets the screen's peak and never passes it
// (slope 1 at the knee: no seam). The brightest channel is rolled off and the others scaled with it: no hue shift.
// `gamma` (flags bit 8, Linux): the desktop shows an SDR picture, the page's own colours too, with a plain 2.2
// power and not the sRGB curve (KWin), so up to white the light is what THAT makes of the SDR picture's values:
// without it the shadows stood lighter than the same picture in SDR (22 shown as 28), and than the page.
fn hdr_out(lin: vec3f, white: f32, peak: f32, gamma: bool) -> vec3f {
  var l = max(lin, vec3f(0.0));
  if (gamma) {
    let s = select(1.055 * pow(l, vec3f(1.0 / 2.4)) - 0.055, l * 12.92, l <= vec3f(0.0031308));
    l = select(l, pow(s, vec3f(2.2)), l < vec3f(1.0));
  }
  let v = l * white;
  let m = max(v.r, max(v.g, v.b));
  let k = min(white, peak);      // (never under white: a screen with little room above it would show white dimmer than SDR does)
  if (m <= k) { return v; }
  let room = max(peak - k, 1e-3);
  return v * ((k + room * (1.0 - exp(-(m - k) / room))) / m);
}
// what the window is handed in HDR: scRGB as three halves
fn pack_hdr(v: vec3f) -> vec2u { return vec2u(pack2x16float(v.rg), pack2x16float(vec2f(v.b, 1.0))); }

fn ray_dir(px: vec2f, size: vec2f, r: vec4f, u: vec4f, f: vec4f, tany: f32) -> vec3f {
  let ndc = vec2f(px.x / size.x * 2.0 - 1.0, 1.0 - px.y / size.y * 2.0);
  return normalize(f.xyz + r.xyz * (ndc.x * r.w) + u.xyz * (ndc.y * tany));
}
