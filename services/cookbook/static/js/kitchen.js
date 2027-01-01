/**
 * Cookbook kitchen: an interactive three.js diorama of a home kitchen in which
 * the household ticks the appliances it owns.
 *
 *   const handle = mountKitchen(host, { appliances, selected, light, onToggle });
 *   handle.update({ selected, light });   // either key or both
 *   handle.destroy();
 *
 * The page stays the source of truth: a click only calls onToggle(id), and the
 * picture changes when the page answers with update(). Every appliance is a
 * real <button> laid over the canvas, so the scene also works by keyboard. When
 * WebGL or the vendored library is unavailable the same buttons become a plain
 * list of toggles.
 *
 * Layout of this file: tunables, the appliance table, styles, small helpers,
 * the kit (geometry, materials, textures), room and decor builders, appliance
 * builders, the scene (state, camera, interaction, render loop), the DOM layer
 * and the public mount function.
 */

// Loaded on demand so that a missing library or missing WebGL ends in the list fallback, not in a dead page.
const THREE_URL = '../vendor/three/three.module.js';
let THREE = null;

// ── Tunables ──

const DEG = Math.PI / 180;
const TOGGLE_MS = 250;
const HOVER_MS = 140;
const MAX_PIXEL_RATIO = 2;
const HIT_PX = 36;
const DOT_PX = 26;
const DOT_COMPACT_PX = 22;
const COMPACT_BELOW_PX = 440;
const DRAG_START_PX = 6;
const GHOST_ALPHA = 0.56;
const OUTLINE_PX = 1.2;

// Degrees. The camera never swings behind either wall: home sits between them.
// A drag turns it by up to azRange, plus at most azSoft of rubber band.
const CAMERA = { fov: 22, az: 33, el: 26, azRange: 26, azSoft: 6, perPx: 0.28 };

// Metres. The corner of the room is the origin; x runs along the back wall, z towards the viewer.
const ROOM = { w: 4.8, d: 3.1, h: 2.2, wall: 0.14, slab: 0.14 };
const WINDOW = { x0: 2.78, x1: 3.42, y0: 1.14, y1: 1.94 };
const BASE = { plinth: 0.1, top: 0.87, gap: 0.006, front: 0.02 };
const RUN = 0.62;
const TOP = 0.91;
const WALL_UNIT = { y0: 1.45, y1: 2.1, depth: 0.34 };
// The worktop of the peninsula runs on to `bar` on the viewer's side: a breakfast bar with room for two stools.
const PENINSULA = { x1: 2.85, z0: 2.05, z1: 2.7, bar: 2.86 };
// Tall housing between the sink and the fridge; y0..y1 is the open niche for the microwave.
const TALL = { x0: 3.45, x1: 4.09, y0: 1.08, y1: 1.44 };
const FRIDGE = { x0: 4.12, x1: 4.74 };
// Where the lamps hang (x, z): one over the bar, one over the sink. Seen from the home view, each one and its
// cord pass between the appliances and their badges instead of in front of them.
const PENDANTS = [[2.38, 2.4], [3.11, 0.36]];

// ── Appliance table ──
// at: where the appliance stands (its own origin, see each builder); turn: degrees about the vertical;
// badge: the point its round badge is pinned to, relative to `at`; rise: how far the badge floats above that
// point, in badge radii (1 = resting on it, 0 = centred on it); nudge: how the appliance moves on hover or focus.

const APPLIANCES = {
  oven:           { build: _oven,           at: [1.65, 0, RUN],                      turn: 0,  badge: [0, 0.18, 0.03],   rise: 0, nudge: [0, 0, 0.035] },
  hob:            { build: _hob,            at: [1.65, TOP, 0.33],                   turn: 0,  badge: [0, 0.1, -0.16],   rise: 1, nudge: [0, 0.025, 0] },
  microwave:      { build: _microwave,      at: [(TALL.x0 + TALL.x1) / 2, TALL.y0, 0.45], turn: 0, badge: [0, 0.31, 0.16], rise: 1, nudge: [0, 0, 0.035] },
  airfryer:       { build: _airfryer,       at: [2.52, TOP, 0.34],                   turn: 0,  badge: [0, 0.4, 0],       rise: 1, nudge: [0, 0.04, 0] },
  blender:        { build: _blender,        at: [0.34, TOP, 2.38],                   turn: 30, badge: [0, 0.5, 0],       rise: 1, nudge: [0, 0.04, 0] },
  slowcooker:     { build: _slowcooker,     at: [0.33, TOP, 0.33],                   turn: 45, badge: [0, 0.3, 0],       rise: 1, nudge: [0, 0.04, 0] },
  pressurecooker: { build: _pressurecooker, at: [0.31, TOP, 1.35],                   turn: 55, badge: [0, 0.35, 0],      rise: 1, nudge: [0, 0.04, 0] },
  deepfryer:      { build: _deepfryer,      at: [1.4, TOP, 2.36],                    turn: 14, badge: [0, 0.29, 0],      rise: 1, nudge: [0, 0.04, 0] },
};

// ── Styles ──

const STYLE_ID = 'cbk-style';
const STYLE = `
.cbk-root { position: relative; width: 100%; height: 100%; overflow: hidden; touch-action: pan-y; cursor: grab;
  user-select: none; -webkit-user-select: none; -webkit-tap-highlight-color: transparent; --cbk-dot: ${DOT_PX}px; }
.cbk-root.cbk-compact { --cbk-dot: ${DOT_COMPACT_PX}px; }
.cbk-root.cbk-dragging { cursor: grabbing; }
.cbk-root.cbk-point { cursor: pointer; }
.cbk-canvas { position: absolute; inset: 0; width: 100%; height: 100%; display: block; opacity: 0; transition: opacity 0.35s ease; }
.cbk-ready .cbk-canvas { opacity: 1; }
.cbk-layer { position: absolute; inset: 0; pointer-events: none; }
.cbk-wait .cbk-layer { visibility: hidden; }
.cbk-spin { position: absolute; left: 50%; top: 50%; width: 22px; height: 22px; margin: -11px 0 0 -11px; border-radius: 50%;
  border: 2px solid color-mix(in srgb, var(--fg, #fff) 18%, transparent); border-top-color: var(--accent, #FB7185); animation: cbk-spin 0.8s linear infinite; }
.cbk-root:not(.cbk-wait) .cbk-spin { display: none; }
@keyframes cbk-spin { to { transform: rotate(360deg); } }

.cbk-badge { position: absolute; left: 0; top: 0; width: ${HIT_PX}px; height: ${HIT_PX}px; margin: -${HIT_PX / 2}px 0 0 -${HIT_PX / 2}px; padding: 0;
  border: 0; border-radius: 50%; background: none; color: inherit; font: inherit; cursor: pointer; pointer-events: auto;
  display: grid; place-items: center; }
.cbk-badge:focus-visible { outline: 2px solid var(--fg, #fff); outline-offset: 1px; }
.cbk-dot { width: var(--cbk-dot); height: var(--cbk-dot); border-radius: 50%; display: grid; place-items: center;
  background: color-mix(in srgb, var(--panel, #161224) 90%, transparent); color: var(--fg, #fff);
  box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--fg, #fff) 60%, transparent), 0 2px 6px rgba(0, 0, 0, 0.4);
  transition: transform 0.16s ease, background-color 0.25s ease, color 0.25s ease, box-shadow 0.25s ease; }
.cbk-light .cbk-dot { background: color-mix(in srgb, var(--fg, #2b2b2b) 88%, transparent); color: var(--panel, #fff);
  box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--panel, #fff) 55%, transparent), 0 2px 6px rgba(0, 0, 0, 0.25); }
.cbk-badge[aria-pressed="true"] .cbk-dot { background: var(--accent, #FB7185); color: #fff;
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent, #FB7185) 35%, transparent), 0 2px 8px rgba(0, 0, 0, 0.35); }
.cbk-dot svg { grid-area: 1 / 1; width: 62%; height: 62%; transition: opacity 0.2s ease, transform 0.25s ease; }
.cbk-check { opacity: 0; transform: scale(0.4) rotate(-30deg); }
.cbk-badge[aria-pressed="true"] .cbk-check { opacity: 1; transform: none; }
.cbk-badge[aria-pressed="true"] .cbk-plus { opacity: 0; transform: scale(0.4) rotate(90deg); }

.cbk-chip { position: absolute; left: 50%; bottom: calc(100% + 1px); padding: 3px 9px; border-radius: 999px; white-space: nowrap;
  font-size: 12px; font-weight: 600; line-height: 1.3; letter-spacing: -0.01em; pointer-events: none;
  background: var(--panel, #161224); color: var(--fg, #fff); border: 1px solid color-mix(in srgb, var(--fg, #fff) 22%, transparent);
  box-shadow: 0 4px 12px rgba(0, 0, 0, 0.3); opacity: 0; transform: translate(calc(-50% + var(--cbk-shift, 0px)), 4px);
  transition: opacity 0.14s ease, transform 0.14s ease; }
.cbk-badge.cbk-below .cbk-chip { bottom: auto; top: calc(100% + 1px); transform: translate(calc(-50% + var(--cbk-shift, 0px)), -4px); }
.cbk-badge.cbk-hot .cbk-dot, .cbk-badge:focus-visible .cbk-dot { transform: scale(1.15); }
.cbk-badge.cbk-hot .cbk-chip, .cbk-badge:focus-visible .cbk-chip { opacity: 1; transform: translate(calc(-50% + var(--cbk-shift, 0px)), 0); }
.cbk-badge.cbk-hot, .cbk-badge:focus-visible { z-index: 2; }

.cbk-list { display: flex; flex-direction: column; justify-content: center; gap: 8px; padding: 10px 12px; overflow: auto; cursor: default; touch-action: auto; }
.cbk-list .cbk-canvas, .cbk-list .cbk-spin { display: none; }
.cbk-list .cbk-layer { position: static; visibility: visible; pointer-events: auto; display: grid; gap: 6px;
  grid-template-columns: repeat(auto-fill, minmax(132px, 1fr)); }
.cbk-list .cbk-badge { position: static; width: auto; height: auto; min-height: ${HIT_PX}px; margin: 0; padding: 4px 10px; border-radius: 10px;
  display: flex; align-items: center; gap: 8px; text-align: left; transform: none !important;
  border: 1px solid color-mix(in srgb, var(--fg, #fff) 16%, transparent); background: color-mix(in srgb, var(--fg, #fff) 5%, transparent); }
.cbk-list .cbk-badge[aria-pressed="true"] { border-color: var(--accent, #FB7185); background: color-mix(in srgb, var(--accent, #FB7185) 14%, transparent); }
.cbk-list .cbk-dot { flex: none; --cbk-dot: 22px; transform: none !important; box-shadow: inset 0 0 0 1.5px color-mix(in srgb, var(--fg, #fff) 45%, transparent); }
.cbk-list .cbk-badge[aria-pressed="true"] .cbk-dot { box-shadow: none; }
.cbk-list .cbk-chip { position: static; padding: 0; border: 0; background: none; box-shadow: none; font-size: 13px; line-height: 1.2; opacity: 0.75;
  transform: none !important; white-space: normal; }
.cbk-list .cbk-badge[aria-pressed="true"] .cbk-chip { opacity: 1; }
.cbk-note { margin: 0; font-size: 12px; line-height: 1.3; text-align: center; color: color-mix(in srgb, var(--fg, #fff) 60%, transparent); }

@media (prefers-reduced-motion: reduce) {
  .cbk-root *, .cbk-root { transition: none !important; }
  .cbk-spin { animation: none; }
}
`;

const ICON_CHECK = '<svg class="cbk-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
const ICON_PLUS = '<svg class="cbk-plus" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>';

let _styleUsers = 0;

function _retainStyle() {
  _styleUsers += 1;
  if (document.getElementById(STYLE_ID)) return;
  const style = document.createElement('style');
  style.id = STYLE_ID;
  style.textContent = STYLE;
  document.head.appendChild(style);
}

function _releaseStyle() {
  _styleUsers -= 1;
  if (_styleUsers <= 0) {
    _styleUsers = 0;
    const style = document.getElementById(STYLE_ID);
    if (style) style.remove();
  }
}

// ── Small helpers ──

const _clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const _easeOut = (t) => 1 - (1 - t) ** 3;
const _easeInOut = (t) => t * t * (3 - 2 * t);
// Overshoots a little before settling: an appliance "lands" when it is added.
const _easeOutBack = (t) => 1 + 2.4 * (t - 1) ** 3 + 1.4 * (t - 1) ** 2;

/** Moves v towards target by at most step. */
function _approach(v, target, step) {
  return v < target ? Math.min(target, v + step) : Math.max(target, v - step);
}

/** Small seeded generator: the same planks, tiles and leaves on every load. */
function _mulberry(seed) {
  let a = seed;
  return () => {
    a = (a + 0x6D2B79F5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Parses "#rgb", "#rrggbb" or "rgb(...)" into [r, g, b] in 0..1, or null. */
function _parseColor(text) {
  const s = String(text || '').trim();
  let m = /^#([0-9a-f]{3})$/i.exec(s);
  if (m) return [...m[1]].map((c) => parseInt(c + c, 16) / 255);
  m = /^#([0-9a-f]{6})(?:[0-9a-f]{2})?$/i.exec(s);
  if (m) return [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16) / 255);
  m = /^rgba?\(\s*([\d.]+)[\s,]+([\d.]+)[\s,]+([\d.]+)/i.exec(s);
  if (m) return [m[1], m[2], m[3]].map((c) => _clamp(parseFloat(c) / 255, 0, 1));
  return null;
}

/** The page's theme tokens as seen by the host, with the Atlas dark values as a fallback. */
function _readTokens(host) {
  const css = getComputedStyle(host);
  const read = (name, fallback) => _parseColor(css.getPropertyValue(name)) || _parseColor(fallback);
  return {
    bg: read('--bg', '#251F38'),
    fg: read('--fg', '#FDF4FF'),
    panel: read('--panel', '#161224'),
    accent: read('--accent', '#FB7185'),
    gold: read('--gold', '#FBBF24'),
  };
}

const _mix = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);

function _hasWebGL() {
  try {
    const gl = document.createElement('canvas').getContext('webgl2');
    // Browsers cap the number of live contexts: hand the probe's one back straight away.
    if (gl) gl.getExtension('WEBGL_lose_context')?.loseContext();
    return !!gl;
  } catch {
    return false;
  }
}

function _canvas(w, h, draw) {
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  draw(canvas.getContext('2d'), w, h);
  return canvas;
}

// ── Geometry helpers ──

/**
 * Box with rounded edges: a subdivided cube whose outer rings of cells are bent
 * around the corners (the idea behind three's RoundedBoxGeometry addon).
 */
function _roundedBox(w, h, d, r) {
  const radius = Math.min(r, w / 2, h / 2, d / 2);
  const arc = radius >= 0.03 ? 3 : radius >= 0.012 ? 2 : 1;
  const n = arc * 2 + 1;
  const geo = new THREE.BoxGeometry(1, 1, 1, n, n, n);
  const pos = geo.attributes.position;
  const nor = geo.attributes.normal;
  const inner = [w / 2 - radius, h / 2 - radius, d / 2 - radius];
  const dir = new THREE.Vector3();
  for (let i = 0; i < pos.count; i++) {
    const p = [pos.getX(i), pos.getY(i), pos.getZ(i)];
    // Pulling every coordinate in by half a cell flattens the centre cell of each face; what is left points along the corner arc.
    dir.set(...p.map((c) => c - Math.sign(c) * 0.5 / n)).normalize();
    pos.setXYZ(i, Math.sign(p[0]) * inner[0] + dir.x * radius, Math.sign(p[1]) * inner[1] + dir.y * radius, Math.sign(p[2]) * inner[2] + dir.z * radius);
    nor.setXYZ(i, dir.x, dir.y, dir.z);
  }
  return geo;
}

/** Profile of a pot standing on y = 0: bottom radius r0, top radius r1, both rims rounded by `bevel`. */
function _potProfile(r0, r1, h, bevel) {
  const b = Math.min(bevel, r0, r1, h / 2);
  const pts = [[0, 0]];
  for (let i = 0; i <= 3; i++) {
    const a = (i / 3 - 1) * Math.PI / 2;
    pts.push([r0 - b + Math.cos(a) * b, b + Math.sin(a) * b]);
  }
  for (let i = 0; i <= 3; i++) {
    const a = (i / 3) * Math.PI / 2;
    pts.push([r1 - b + Math.cos(a) * b, h - b + Math.sin(a) * b]);
  }
  pts.push([0, h]);
  return pts;
}

// ── Textures ──

function _drawPlanks(ctx, w, h, rand) {
  const rows = 8;
  const rowH = h / rows;
  for (let r = 0; r < rows; r++) {
    let x = -rand() * w * 0.5;
    while (x < w) {
      const len = w * (0.45 + rand() * 0.35);
      const shade = 0.86 + rand() * 0.2;
      ctx.fillStyle = `rgb(${Math.round(190 * shade)}, ${Math.round(142 * shade)}, ${Math.round(96 * shade)})`;
      ctx.fillRect(x, r * rowH, len, rowH);
      ctx.fillStyle = 'rgba(70, 40, 20, 0.5)';
      ctx.fillRect(x + len - 1, r * rowH, 2, rowH);
      x += len;
    }
    ctx.fillStyle = 'rgba(70, 40, 20, 0.45)';
    ctx.fillRect(0, r * rowH, w, 2);
  }
  // A few long streaks stand in for grain without looking busy from far away.
  for (let i = 0; i < 60; i++) {
    ctx.fillStyle = `rgba(90, 55, 30, ${0.04 + rand() * 0.06})`;
    ctx.fillRect(rand() * w, rand() * h, 40 + rand() * 120, 1);
  }
}

function _drawTiles(ctx, w, h, rand) {
  const cols = 2;
  const rows = 4;
  const tw = w / cols;
  const th = h / rows;
  ctx.fillStyle = '#c9c1b6';
  ctx.fillRect(0, 0, w, h);
  for (let r = 0; r < rows; r++) {
    for (let c = -1; c <= cols; c++) {
      const shade = 0.955 + rand() * 0.045;
      ctx.fillStyle = `rgb(${Math.round(246 * shade)}, ${Math.round(240 * shade)}, ${Math.round(230 * shade)})`;
      ctx.fillRect(c * tw + (r % 2) * tw / 2 + 2, r * th + 2, tw - 4, th - 4);
    }
  }
}

function _drawRug(ctx, w, h, accent, gold) {
  const css = (c) => `rgb(${c.map((v) => Math.round(v * 255)).join(', ')})`;
  ctx.fillStyle = '#e6dccb';
  ctx.fillRect(0, 0, w, h);
  const bands = [[0.07, 0.05, accent], [0.15, 0.015, gold], [0.88, 0.05, accent], [0.835, 0.015, gold]];
  for (const [at, size, color] of bands) {
    ctx.fillStyle = css(color);
    ctx.fillRect(at * w, 0, size * w, h);
  }
  ctx.fillStyle = 'rgba(120, 100, 80, 0.16)';
  for (let y = 0; y < h; y += 6) ctx.fillRect(0, y, w, 1);
}

function _drawGlow(ctx, w, h) {
  const g = ctx.createRadialGradient(w / 2, h / 2, 0, w / 2, h / 2, w / 2);
  g.addColorStop(0, 'rgba(255, 255, 255, 1)');
  g.addColorStop(0.35, 'rgba(255, 255, 255, 0.45)');
  g.addColorStop(1, 'rgba(255, 255, 255, 0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, w, h);
}

/** Alpha ramp for the lamp cords: solid at the lamp, gone at the top. */
function _drawFade(ctx, w, h) {
  const g = ctx.createLinearGradient(0, 0, 0, h);
  g.addColorStop(0, '#000');
  g.addColorStop(0.7, '#fff');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, w, h);
}

/** The lit inside of the oven as seen through its door: a warm pool of light with two racks. */
function _drawOvenGlow(ctx, w, h) {
  const g = ctx.createRadialGradient(w / 2, h * 0.7, 4, w / 2, h * 0.55, w * 0.62);
  g.addColorStop(0, '#ffd27a');
  g.addColorStop(0.45, '#f08a34');
  g.addColorStop(1, '#5a1c0c');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = 'rgba(40, 12, 4, 0.75)';
  ctx.fillRect(0, h * 0.36, w, 3);
  ctx.fillRect(0, h * 0.66, w, 3);
}

function _drawDigits(ctx, w, h, text, color) {
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, w, h);
  ctx.fillStyle = color;
  ctx.font = `bold ${Math.round(h * 0.72)}px ui-monospace, Menlo, Consolas, monospace`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(text, w / 2, h / 2 + 1);
}

// ── Kit: cached geometry, shared materials, textures ──

function _makeKit(tokens, anisotropy) {
  const boxes = new Map();
  const owned = [];
  const rand = _mulberry(11);
  const track = (thing) => { owned.push(thing); return thing; };

  const texture = (canvas, repeat) => {
    const tex = track(new THREE.CanvasTexture(canvas));
    tex.colorSpace = THREE.SRGBColorSpace;
    tex.anisotropy = anisotropy;
    if (repeat) tex.wrapS = tex.wrapT = THREE.RepeatWrapping;
    return tex;
  };
  const std = (color, roughness, metalness = 0, extra = {}) => track(new THREE.MeshStandardMaterial({ color, roughness, metalness, ...extra }));

  const tex = {
    planks: texture(_canvas(512, 512, (c, w, h) => _drawPlanks(c, w, h, rand)), true),
    tiles: texture(_canvas(256, 256, (c, w, h) => _drawTiles(c, w, h, rand)), true),
    rug: texture(_canvas(256, 128, (c, w, h) => _drawRug(c, w, h, tokens.accent, tokens.gold)), false),
    glow: texture(_canvas(96, 96, _drawGlow), false),
    oven: texture(_canvas(128, 96, _drawOvenGlow), false),
    fade: texture(_canvas(4, 64, _drawFade), false),
  };

  const m = {
    wall: std(0x555555, 0.92),
    slab: std(0x333333, 0.9),
    floor: std(0xffffff, 0.72, 0, { map: tex.planks }),
    tile: std(0xffffff, 0.3, 0, { map: tex.tiles }),
    rug: std(0xffffff, 0.95, 0, { map: tex.rug }),
    cabinet: std(0x5f9c7b, 0.55),
    carcass: std(0x3f6b55, 0.75),
    dark: std(0x15131a, 0.85),
    worktop: std(0xdcd8d2, 0.42),
    steel: std(0xc6cad0, 0.36, 0.85),
    brushed: std(0xd4d7dc, 0.48, 0.4),
    chrome: std(0xf0f2f5, 0.12, 1),
    brass: std(0xd9a441, 0.32, 0.9),
    black: std(0x202026, 0.55),
    gloss: std(0x101015, 0.1, 0.35),
    charcoal: std(0x32323a, 0.42),
    cream: std(0xf1eadc, 0.5),
    wood: std(0xc99b66, 0.6),
    enamel: std(0xdb5f3b, 0.32),
    terracotta: std(0xc7714a, 0.8),
    leaf: std(0x58a66b, 0.7),
    leafDeep: std(0x3a7a50, 0.7),
    coral: std(0xfb7185, 0.5),
    smoothie: std(0xe9698c, 0.35),
    orange: std(0xf2a23a, 0.55),
    apple: std(0xd8483a, 0.45),
    lime: std(0xa3c94a, 0.55),
    pasta: std(0xe6c36a, 0.7),
    glass: std(0xdff1f5, 0.04, 0, { transparent: true, opacity: 0.28, side: THREE.DoubleSide, depthWrite: false }),
    pane: std(0x9fb4e8, 0.03, 0, { transparent: true, opacity: 0.22, depthWrite: false }),
    shadeInner: std(0xfff1d6, 0.6, 0, { emissive: 0xffc27a, emissiveIntensity: 1.1, side: THREE.BackSide }),
    bulb: std(0xffffff, 0.4, 0, { emissive: 0xffd9a0, emissiveIntensity: 4 }),
    strip: std(0xffffff, 0.4, 0, { emissive: 0xffd9a8, emissiveIntensity: 2.2 }),
    cord: track(new THREE.MeshBasicMaterial({ color: 0x15131a, alphaMap: tex.fade, transparent: true, depthWrite: false })),
  };

  const box = (w, h, d, r = 0.006) => {
    const key = [w, h, d, r].map((v) => v.toFixed(4)).join('|');
    let geo = boxes.get(key);
    if (!geo) {
      geo = track(_roundedBox(w, h, d, r));
      boxes.set(key, geo);
    }
    return geo;
  };
  const turned = (points, segments = 28) => track(new THREE.LatheGeometry(points.map(([r, y]) => new THREE.Vector2(r, y)), segments));
  const tube = (r0, r1, h, bevel = 0.006, segments = 28) => turned(_potProfile(r0, r1, h, bevel), segments);
  /** Flat panel facing +z whose texture repeats every `tile` metres. */
  const plain = (w, h, tile = 0) => {
    const geo = track(new THREE.PlaneGeometry(w, h));
    if (tile) {
      const uv = geo.attributes.uv;
      for (let i = 0; i < uv.count; i++) uv.setXY(i, uv.getX(i) * w / tile, uv.getY(i) * h / tile);
    }
    return geo;
  };

  const add = (parent, geometry, material, x = 0, y = 0, z = 0) => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = !material.transparent;
    parent.add(mesh);
    return mesh;
  };
  /** A rounded box given by its extents on each axis. */
  const span = (parent, material, xs, ys, zs, r = 0.006) => add(
    parent, box(xs[1] - xs[0], ys[1] - ys[0], zs[1] - zs[0], r), material,
    (xs[0] + xs[1]) / 2, (ys[0] + ys[1]) / 2, (zs[0] + zs[1]) / 2,
  );
  /** A round bar between two points: handles, cords, legs, spoons. */
  const up = new THREE.Vector3(0, 1, 0);
  const bar = (parent, material, radius, from, to) => {
    const a = new THREE.Vector3(...from);
    const dir = new THREE.Vector3(...to).sub(a);
    const mesh = add(parent, tube(radius, radius, dir.length(), radius * 0.6, 12), material, a.x, a.y, a.z);
    mesh.quaternion.setFromUnitVectors(up, dir.normalize());
    return mesh;
  };

  // The three helpers below register what "switched on" means for an appliance; the scene drives them from one glow level.
  /** A material that lights up when the appliance is owned: displays, rings, the oven window. */
  const lit = (group, emissive, max, extra = {}) => {
    const material = std(0x15131a, 0.35, 0, { emissive, emissiveIntensity: 0, ...extra });
    (group.userData.lit ||= []).push({ material, max });
    return material;
  };
  /** A soft additive glow sprite. */
  const halo = (group, color, size, max, x, y, z) => {
    const material = track(new THREE.SpriteMaterial({ map: tex.glow, color, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, opacity: 0 }));
    const sprite = new THREE.Sprite(material);
    sprite.position.set(x, y, z);
    sprite.scale.set(size, size, 1);
    group.add(sprite);
    (group.userData.halos ||= []).push({ material, max });
    return sprite;
  };
  /** A small point light that belongs to an appliance. */
  const lamp = (group, color, max, x, y, z) => {
    const light = new THREE.PointLight(color, 0, 2.5, 2);
    light.position.set(x, y, z);
    group.add(light);
    (group.userData.lamps ||= []).push({ light, max });
    return light;
  };
  const digits = (text, color) => texture(_canvas(128, 48, (c, w, h) => _drawDigits(c, w, h, text, color)), false);

  const leaf = track(new THREE.SphereGeometry(0.5, 10, 6));
  leaf.scale(0.42, 0.07, 1);
  leaf.translate(0, 0, 0.5);
  // One metre of lamp cord, open-ended so that its texture runs from bottom to top.
  const cord = track(new THREE.CylinderGeometry(0.005, 0.005, 1, 8, 1, true));
  cord.translate(0, 0.5, 0);

  return {
    m, tex, rand, track, box, turned, tube, plain, add, span, bar, lit, halo, lamp, digits, leaf, cord,
    dispose() { for (const thing of owned) thing.dispose(); },
  };
}

// ── Room ──

function _room(k) {
  const g = new THREE.Group();
  const { m } = k;
  const { w, d, h, wall: t, slab } = ROOM;

  k.span(g, m.slab, [-t, w], [-slab, 0], [-t, d], 0.02);
  const floor = k.add(g, k.plain(w - 0.03, d - 0.03, 1), m.floor, w / 2, 0.002, d / 2);
  floor.rotation.x = -Math.PI / 2;
  floor.castShadow = false;

  // The back wall is one extruded outline so that the window is a real opening: the page shows through it.
  const bevel = 0.008;
  const outline = new THREE.Shape();
  outline.moveTo(-t, 0);
  outline.lineTo(w, 0);
  outline.lineTo(w, h);
  outline.lineTo(-t, h);
  outline.closePath();
  const hole = new THREE.Path();
  hole.moveTo(WINDOW.x0, WINDOW.y0);
  hole.lineTo(WINDOW.x0, WINDOW.y1);
  hole.lineTo(WINDOW.x1, WINDOW.y1);
  hole.lineTo(WINDOW.x1, WINDOW.y0);
  hole.closePath();
  outline.holes.push(hole);
  const back = k.track(new THREE.ExtrudeGeometry(outline, {
    depth: t - 2 * bevel, bevelEnabled: true, bevelThickness: bevel, bevelSize: bevel, bevelOffset: -bevel, bevelSegments: 2,
  }));
  back.translate(0, 0, bevel - t);
  k.add(g, back, m.wall);
  k.span(g, m.wall, [-t, 0], [0, h], [0, d], bevel);

  // Tiled splashback above both worktops; it stops under the window sill.
  const tiles = (len, height) => k.plain(len, height, 0.4);
  const top = WALL_UNIT.y0 + 0.02;
  const low = TALL.x0 - (WINDOW.x0 - 0.04);
  k.add(g, tiles(WINDOW.x0 - 0.04, top - TOP), m.tile, (WINDOW.x0 - 0.04) / 2, (TOP + top) / 2, 0.004);
  k.add(g, tiles(low, WINDOW.y0 - 0.03 - TOP), m.tile, TALL.x0 - low / 2, (TOP + WINDOW.y0 - 0.03) / 2, 0.004);
  k.add(g, tiles(PENINSULA.bar, top - TOP), m.tile, 0.004, (TOP + top) / 2, PENINSULA.bar / 2).rotation.y = Math.PI / 2;

  // Window: frame, cross bars, glass and a sill deep enough for two herb pots.
  const { x0, x1, y0, y1 } = WINDOW;
  const fz = [-0.1, -0.03];
  k.span(g, m.cream, [x0, x1], [y0, y0 + 0.035], fz);
  k.span(g, m.cream, [x0, x1], [y1 - 0.035, y1], fz);
  k.span(g, m.cream, [x0, x0 + 0.035], [y0, y1], fz);
  k.span(g, m.cream, [x1 - 0.035, x1], [y0, y1], fz);
  k.span(g, m.cream, [(x0 + x1) / 2 - 0.012, (x0 + x1) / 2 + 0.012], [y0, y1], [-0.085, -0.045], 0.004);
  k.span(g, m.cream, [x0, x1], [y0 + 0.5, y0 + 0.524], [-0.085, -0.045], 0.004);
  k.span(g, m.pane, [x0 + 0.02, x1 - 0.02], [y0 + 0.02, y1 - 0.02], [-0.07, -0.06], 0.002);
  k.span(g, m.cream, [x0 - 0.04, x1 + 0.04], [y0 - 0.035, y0], [-0.03, 0.1], 0.008);
  return g;
}

// ── Cabinets ──

/** One cabinet front in the plane z = face, with a brass bar handle near its top or bottom edge (or none). */
function _front(k, g, xs, ys, face, handle) {
  const inset = BASE.gap / 2;
  k.span(g, k.m.cabinet, [xs[0] + inset, xs[1] - inset], [ys[0] + inset, ys[1] - inset], [face - BASE.front, face], 0.007);
  if (!handle) return;
  const cx = (xs[0] + xs[1]) / 2;
  const y = handle === 'top' ? ys[1] - 0.063 : ys[0] + 0.061;
  k.span(g, k.m.brass, [cx - 0.07, cx + 0.07], [y - 0.008, y + 0.008], [face - 0.004, face + 0.021], 0.006);
}

/** Fronts of one base module on a run that faces local +z; x0 is its left edge. */
function _baseFronts(k, g, kind, x0, w) {
  const ys = [BASE.plinth, BASE.top];
  if (kind === 'drawers') {
    let y = BASE.top;
    for (const height of [0.2, 0.25, 0.32]) {
      _front(k, g, [x0, x0 + w], [y - height, y], RUN, 'top');
      y -= height;
    }
  } else if (kind === 'doors') {
    const n = w > 0.62 ? 2 : 1;
    for (let i = 0; i < n; i++) _front(k, g, [x0 + (i * w) / n, x0 + ((i + 1) * w) / n], ys, RUN, 'top');
  } else if (kind === 'panel') {
    _front(k, g, [x0, x0 + w], ys, RUN, null);
  }
}

function _cabinets(k) {
  const g = new THREE.Group();
  const { m } = k;
  const body = [BASE.plinth, BASE.top];
  const toe = [0, BASE.plinth];

  // Back run, left to right: blind corner, drawers, the oven housing, two doors, the sink unit.
  const back = [['blank', 0.65], ['drawers', 0.7], ['oven', 0.6], ['doors', 0.8], ['doors', 0.7]];
  let x = 0;
  for (const [kind, w] of back) {
    // The oven module is a recess: with no oven in it, it reads as an empty slot behind the ghost.
    k.span(g, m.carcass, [x, x + w], body, [0.01, RUN - (kind === 'oven' ? 0.07 : BASE.front)], 0.003);
    _baseFronts(k, g, kind, x, w);
    x += w;
  }
  const backEnd = x;
  k.span(g, m.dark, [0.02, backEnd - 0.01], toe, [0.05, RUN - 0.07], 0.003);

  // Left run: the same modules, turned to face the room.
  const left = new THREE.Group();
  left.position.set(0, 0, PENINSULA.z0);
  left.rotation.y = Math.PI / 2;
  const leftLen = PENINSULA.z0 - RUN;
  k.span(left, m.carcass, [0, leftLen], body, [0.01, RUN - BASE.front], 0.003);
  k.span(left, m.dark, [0, leftLen], toe, [0.05, RUN - 0.07], 0.003);
  for (let i = 0; i < 3; i++) _baseFronts(k, left, 'doors', (i * leftLen) / 3, leftLen / 3);
  g.add(left);

  // Peninsula: plain panels towards the viewer and on its free end.
  const { x1: px, z0: pz0, z1: pz1, bar } = PENINSULA;
  k.span(g, m.carcass, [0.01, px - BASE.front], body, [pz0, pz1 - BASE.front], 0.003);
  k.span(g, m.dark, [0.02, px - 0.07], toe, [pz0 + 0.07, pz1 - 0.07], 0.003);
  const face = new THREE.Group();
  face.position.z = pz1 - RUN;
  for (let i = 0; i < 4; i++) _baseFronts(k, face, 'panel', (i * px) / 4, px / 4);
  g.add(face);
  k.span(g, m.cabinet, [px - BASE.front, px], [BASE.plinth + BASE.gap, BASE.top - BASE.gap], [pz0 + 0.003, pz1 - 0.003], 0.007);

  // Worktop: overlapping slabs (same stone, so the overlaps are invisible) that leave the sink open.
  // It butts against the tall housing on the right and overhangs the peninsula as a breakfast bar.
  const stone = [BASE.top, TOP];
  const lip = 0.02;
  const sink = { x0: 2.87, x1: 3.35, z0: 0.14, z1: 0.52 };
  k.span(g, m.worktop, [0, sink.x0], stone, [0, RUN + lip], 0.012);
  k.span(g, m.worktop, [sink.x0 - 0.05, backEnd], stone, [sink.z1, RUN + lip], 0.012);
  k.span(g, m.worktop, [sink.x0 - 0.05, backEnd], stone, [0, sink.z0], 0.012);
  k.span(g, m.worktop, [sink.x1, backEnd], stone, [0, RUN + lip], 0.012);
  k.span(g, m.worktop, [0, RUN + lip], stone, [0, bar], 0.012);
  k.span(g, m.worktop, [0, px + lip], stone, [pz0 - lip, bar], 0.012);

  // Sink: a steel basin dropped into the opening, and a gooseneck tap behind it.
  const rim = TOP - 0.004;
  k.span(g, m.steel, [sink.x0 - 0.01, sink.x1 + 0.01], [0.74, 0.755], [sink.z0 - 0.01, sink.z1 + 0.01], 0.004);
  k.span(g, m.steel, [sink.x0 - 0.012, sink.x0], [0.74, rim], [sink.z0 - 0.01, sink.z1 + 0.01], 0.004);
  k.span(g, m.steel, [sink.x1, sink.x1 + 0.012], [0.74, rim], [sink.z0 - 0.01, sink.z1 + 0.01], 0.004);
  k.span(g, m.steel, [sink.x0, sink.x1], [0.74, rim], [sink.z0 - 0.012, sink.z0], 0.004);
  k.span(g, m.steel, [sink.x0, sink.x1], [0.74, rim], [sink.z1, sink.z1 + 0.012], 0.004);
  k.add(g, k.tube(0.022, 0.022, 0.004, 0.002, 16), m.dark, 3.11, 0.755, 0.33);
  const tapX = 3.11;
  k.add(g, k.tube(0.026, 0.02, 0.05, 0.006, 16), m.chrome, tapX, TOP, 0.075);
  const neck = new THREE.CatmullRomCurve3([[0, 0.04, 0], [0, 0.25, 0], [0, 0.325, 0.05], [0, 0.31, 0.13], [0, 0.255, 0.155]].map((p) => new THREE.Vector3(...p)));
  k.add(g, k.track(new THREE.TubeGeometry(neck, 28, 0.012, 10)), m.chrome, tapX, TOP, 0.075);
  k.bar(g, m.chrome, 0.007, [tapX + 0.02, TOP + 0.045, 0.075], [tapX + 0.075, TOP + 0.075, 0.075]);
  return g;
}

function _wallUnits(k) {
  const g = new THREE.Group();
  const { m } = k;
  const { y0, y1, depth } = WALL_UNIT;
  const door = (xa, xb, ya, yb) => _front(k, g, [xa, xb], [ya, yb], depth, 'bottom');

  // Corner cupboard, then a flap door above an open niche for the cookbooks.
  k.span(g, m.carcass, [0, 0.66], [y0, y1], [0, depth - BASE.front], 0.003);
  door(0.005, 0.66, y0, y1);
  const niche = { x0: 0.66, x1: 1.34, top: 1.83 };
  k.span(g, m.carcass, [niche.x0, niche.x1], [niche.top, y1], [0, depth - BASE.front], 0.003);
  door(niche.x0, niche.x1, niche.top, y1);
  k.span(g, m.carcass, [niche.x0, niche.x1], [y0, y0 + 0.022], [0, depth], 0.003);
  k.span(g, m.carcass, [niche.x0, niche.x0 + 0.022], [y0, niche.top], [0, depth], 0.003);
  k.span(g, m.carcass, [niche.x1 - 0.022, niche.x1], [y0, niche.top], [0, depth], 0.003);
  k.span(g, m.dark, [niche.x0, niche.x1], [y0, niche.top], [0, 0.02], 0.003);
  let bookX = niche.x0 + 0.05;
  for (const [cover, thick, tall] of [[m.coral, 0.045, 0.27], [m.cream, 0.035, 0.24], [m.leafDeep, 0.05, 0.29], [m.pasta, 0.032, 0.22], [m.terracotta, 0.045, 0.26]]) {
    k.span(g, cover, [bookX, bookX + thick], [y0 + 0.022, y0 + 0.022 + tall], [0.07, 0.27], 0.004);
    bookX += thick + 0.004;
  }
  k.add(g, k.tube(0.06, 0.09, 0.075, 0.012, 20), m.cream, niche.x1 - 0.17, y0 + 0.022, 0.18);

  // Two doors between the hood and the window.
  k.span(g, m.carcass, [1.95, 2.71], [y0, y1], [0, depth - BASE.front], 0.003);
  door(1.95, 2.33, y0, y1);
  door(2.33, 2.71, y0, y1);

  // Warm strips under the cupboards wash the tiles with light.
  k.span(g, m.strip, [0.06, 0.6], [y0 - 0.012, y0 - 0.002], [0.1, 0.13], 0.003).castShadow = false;
  k.span(g, m.strip, [2.0, 2.66], [y0 - 0.012, y0 - 0.002], [0.1, 0.13], 0.003).castShadow = false;

  // Extractor hood over the hob.
  k.span(g, m.steel, [1.36, 1.94], [1.53, 1.6], [0, 0.5], 0.016);
  k.span(g, m.steel, [1.51, 1.79], [1.6, ROOM.h], [0, 0.28], 0.012);
  k.span(g, m.strip, [1.46, 1.84], [1.522, 1.532], [0.22, 0.3], 0.003).castShadow = false;
  return g;
}

/** Tall housing next to the fridge: drawers below, a cupboard above, and between them the niche for the microwave. */
function _tallUnit(k) {
  const g = new THREE.Group();
  const { m } = k;
  const { x0, x1, y0, y1 } = TALL;
  const top = WALL_UNIT.y1;
  const board = 0.022;
  k.span(g, m.carcass, [x0, x1], [BASE.plinth, y0], [0.01, RUN - BASE.front], 0.003);
  k.span(g, m.carcass, [x0, x1], [y1, top], [0.01, RUN - BASE.front], 0.003);
  k.span(g, m.carcass, [x0, x1], [y0 - board, y0], [0.01, RUN], 0.003);
  k.span(g, m.carcass, [x0, x1], [y1, y1 + board], [0.01, RUN], 0.003);
  k.span(g, m.carcass, [x0, x0 + board], [y0, y1], [0.01, RUN], 0.003);
  k.span(g, m.carcass, [x1 - board, x1], [y0, y1], [0.01, RUN], 0.003);
  k.span(g, m.carcass, [x0, x1], [y0, y1], [0.01, 0.06], 0.003);
  k.span(g, m.dark, [x0 + 0.02, x1 - 0.02], [0, BASE.plinth], [0.05, RUN - 0.07], 0.003);
  _front(k, g, [x0, x1], [BASE.plinth, 0.46], RUN, 'top');
  _front(k, g, [x0, x1], [0.46, y0 - board], RUN, 'top');
  _front(k, g, [x0, x1], [y1 + board, top], RUN, 'bottom');
  return g;
}

function _fridge(k) {
  const g = new THREE.Group();
  const { m } = k;
  const xs = [FRIDGE.x0, FRIDGE.x1];
  k.span(g, m.cream, xs, [0.04, 1.9], [0.02, 0.62], 0.05);
  k.span(g, m.cream, [xs[0] + 0.004, xs[1] - 0.004], [0.06, 1.34], [0.6, 0.665], 0.035);
  k.span(g, m.cream, [xs[0] + 0.004, xs[1] - 0.004], [1.37, 1.885], [0.6, 0.665], 0.035);
  k.bar(g, m.chrome, 0.013, [xs[0] + 0.07, 0.92, 0.69], [xs[0] + 0.07, 1.26, 0.69]);
  k.bar(g, m.chrome, 0.013, [xs[0] + 0.07, 1.45, 0.69], [xs[0] + 0.07, 1.68, 0.69]);
  for (const y of [0.92, 1.26, 1.45, 1.68]) k.bar(g, m.chrome, 0.008, [xs[0] + 0.07, y, 0.66], [xs[0] + 0.07, y, 0.69]);
  k.span(g, m.dark, [xs[0] + 0.04, xs[1] - 0.04], [0, 0.05], [0.06, 0.58], 0.004);
  // A shopping note under a magnet on the upper door.
  k.span(g, m.pasta, [xs[0] + 0.3, xs[0] + 0.41], [1.55, 1.68], [0.661, 0.668], 0.003);
  k.add(g, k.tube(0.016, 0.016, 0.009, 0.003, 14), m.coral, xs[0] + 0.355, 1.662, 0.666).rotation.x = Math.PI / 2;
  k.add(g, k.tube(0.018, 0.018, 0.009, 0.003, 14), m.leaf, xs[0] + 0.49, 1.6, 0.663).rotation.x = Math.PI / 2;
  return g;
}

// ── Decor ──

/** A pot of leaves: `count` blades fanned around the stem, the inner ones more upright. */
function _plant(k, parent, x, y, z, { pot, potH, count, size, material = k.m.terracotta }) {
  const g = new THREE.Group();
  g.position.set(x, y, z);
  k.add(g, k.tube(pot * 0.78, pot, potH, 0.01, 20), material);
  k.add(g, k.tube(pot * 0.86, pot * 0.86, 0.01, 0.002, 20), k.m.dark, 0, potH - 0.012, 0);
  for (let i = 0; i < count; i++) {
    const ring = i / count;
    const blade = k.add(g, k.leaf, i % 3 ? k.m.leaf : k.m.leafDeep, 0, potH - 0.01, 0);
    blade.rotation.order = 'YXZ';
    blade.rotation.y = i * 2.4 + k.rand() * 0.5;
    blade.rotation.x = -(0.35 + ring * 0.95 + k.rand() * 0.15);
    blade.scale.setScalar(size * (0.75 + k.rand() * 0.4));
  }
  parent.add(g);
  return g;
}

/** A counter stool: a round cushion on four splayed legs, held together by a foot ring. */
function _stool(k, g, x, z) {
  const { m } = k;
  k.add(g, k.tube(0.14, 0.14, 0.022, 0.006, 24), m.wood, x, 0.59, z);
  k.add(g, k.tube(0.15, 0.158, 0.05, 0.02, 24), m.coral, x, 0.61, z);
  for (const [sx, sz] of [[-1, -1], [1, -1], [-1, 1], [1, 1]]) {
    k.bar(g, m.wood, 0.015, [x + sx * 0.085, 0.6, z + sz * 0.085], [x + sx * 0.135, 0, z + sz * 0.135]);
  }
  k.add(g, k.track(new THREE.TorusGeometry(0.165, 0.008, 8, 28)), m.brass, x, 0.2, z).rotation.x = Math.PI / 2;
}

function _pendant(k, g, x, z, lights) {
  const { m } = k;
  const y = 1.62;
  // Shade: outside in the accent colour, inside a lit shell so it glows from below.
  const profile = [[0.14, 0], [0.136, 0.03], [0.11, 0.1], [0.065, 0.16], [0.03, 0.185], [0, 0.19]];
  k.add(g, k.turned(profile), m.coral, x, y, z);
  k.add(g, k.turned(profile.map(([r, h]) => [Math.max(0, r - 0.006), h - 0.004])), m.shadeInner, x, y, z).castShadow = false;
  k.add(g, k.track(new THREE.SphereGeometry(0.036, 16, 12)), m.bulb, x, y + 0.045, z).castShadow = false;
  // There is no ceiling to hang from: the cord simply fades out on its way up.
  k.add(g, k.cord, m.cord, x, y + 0.185, z).scale.y = 0.8;
  k.add(g, k.tube(0.04, 0.03, 0.02, 0.004, 16), m.brass, x, y + 0.185, z);
  const light = new THREE.PointLight(0xffc98a, 1, 4.5, 2);
  light.position.set(x, y - 0.02, z);
  g.add(light);
  lights.push({ light, base: 1.15 });
  const glow = new THREE.Sprite(k.track(new THREE.SpriteMaterial({ map: k.tex.glow, color: 0xffc27a, blending: THREE.AdditiveBlending, depthWrite: false, transparent: true, opacity: 0.55 })));
  glow.position.set(x, y + 0.02, z);
  glow.scale.set(0.5, 0.5, 1);
  g.add(glow);
}

function _decor(k, lights) {
  const g = new THREE.Group();
  const { m } = k;

  // Pendants, then the breakfast bar: a bowl of fruit, coffee for two and two stools.
  for (const [x, z] of PENDANTS) _pendant(k, g, x, z, lights);
  const [bx, bz] = [1.92, 2.42];
  const bowl = [[0, 0], [0.07, 0], [0.135, 0.05], [0.155, 0.09], [0.145, 0.092], [0.12, 0.05], [0.06, 0.016], [0, 0.016]];
  k.add(g, k.turned(bowl), m.cream, bx, TOP, bz);
  const fruit = k.track(new THREE.SphereGeometry(0.046, 16, 12));
  k.add(g, fruit, m.orange, bx + 0.04, TOP + 0.075, bz + 0.02);
  k.add(g, fruit, m.apple, bx - 0.045, TOP + 0.072, bz + 0.035);
  k.add(g, fruit, m.lime, bx - 0.005, TOP + 0.072, bz - 0.055);
  k.add(g, fruit, m.orange, bx, TOP + 0.135, bz + 0.005);
  const mug = k.tube(0.034, 0.04, 0.085, 0.01, 18);
  const ear = k.track(new THREE.TorusGeometry(0.024, 0.007, 8, 16, Math.PI));
  for (const [x, z, glaze] of [[1.96, 2.74, m.coral], [2.46, 2.72, m.cream]]) {
    k.add(g, mug, glaze, x, TOP, z);
    k.add(g, ear, glaze, x + 0.04, TOP + 0.045, z).rotation.z = -Math.PI / 2;
  }
  k.add(g, k.tube(0.07, 0.1, 0.016, 0.006, 24), m.cream, 2.64, TOP, 2.7);
  for (const x of [2.06, 2.66]) _stool(k, g, x, PENINSULA.bar + 0.07);

  // Chopping board leaning on the tiles, and a crock of wooden spoons, left of the hob.
  const board = k.span(g, m.wood, [0.9, 1.17], [TOP + 0.005, TOP + 0.385], [0.05, 0.072], 0.012);
  board.rotation.x = -0.16;
  const crock = 1.27;
  k.add(g, k.tube(0.05, 0.058, 0.13, 0.008, 20), m.cream, crock, TOP, 0.17);
  k.bar(g, m.wood, 0.008, [crock, TOP + 0.02, 0.17], [crock - 0.03, TOP + 0.27, 0.14]);
  k.bar(g, m.wood, 0.008, [crock, TOP + 0.02, 0.17], [crock + 0.04, TOP + 0.25, 0.16]);
  k.bar(g, m.coral, 0.008, [crock, TOP + 0.02, 0.17], [crock + 0.01, TOP + 0.24, 0.21]);

  // Oil and vinegar next to the hob.
  k.add(g, k.tube(0.026, 0.026, 0.15, 0.01, 16), m.leafDeep, 2.04, TOP, 0.12);
  k.add(g, k.tube(0.01, 0.01, 0.05, 0.003, 12), m.dark, 2.04, TOP + 0.15, 0.12);
  k.add(g, k.tube(0.024, 0.024, 0.12, 0.01, 16), m.pasta, 2.12, TOP, 0.16);
  k.add(g, k.tube(0.01, 0.01, 0.04, 0.003, 12), m.dark, 2.12, TOP + 0.12, 0.16);

  // Herbs on the window sill.
  _plant(k, g, 2.95, WINDOW.y0, 0.04, { pot: 0.05, potH: 0.07, count: 9, size: 0.13 });
  _plant(k, g, 3.25, WINDOW.y0, 0.04, { pot: 0.05, potH: 0.07, count: 9, size: 0.11, material: m.cream });

  // Open shelf on the left wall, high enough to stay clear of the badges below it: jars, bowls and a small plant.
  const shelf = 1.8;
  k.span(g, m.wood, [0, 0.24], [shelf - 0.03, shelf], [0.9, 2.2], 0.008);
  for (const z of [1.05, 2.05]) k.span(g, m.dark, [0, 0.2], [shelf - 0.09, shelf - 0.03], [z - 0.012, z + 0.012], 0.004);
  for (const [z, fill, height] of [[1.08, m.pasta, 0.17], [1.24, m.terracotta, 0.13]]) {
    k.add(g, k.tube(0.05, 0.05, height * 0.72, 0.008, 18), fill, 0.12, shelf + 0.002, z);
    k.add(g, k.tube(0.056, 0.056, height, 0.01, 18), m.glass, 0.12, shelf, z);
    k.add(g, k.tube(0.058, 0.058, 0.025, 0.006, 18), m.wood, 0.12, shelf + height, z);
  }
  [m.cream, m.coral, m.cream].forEach((mat, i) => k.add(g, k.tube(0.06, 0.095, 0.045, 0.01, 20), mat, 0.12, shelf + i * 0.028, 1.56));
  _plant(k, g, 0.12, shelf, 1.95, { pot: 0.055, potH: 0.08, count: 10, size: 0.16, material: m.cream });

  // A plant in the open corner of the floor, and a striped rug in front of the sink.
  _plant(k, g, 4.42, 0, 2.72, { pot: 0.12, potH: 0.24, count: 11, size: 0.34, material: m.cream });
  const rug = k.add(g, k.plain(1.7, 1.05), m.rug, 3.55, 0.006, 1.8);
  rug.rotation.x = -Math.PI / 2;
  rug.castShadow = false;
  return g;
}

// ── Appliances ──
// Every builder returns a group whose front faces +z. Worktop appliances stand on y = 0 around the origin;
// the oven's origin is on the floor in the plane of the cabinet fronts, the microwave's is under its middle.

function _oven(k) {
  const g = new THREE.Group();
  const { m } = k;
  k.span(g, m.dark, [-0.285, 0.285], [0.115, 0.86], [-0.5, -0.02], 0.004);
  k.span(g, m.steel, [-0.296, 0.296], [0.106, 0.866], [-0.03, 0.006], 0.01);
  // Control strip: four knobs around a clock.
  k.span(g, m.gloss, [-0.28, 0.28], [0.758, 0.852], [0, 0.018], 0.008);
  for (const x of [-0.225, -0.155, 0.155, 0.225]) k.add(g, k.tube(0.02, 0.017, 0.026, 0.005, 18), m.steel, x, 0.805, 0.016).rotation.x = Math.PI / 2;
  k.add(g, k.plain(0.12, 0.045), k.lit(g, 0xffffff, 1.5, { emissiveMap: k.digits('18:30', '#ffb26b') }), 0, 0.805, 0.0185);
  // Door: dark frame, a window onto the lit inside, a bar handle.
  k.span(g, m.gloss, [-0.28, 0.28], [0.125, 0.742], [0, 0.026], 0.01);
  const glowing = k.lit(g, 0xffffff, 1.35, { emissiveMap: k.tex.oven, color: 0x241812, roughness: 0.15, metalness: 0.3 });
  k.add(g, k.box(0.43, 0.36, 0.008, 0.02), glowing, 0, 0.4, 0.0245);
  k.bar(g, m.chrome, 0.013, [-0.235, 0.672, 0.066], [0.235, 0.672, 0.066]);
  for (const x of [-0.2, 0.2]) k.bar(g, m.chrome, 0.009, [x, 0.672, 0.02], [x, 0.672, 0.066]);
  k.halo(g, 0xff9a4a, 0.85, 0.42, 0, 0.4, 0.1);
  k.lamp(g, 0xff9548, 0.5, 0, 0.3, 0.42);
  return g;
}

function _hob(k) {
  const g = new THREE.Group();
  const { m } = k;
  k.span(g, m.gloss, [-0.285, 0.285], [0, 0.009], [-0.245, 0.245], 0.004);
  const ringMat = k.lit(g, 0xff5a3c, 2.6, { color: 0x3a3a42 });
  const flat = (geo, mat, x, z) => {
    const mesh = k.add(g, geo, mat, x, 0.0098, z);
    mesh.rotation.x = -Math.PI / 2;
    mesh.castShadow = false;
    return mesh;
  };
  for (const [x, z, r] of [[-0.14, -0.105, 0.078], [0.14, -0.105, 0.098], [-0.14, 0.115, 0.098], [0.14, 0.115, 0.078]]) {
    flat(k.track(new THREE.RingGeometry(r - 0.012, r, 40)), ringMat, x, z);
    flat(k.track(new THREE.RingGeometry(r * 0.42, r * 0.5, 32)), ringMat, x, z);
    // The soft pool of heat inside each ring only exists while the hob is on.
    const pool = k.track(new THREE.MeshBasicMaterial({ map: k.tex.glow, color: 0xff6a3a, blending: THREE.AdditiveBlending, transparent: true, depthWrite: false, opacity: 0 }));
    (g.userData.halos ||= []).push({ material: pool, max: 0.7 });
    flat(k.track(new THREE.CircleGeometry(r * 1.35, 32)), pool, x, z).userData.solidOnly = true;
  }
  const dot = k.track(new THREE.CircleGeometry(0.007, 12));
  const dotMat = k.lit(g, 0xffffff, 1.6);
  for (const x of [-0.06, -0.02, 0.02, 0.06]) flat(dot, dotMat, x, 0.222);
  return g;
}

function _microwave(k) {
  const g = new THREE.Group();
  const { m } = k;
  const w = 0.56;
  const h = 0.3;
  k.span(g, m.steel, [-w / 2, w / 2], [0, h], [-0.16, 0.14], 0.014);
  // Door with a dark window on the left, control strip with a lit clock on the right.
  k.span(g, m.gloss, [-w / 2 + 0.008, 0.125], [0.012, h - 0.012], [0.135, 0.152], 0.008);
  const windowMat = k.lit(g, 0xffd9a0, 0.16, { color: 0x2a2c33, roughness: 0.12, metalness: 0.4 });
  k.add(g, k.box(0.3, 0.19, 0.006, 0.02), windowMat, -0.085, h / 2, 0.152);
  k.bar(g, m.chrome, 0.009, [0.098, 0.05, 0.166], [0.098, h - 0.05, 0.166]);
  k.span(g, m.black, [0.135, w / 2 - 0.008], [0.012, h - 0.012], [0.135, 0.15], 0.008);
  k.add(g, k.plain(0.105, 0.045), k.lit(g, 0xffffff, 1.7, { emissiveMap: k.digits('12:00', '#8dffb0') }), 0.2035, h - 0.058, 0.1505);
  for (let i = 0; i < 6; i++) {
    k.span(g, m.charcoal, [0.158 + (i % 3) * 0.034, 0.182 + (i % 3) * 0.034], [0.148 + Math.floor(i / 3) * 0.034, 0.17 + Math.floor(i / 3) * 0.034], [0.148, 0.154], 0.003);
  }
  k.add(g, k.tube(0.03, 0.026, 0.02, 0.005, 20), m.steel, 0.2035, 0.075, 0.149).rotation.x = Math.PI / 2;
  return g;
}

function _airfryer(k) {
  const g = new THREE.Group();
  const { m } = k;
  // The tall rounded pod on a dark foot.
  k.add(g, k.box(0.3, 0.38, 0.31, 0.1), m.charcoal, 0, 0.19, 0);
  k.add(g, k.box(0.27, 0.05, 0.28, 0.02), m.black, 0, 0.03, 0);
  // Drawer front with its grip.
  k.span(g, m.gloss, [-0.122, 0.122], [0.045, 0.215], [0.125, 0.166], 0.03);
  k.span(g, m.black, [-0.05, 0.05], [0.105, 0.15], [0.15, 0.245], 0.016);
  k.span(g, m.chrome, [-0.05, 0.05], [0.117, 0.138], [0.238, 0.25], 0.005);
  k.span(g, m.chrome, [-0.128, 0.128], [0.222, 0.232], [0.11, 0.16], 0.004);
  // Round control on the upper front: a lit ring around a dial.
  const ring = k.add(g, k.track(new THREE.RingGeometry(0.036, 0.048, 36)), k.lit(g, 0xff8a6a, 2.2), 0, 0.292, 0.1552);
  ring.rotation.x = -0.12;
  ring.castShadow = false;
  const dial = k.add(g, k.tube(0.032, 0.028, 0.012, 0.004, 24), m.gloss, 0, 0.292, 0.146);
  dial.rotation.x = Math.PI / 2 - 0.12;
  return g;
}

function _blender(k) {
  const g = new THREE.Group();
  const { m } = k;
  // Motor base with a dial and a pilot light.
  k.add(g, k.box(0.19, 0.12, 0.19, 0.035), m.cream, 0, 0.06, 0);
  k.add(g, k.tube(0.03, 0.026, 0.022, 0.005, 20), m.steel, 0, 0.058, 0.088).rotation.x = Math.PI / 2;
  const pilot = k.add(g, k.track(new THREE.CircleGeometry(0.008, 12)), k.lit(g, 0xff8a6a, 2.5), 0.055, 0.085, 0.0955);
  pilot.castShadow = false;
  k.add(g, k.tube(0.07, 0.062, 0.032, 0.006, 24), m.black, 0, 0.12, 0);
  // Jug: glass walls around a berry smoothie, a lid and a handle.
  k.add(g, k.tube(0.05, 0.072, 0.17, 0.012, 24), m.smoothie, 0, 0.156, 0);
  k.add(g, k.turned([[0.056, 0], [0.09, 0.29], [0.084, 0.29], [0.05, 0.006]], 24), m.glass, 0, 0.15, 0).castShadow = true;
  k.add(g, k.tube(0.094, 0.094, 0.03, 0.01, 24), m.black, 0, 0.438, 0);
  k.add(g, k.tube(0.036, 0.03, 0.03, 0.008, 20), m.black, 0, 0.466, 0);
  const handle = k.add(g, k.track(new THREE.TorusGeometry(0.07, 0.013, 10, 20, Math.PI)), m.black, 0.078, 0.3, 0);
  handle.rotation.z = -Math.PI / 2;
  return g;
}

function _slowcooker(k) {
  const g = new THREE.Group();
  const { m } = k;
  // Everything round is stretched sideways: the oval crock is what tells it apart from the pressure cooker.
  const oval = (geo) => { geo.scale(1.36, 1, 1); return geo; };
  k.add(g, oval(k.tube(0.14, 0.16, 0.17, 0.02, 36)), m.enamel);
  k.add(g, oval(k.tube(0.142, 0.142, 0.02, 0.006, 36)), m.black);
  k.add(g, oval(k.tube(0.165, 0.165, 0.022, 0.009, 36)), m.cream, 0, 0.16, 0);
  // Glass lid with a steel rim and a knob.
  const dome = [[0.158, 0], [0.15, 0.022], [0.11, 0.05], [0.05, 0.066], [0, 0.07]];
  k.add(g, oval(k.turned(dome, 36)), m.glass, 0, 0.18, 0).castShadow = true;
  k.add(g, oval(k.tube(0.16, 0.16, 0.01, 0.004, 36)), m.steel, 0, 0.176, 0);
  k.add(g, k.tube(0.02, 0.03, 0.04, 0.008, 20), m.black, 0, 0.245, 0);
  for (const side of [-1, 1]) k.span(g, m.black, [side * 0.245 - 0.03, side * 0.245 + 0.03], [0.115, 0.145], [-0.05, 0.05], 0.012);
  // Control on the front: a dial and a pilot light.
  k.span(g, m.black, [-0.075, 0.075], [0.035, 0.105], [0.136, 0.158], 0.014);
  k.add(g, k.tube(0.024, 0.02, 0.018, 0.004, 20), m.cream, -0.025, 0.07, 0.156).rotation.x = Math.PI / 2;
  const pilot = k.add(g, k.track(new THREE.CircleGeometry(0.009, 12)), k.lit(g, 0xffb24a, 2.6), 0.04, 0.07, 0.1585);
  pilot.castShadow = false;
  return g;
}

function _pressurecooker(k) {
  const g = new THREE.Group();
  const { m } = k;
  k.add(g, k.tube(0.155, 0.155, 0.22, 0.012, 36), m.brushed);
  k.add(g, k.tube(0.158, 0.158, 0.035, 0.008, 36), m.black);
  // Locking lid: a wide collar with two lugs, a dome, a handle and the steam valve.
  k.add(g, k.tube(0.168, 0.168, 0.035, 0.01, 36), m.black, 0, 0.215, 0);
  k.add(g, k.turned([[0.16, 0], [0.13, 0.035], [0.07, 0.055], [0, 0.058]], 36), m.black, 0, 0.245, 0);
  for (const side of [-1, 1]) k.span(g, m.black, [side * 0.185 - 0.03, side * 0.185 + 0.03], [0.2, 0.235], [-0.045, 0.045], 0.012);
  k.span(g, m.charcoal, [-0.085, 0.085], [0.298, 0.33], [-0.028, 0.028], 0.014);
  k.add(g, k.tube(0.018, 0.014, 0.035, 0.005, 16), m.steel, 0.075, 0.285, -0.07);
  // Display panel on the front.
  k.span(g, m.gloss, [-0.095, 0.095], [0.035, 0.185], [0.135, 0.166], 0.014);
  k.add(g, k.plain(0.12, 0.048), k.lit(g, 0xffffff, 1.8, { emissiveMap: k.digits('0:25', '#ffb36b') }), 0, 0.145, 0.1665);
  for (let i = 0; i < 4; i++) k.add(g, k.tube(0.011, 0.011, 0.005, 0.002, 12), m.steel, -0.054 + i * 0.036, 0.075, 0.164).rotation.x = Math.PI / 2;
  return g;
}

function _deepfryer(k) {
  const g = new THREE.Group();
  const { m } = k;
  // Boxy steel body, deeper than wide, on a dark foot.
  k.span(g, m.black, [-0.15, 0.15], [0, 0.03], [-0.19, 0.19], 0.012);
  k.span(g, m.steel, [-0.158, 0.158], [0.022, 0.215], [-0.2, 0.2], 0.022);
  // Lid with a viewing window and a filter grille.
  k.span(g, m.black, [-0.162, 0.162], [0.205, 0.262], [-0.204, 0.204], 0.022);
  k.span(g, m.pane, [-0.095, 0.095], [0.258, 0.266], [-0.02, 0.15], 0.004);
  k.span(g, m.gloss, [-0.1, 0.1], [0.256, 0.264], [-0.025, 0.155], 0.004);
  for (let i = 0; i < 4; i++) k.span(g, m.charcoal, [-0.085, 0.085], [0.26, 0.268], [-0.165 + i * 0.03, -0.15 + i * 0.03], 0.003);
  // Basket handle sticking out at the front.
  k.span(g, m.black, [-0.035, 0.035], [0.17, 0.205], [0.19, 0.335], 0.014);
  k.span(g, m.chrome, [-0.022, 0.022], [0.176, 0.199], [0.19, 0.215], 0.006);
  // Front panel: thermostat dial and a pilot light.
  k.span(g, m.gloss, [-0.13, 0.13], [0.05, 0.14], [0.19, 0.206], 0.01);
  k.add(g, k.tube(0.027, 0.023, 0.02, 0.005, 20), m.steel, -0.055, 0.095, 0.204).rotation.x = Math.PI / 2;
  const pilot = k.add(g, k.track(new THREE.CircleGeometry(0.01, 12)), k.lit(g, 0xffb24a, 2.6), 0.06, 0.095, 0.2065);
  pilot.castShadow = false;
  return g;
}

// ── Scene ──

const THEMES = {
  dark: { wall: 0.2, slab: 0.09, ghost: 0.6, line: 0.1, sky: 0xb7abdc, ground: 0x47392f, hemi: 0.7, key: 0xffe0c0, sun: 1.9, lamp: 1, env: 0.5, exposure: 1.02, pane: 0.22 },
  light: { wall: 0.05, slab: 0.22, ghost: 0.5, line: 0.72, sky: 0xffffff, ground: 0xd6ccbf, hemi: 1.5, key: 0xfff2e0, sun: 2.5, lamp: 0.4, env: 0.9, exposure: 1.0, pane: 0.3 },
};

/** A tiny lit studio rendered into an environment map, so steel, chrome and glass have something to reflect. */
function _environment(renderer) {
  const scene = new THREE.Scene();
  const geo = new THREE.BoxGeometry(1, 1, 1);
  const mats = [];
  const panel = (color, strength, position, scale, side = THREE.FrontSide) => {
    const mat = new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(strength), side });
    mats.push(mat);
    const mesh = new THREE.Mesh(geo, mat);
    mesh.position.set(...position);
    mesh.scale.set(...scale);
    scene.add(mesh);
  };
  panel(0x4a4458, 1, [0, 0, 0], [30, 30, 30], THREE.BackSide);
  panel(0xfff0dc, 9, [0, 12, 2], [12, 0.5, 9]);
  panel(0xffd9b0, 5, [10, 3, 8], [0.5, 7, 9]);
  panel(0xbfd0ff, 4, [-9, 4, -8], [8, 6, 0.5]);
  panel(0x6a5a50, 1, [0, -12, 0], [26, 0.5, 26]);
  const pmrem = new THREE.PMREMGenerator(renderer);
  const target = pmrem.fromScene(scene, 0.04);
  pmrem.dispose();
  geo.dispose();
  for (const mat of mats) mat.dispose();
  return target;
}

/**
 * The outline of a ghost: every part is drawn once more inside out, pushed outwards along its normals by a fixed
 * number of screen pixels (lineSize = that width in clip units), so only a rim shows around the part.
 */
function _outlineMaterial(lineSize) {
  const material = new THREE.MeshBasicMaterial({ side: THREE.BackSide, transparent: true, opacity: 0.85, depthWrite: false });
  material.onBeforeCompile = (shader) => {
    shader.uniforms.cbkLine = lineSize;
    shader.vertexShader = `uniform vec2 cbkLine;\n${shader.vertexShader}`.replace('#include <project_vertex>', `#include <project_vertex>
      vec4 cbkTip = projectionMatrix * modelViewMatrix * vec4(normal, 0.0);
      vec2 cbkDir = (cbkTip.xy * gl_Position.w - gl_Position.xy * cbkTip.w) / cbkLine;
      float cbkLen = length(cbkDir);
      if (cbkLen > 0.0) gl_Position.xy += cbkDir / cbkLen * cbkLine * gl_Position.w;`);
  };
  return material;
}

/**
 * The translucent stand-in for an appliance the household does not own: same shapes, no colour, no shadow, a
 * drawn outline. Returns the group and its tinted materials, one per material of the real appliance.
 */
function _ghostOf(solid, ghostKit) {
  const group = new THREE.Group();
  const tones = new Map();
  solid.updateMatrixWorld(true);
  const toLocal = solid.matrixWorld.clone().invert();
  solid.traverse((part) => {
    if (!part.isMesh || part.userData.solidOnly) return;
    let tone = tones.get(part.material);
    if (!tone) {
      const { r, g, b } = part.material.color;
      tone = { material: ghostKit.tone(), level: Math.sqrt(0.2126 * r + 0.7152 * g + 0.0722 * b) };
      tones.set(part.material, tone);
    }
    // Three passes: the veil writes depth only, so the tinted pass shows just the nearest surface instead of
    // every overlapping part, and the outline survives only where it sticks out past the part it belongs to.
    for (const [material, order] of [[ghostKit.veil, 1], [tone.material, 2], [ghostKit.outline, 3]]) {
      const mesh = new THREE.Mesh(part.geometry, material);
      mesh.applyMatrix4(toLocal.clone().multiply(part.matrixWorld));
      mesh.renderOrder = order;
      group.add(mesh);
    }
  });
  return { group, tones: [...tones.values()] };
}

function _createScene(ui, state) {
  const { root, canvas } = ui;
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' });
  renderer.setClearColor(0x000000, 0);
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.shadowMap.enabled = true;
  // Shadows only change when an appliance does: turning the camera reuses the last shadow map.
  renderer.shadowMap.autoUpdate = false;

  const abort = new AbortController();
  const listen = (target, type, fn, extra = {}) => target.addEventListener(type, fn, { signal: abort.signal, ...extra });
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  const kit = _makeKit(_readTokens(root), Math.min(8, renderer.capabilities.getMaxAnisotropy()));
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(CAMERA.fov, 1, 2, 60);
  const envTarget = _environment(renderer);
  scene.environment = envTarget.texture;

  // ── Lights ──
  const lights = [];
  const hemi = new THREE.HemisphereLight(0xffffff, 0x444444, 1);
  const sun = new THREE.DirectionalLight(0xffffff, 1);
  sun.position.set(ROOM.w / 2 + 2.6, 6.2, ROOM.d / 2 + 3.6);
  sun.target.position.set(ROOM.w / 2, 0.6, ROOM.d / 2 - 0.3);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -3.8, right: 3.8, top: 3.4, bottom: -3.4, near: 1, far: 16 });
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.018;
  sun.shadow.radius = 5;
  const hood = new THREE.PointLight(0xffd2a0, 1, 2.2, 2);
  hood.position.set(1.65, 1.46, 0.3);
  lights.push({ light: hood, base: 0.35 });
  scene.add(hemi, sun, sun.target, hood);

  // ── Static world ──
  scene.add(_room(kit), _cabinets(kit), _wallUnits(kit), _tallUnit(kit), _fridge(kit), _decor(kit, lights));

  // ── Appliances ──
  // All ghosts share the depth-only veil and the outline; the tinted bodies are per appliance because they fade.
  const lineSize = { value: new THREE.Vector2(1, 1) };
  const ghostKit = {
    veil: kit.track(new THREE.MeshBasicMaterial({ colorWrite: false, transparent: true, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 })),
    outline: kit.track(_outlineMaterial(lineSize)),
    tone: () => kit.track(new THREE.MeshStandardMaterial({ roughness: 0.8, envMapIntensity: 0.35, transparent: true, opacity: GHOST_ALPHA, depthWrite: false })),
  };
  const records = new Map();
  for (const { id } of ui.items) {
    const def = APPLIANCES[id];
    if (!def) continue;
    const holder = new THREE.Group();
    holder.position.set(...def.at);
    holder.rotation.y = def.turn * DEG;
    const solid = def.build(kit);
    const lamps = solid.userData.lamps || [];
    holder.add(solid);
    scene.add(holder);
    const ghost = _ghostOf(solid, ghostKit);
    holder.add(ghost.group);
    // Lights stay with the holder so their number never changes: hiding one would recompile every material.
    for (const { light } of lamps) holder.add(light);

    const box = new THREE.Box3();
    holder.updateMatrixWorld(true);
    solid.traverse((part) => { if (part.isMesh && !part.userData.solidOnly) box.expandByObject(part); });
    const owned = state.selected.has(id);
    records.set(id, {
      id, def, holder, solid, ghost: ghost.group, tones: ghost.tones, lamps,
      lit: solid.userData.lit || [],
      halos: solid.userData.halos || [],
      box: box.expandByScalar(0.025),
      anchor: new THREE.Vector3(...def.at).add(new THREE.Vector3(...def.badge)),
      owned, mix: owned ? 1 : 0, hot: false, lift: 0, pulse: 0,
      x: 0, y: 0,
    });
  }

  // ── State ──
  let width = 0;
  let height = 0;
  let pixelRatio = 0;
  let compact = false;
  let inView = true;
  let frame = 0;
  let lastTime = 0;
  let themeStale = false;
  let shadowsStale = true;
  let destroyed = false;
  let hoverId = null;
  let focusId = null;
  let drag = null;
  let dragEndedAt = -Infinity;
  const orbit = { az: 0, vAz: 0, homing: false };

  function applyTheme() {
    const tokens = _readTokens(root);
    const theme = state.light ? THEMES.light : THEMES.dark;
    const srgb = (c) => new THREE.Color().setRGB(c[0], c[1], c[2], THREE.SRGBColorSpace);
    const { m } = kit;
    m.wall.color.copy(srgb(_mix(tokens.bg, tokens.fg, theme.wall)));
    m.slab.color.copy(srgb(_mix(tokens.bg, tokens.fg, theme.slab)));
    m.coral.color.copy(srgb(tokens.accent));
    m.brass.color.copy(srgb(_mix(tokens.gold, [0.45, 0.3, 0.1], 0.3)));
    m.pane.opacity = theme.pane;
    // A ghost is one tint, but each part keeps a hint of how light or dark it really is: lid, window and handle stay readable.
    const tint = _mix(tokens.bg, tokens.fg, theme.ghost);
    for (const rec of records.values()) {
      for (const tone of rec.tones) tone.material.color.copy(srgb(tint.map((v) => Math.min(1, v * (0.62 + 0.62 * tone.level)))));
    }
    ghostKit.outline.color.copy(srgb(_mix(tokens.bg, tokens.fg, theme.line)));
    hemi.color.set(theme.sky);
    hemi.groundColor.set(theme.ground);
    hemi.intensity = theme.hemi;
    sun.color.set(theme.key);
    sun.intensity = theme.sun;
    for (const entry of lights) entry.light.intensity = entry.base * theme.lamp;
    scene.environmentIntensity = theme.env;
    renderer.toneMappingExposure = theme.exposure;
    themeStale = false;
  }

  // ── Appliance state ──

  /** Puts one appliance in the pose its animation values describe. */
  function pose(rec) {
    const t = rec.owned ? rec.mix : 1 - rec.mix;
    rec.solid.visible = rec.owned;
    rec.ghost.visible = !rec.owned;
    const glow = rec.owned ? _easeOut(t) : 0;
    if (rec.owned) {
      rec.solid.scale.setScalar(0.82 + 0.18 * _easeOutBack(t));
    } else {
      // The ghost starts almost solid and thins out: the appliance "fades away" instead of blinking off.
      const fade = 1 - _easeOut(t);
      for (const tone of rec.tones) tone.material.opacity = GHOST_ALPHA + (0.92 - GHOST_ALPHA) * fade;
    }
    for (const { material, max } of rec.lit) material.emissiveIntensity = max * glow;
    for (const { material, max } of rec.halos) material.opacity = max * glow;
    for (const { light, max } of rec.lamps) light.intensity = max * glow;
    const lift = _easeInOut(rec.lift);
    const [nx, ny, nz] = rec.def.nudge;
    rec.holder.position.set(rec.def.at[0] + nx * lift, rec.def.at[1] + ny * lift, rec.def.at[2] + nz * lift);
    rec.holder.scale.setScalar(1 + 0.03 * lift + 0.05 * Math.sin(Math.PI * rec.pulse));
  }

  /** Advances all animations by dt seconds; true while something is still moving. */
  function step(dt) {
    let moving = false;
    const still = calm.matches;
    for (const rec of records.values()) {
      const target = rec.owned ? 1 : 0;
      const hot = rec.hot ? 1 : 0;
      if (rec.mix !== target || rec.lift !== hot || rec.pulse > 0) shadowsStale = true;
      if (still) {
        rec.mix = target;
        rec.lift = hot;
        rec.pulse = 0;
      } else {
        rec.mix = _approach(rec.mix, target, dt / (TOGGLE_MS / 1000));
        rec.lift = _approach(rec.lift, hot, dt / (HOVER_MS / 1000));
        rec.pulse = Math.max(0, rec.pulse - dt / 0.24);
      }
      if (rec.mix !== target || rec.lift !== hot || rec.pulse > 0) moving = true;
      pose(rec);
    }
    if (orbit.homing) {
      if (still) {
        orbit.az = orbit.vAz = 0;
      } else {
        // A critically damped spring: whatever speed the drag left behind carries on briefly, then the view settles
        // at home. Integrated in small steps, so that a slow frame cannot swallow the momentum.
        const stiffness = 5;
        const limit = CAMERA.azRange + CAMERA.azSoft;
        for (let left = dt; left > 1e-6; left -= 1 / 120) {
          const h = Math.min(left, 1 / 120);
          orbit.vAz += (-stiffness * stiffness * orbit.az - 2 * stiffness * orbit.vAz) * h;
          orbit.az += orbit.vAz * h;
          // However hard the room was flung, the camera stops short of the walls.
          if (Math.abs(orbit.az) > limit) {
            orbit.az = Math.sign(orbit.az) * limit;
            orbit.vAz = 0;
          }
        }
      }
      if (Math.abs(orbit.az) < 0.05 && Math.abs(orbit.vAz) < 0.5) {
        orbit.az = orbit.vAz = 0;
        orbit.homing = false;
      } else {
        moving = true;
      }
    }
    return moving;
  }

  // ── Camera ──

  // What must stay in the picture: the floor slab and the tops of both walls.
  const fitPoints = [];
  for (const x of [-ROOM.wall, ROOM.w]) for (const z of [-ROOM.wall, ROOM.d]) for (const y of [-ROOM.slab, 0]) fitPoints.push(new THREE.Vector3(x, y, z));
  for (const [x, z] of [[-ROOM.wall, -ROOM.wall], [ROOM.w, -ROOM.wall], [ROOM.w, 0], [-ROOM.wall, ROOM.d], [0, ROOM.d]]) fitPoints.push(new THREE.Vector3(x, ROOM.h, z));
  const back = new THREE.Vector3();
  const right = new THREE.Vector3();
  const upward = new THREE.Vector3();
  const basis = new THREE.Matrix4();

  /** Places the camera for the current orbit so the whole room exactly fills the host, whatever its shape. */
  function aimCamera() {
    const aspect = width / height;
    // Wide hosts look a little flatter and narrow ones a little steeper, which keeps the room filling the frame.
    const el = _clamp(CAMERA.el + (1.6 - aspect) * 12, 22, 31) * DEG;
    const az = (CAMERA.az + orbit.az) * DEG;
    back.set(Math.sin(az) * Math.cos(el), Math.sin(el), Math.cos(az) * Math.cos(el));
    right.set(Math.cos(az), 0, -Math.sin(az));
    upward.crossVectors(back, right);
    const pad = Math.max(6, Math.min(width, height) * 0.02);
    const ty = Math.tan((CAMERA.fov * DEG) / 2);
    const tx = ty * aspect * (1 - (2 * pad) / width);
    const tyPadded = ty * (1 - (2 * pad) / height);
    // For every point, the furthest-forward camera depth that still keeps it inside each edge of the frame.
    let leftEdge = Infinity;
    let rightEdge = Infinity;
    let bottomEdge = Infinity;
    let topEdge = Infinity;
    for (const p of fitPoints) {
      const a = p.dot(right);
      const b = p.dot(upward);
      const c = -p.dot(back);
      rightEdge = Math.min(rightEdge, c - a / tx);
      leftEdge = Math.min(leftEdge, c + a / tx);
      topEdge = Math.min(topEdge, c - b / tyPadded);
      bottomEdge = Math.min(bottomEdge, c + b / tyPadded);
    }
    const depth = Math.min((leftEdge + rightEdge) / 2, (bottomEdge + topEdge) / 2);
    camera.position.copy(right).multiplyScalar(((leftEdge - rightEdge) * tx) / 2)
      .addScaledVector(upward, ((bottomEdge - topEdge) * tyPadded) / 2)
      .addScaledVector(back, -depth);
    camera.quaternion.setFromRotationMatrix(basis.makeBasis(right, upward, back));
    camera.aspect = aspect;
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
  }

  /** Moves every badge over its appliance, nudging apart any two that would touch. */
  const projected = new THREE.Vector3();
  function placeBadges() {
    const recs = [...records.values()];
    const reach = (compact ? DOT_COMPACT_PX : DOT_PX) / 2 + 3;
    for (const rec of recs) {
      projected.copy(rec.anchor).project(camera);
      rec.x = (projected.x * 0.5 + 0.5) * width;
      rec.y = (-projected.y * 0.5 + 0.5) * height - rec.def.rise * reach;
    }
    const apart = HIT_PX + 1;
    for (let pass = 0; pass < 4; pass++) {
      for (let i = 0; i < recs.length; i++) {
        for (let j = i + 1; j < recs.length; j++) {
          const a = recs[i];
          const b = recs[j];
          const dx = b.x - a.x || 0.01;
          const dy = b.y - a.y;
          const dist = Math.hypot(dx, dy);
          if (dist >= apart) continue;
          const push = (apart - dist) / 2 / dist;
          a.x -= dx * push;
          a.y -= dy * push;
          b.x += dx * push;
          b.y += dy * push;
        }
      }
    }
    for (const rec of recs) {
      const half = HIT_PX / 2;
      // A badge that sits on its appliance (rise 0) gets its label underneath, where it hides less of it.
      ui.place(rec.id, _clamp(rec.x, half, width - half), _clamp(rec.y, half, height - half), width, rec.def.rise === 0);
    }
  }

  // ── Render loop: frames are only requested while something changes ──

  const live = () => !destroyed && width > 0 && height > 0 && inView && !document.hidden;

  function invalidate() {
    if (!frame && live()) frame = requestAnimationFrame(tick);
  }

  function tick(now) {
    frame = 0;
    if (!live()) return;
    // Real elapsed time, so that animations take as long on a slow device as on a fast one; capped for the frame after a pause.
    const dt = lastTime ? Math.min(0.25, (now - lastTime) / 1000) : 1 / 60;
    if (themeStale) applyTheme();
    const moving = step(dt);
    aimCamera();
    renderer.shadowMap.needsUpdate = shadowsStale;
    shadowsStale = false;
    renderer.render(scene, camera);
    placeBadges();
    root.classList.remove('cbk-wait');
    root.classList.add('cbk-ready');
    lastTime = moving ? now : 0;
    if (moving) invalidate();
  }

  function resize() {
    const w = root.clientWidth;
    const h = root.clientHeight;
    const ratio = Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO);
    if (w === width && h === height && ratio === pixelRatio) return;
    width = w;
    height = h;
    pixelRatio = ratio;
    if (!w || !h) return;
    renderer.setPixelRatio(ratio);
    renderer.setSize(w, h, false);
    lineSize.value.set((2 * OUTLINE_PX) / w, (2 * OUTLINE_PX) / h);
    compact = w < COMPACT_BELOW_PX;
    root.classList.toggle('cbk-compact', compact);
    invalidate();
  }

  // ── Interaction ──

  const pointer = new THREE.Vector2();
  const raycaster = new THREE.Raycaster();
  const hitPoint = new THREE.Vector3();

  /** The appliance under a pointer event on the canvas, or null. */
  function pick(event) {
    const rect = root.getBoundingClientRect();
    pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    let best = null;
    let bestDist = Infinity;
    for (const rec of records.values()) {
      if (!raycaster.ray.intersectBox(rec.box, hitPoint)) continue;
      const dist = hitPoint.distanceTo(raycaster.ray.origin);
      if (dist < bestDist) {
        bestDist = dist;
        best = rec.id;
      }
    }
    return best;
  }

  function refreshHot() {
    for (const rec of records.values()) {
      const hot = rec.id === hoverId || rec.id === focusId;
      if (hot !== rec.hot) {
        rec.hot = hot;
        ui.setHot(rec.id, hot);
      }
    }
    root.classList.toggle('cbk-point', !!hoverId && !drag?.active);
    invalidate();
  }

  function toggle(id) {
    const rec = records.get(id);
    if (!rec) return;
    // A small bounce acknowledges the click; the picture itself waits for the page to call update().
    if (!calm.matches) rec.pulse = 1;
    invalidate();
    state.onToggle(id);
  }

  listen(root, 'pointerdown', (event) => {
    if (!event.isPrimary || event.button !== 0) return;
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, az: orbit.az, active: false, lastT: event.timeStamp };
  });

  const endDrag = (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    if (drag.active) {
      // The click that follows a drag must not toggle whatever happened to be under the pointer.
      if (event.type === 'pointerup') dragEndedAt = event.timeStamp;
      // Holding still before letting go means "leave it here": no momentum then.
      if (event.timeStamp - drag.lastT > 120) orbit.vAz = 0;
      orbit.homing = true;
      root.classList.remove('cbk-dragging');
      invalidate();
    }
    drag = null;
  };
  // On the window, because a press that starts here may be released anywhere on the page.
  listen(window, 'pointerup', endDrag);
  listen(window, 'pointercancel', endDrag);

  listen(root, 'pointermove', (event) => {
    // A release outside the window never arrives at all: a move without a pressed button means the drag is over.
    if (event.buttons === 0) endDrag(event);
    if (drag && event.pointerId === drag.id) {
      const dx = event.clientX - drag.x;
      const dy = event.clientY - drag.y;
      if (!drag.active) {
        // Only a clearly horizontal drag turns the room, so a vertical swipe still scrolls the page.
        if (Math.abs(dx) <= DRAG_START_PX || Math.abs(dx) <= Math.abs(dy) * 1.2) return;
        drag.active = true;
        orbit.homing = false;
        root.setPointerCapture(drag.id);
        root.classList.add('cbk-dragging');
        hoverId = null;
        refreshHot();
      }
      // Past the range the view follows less and less: a rubber band instead of a wall.
      const raw = drag.az - dx * CAMERA.perPx;
      const over = Math.abs(raw) - CAMERA.azRange;
      const next = over > 0 ? Math.sign(raw) * (CAMERA.azRange + CAMERA.azSoft * (1 - Math.exp(-over / CAMERA.azSoft))) : raw;
      const dt = Math.max(1, event.timeStamp - drag.lastT) / 1000;
      orbit.vAz = _clamp((next - orbit.az) / dt, -180, 180);
      orbit.az = next;
      drag.lastT = event.timeStamp;
      invalidate();
      return;
    }
    if (event.pointerType === 'touch') return;
    const badge = event.target.closest('.cbk-badge');
    const id = badge ? badge.dataset.id : event.target === canvas ? pick(event) : null;
    if (id !== hoverId) {
      hoverId = id;
      refreshHot();
    }
  });

  listen(root, 'pointerleave', () => {
    if (hoverId) {
      hoverId = null;
      refreshHot();
    }
  });

  listen(root, 'click', (event) => {
    if (event.timeStamp - dragEndedAt < 80) {
      event.stopPropagation();
      event.preventDefault();
      return;
    }
    const badge = event.target.closest('.cbk-badge');
    const id = badge ? badge.dataset.id : event.target === canvas ? pick(event) : null;
    if (id) toggle(id);
  }, { capture: true });

  const onFocus = () => {
    const active = document.activeElement;
    const id = active && ui.layer.contains(active) && active.matches(':focus-visible') ? active.dataset.id : null;
    if (id !== focusId) {
      focusId = id;
      refreshHot();
    }
  };
  listen(ui.layer, 'focusin', onFocus);
  listen(ui.layer, 'focusout', () => requestAnimationFrame(onFocus));

  // ── Lifecycle ──

  const resizeObserver = new ResizeObserver(resize);
  resizeObserver.observe(root);
  const viewObserver = new IntersectionObserver((entries) => {
    inView = entries[entries.length - 1].isIntersecting;
    if (inView) invalidate();
  });
  viewObserver.observe(root);
  // Zooming the page changes the pixel ratio without resizing the host.
  listen(window, 'resize', resize);
  listen(document, 'visibilitychange', invalidate);
  listen(canvas, 'webglcontextlost', (event) => event.preventDefault());
  listen(canvas, 'webglcontextrestored', () => {
    shadowsStale = true;
    invalidate();
  });
  listen(calm, 'change', invalidate);

  applyTheme();
  for (const rec of records.values()) pose(rec);
  resize();

  return {
    /** Shows what the page says: which appliances are owned and which palette to use. */
    sync(changed) {
      if (changed.selected) {
        for (const rec of records.values()) rec.owned = state.selected.has(rec.id);
      }
      if (changed.light) {
        applyTheme();
        // The page may flip its theme class right after this call: read the tokens once more on the next frame.
        themeStale = true;
      }
      invalidate();
    },
    destroy() {
      destroyed = true;
      abort.abort();
      cancelAnimationFrame(frame);
      resizeObserver.disconnect();
      viewObserver.disconnect();
      kit.dispose();
      envTarget.dispose();
      renderer.dispose();
      // Browsers cap the number of live WebGL contexts: give this one back now instead of waiting for the garbage collector.
      renderer.forceContextLoss();
    },
  };
}

// ── DOM layer: the real buttons ──

function _buildDom(host, items) {
  const root = document.createElement('div');
  root.className = 'cbk-root cbk-wait';
  root.setAttribute('role', 'group');
  root.setAttribute('aria-label', 'Kitchen appliances');
  const canvas = document.createElement('canvas');
  canvas.className = 'cbk-canvas';
  canvas.setAttribute('aria-hidden', 'true');
  const layer = document.createElement('div');
  layer.className = 'cbk-layer';
  const spin = document.createElement('div');
  spin.className = 'cbk-spin';
  spin.setAttribute('aria-hidden', 'true');

  const buttons = new Map();
  for (const { id, label } of items) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'cbk-badge';
    btn.dataset.id = id;
    btn.innerHTML = `<span class="cbk-dot">${ICON_CHECK}${ICON_PLUS}</span><span class="cbk-chip"></span>`;
    const chip = btn.lastElementChild;
    chip.textContent = label;
    layer.appendChild(btn);
    buttons.set(id, { btn, chip, label, chipWidth: 0, transform: '', shift: '' });
  }
  root.append(canvas, layer, spin);
  host.replaceChildren(root);
  _retainStyle();

  return {
    root, canvas, layer, items,
    setOwned(selected) {
      for (const [id, { btn, label }] of buttons) {
        const owned = selected.has(id);
        btn.setAttribute('aria-pressed', String(owned));
        btn.setAttribute('aria-label', `${label}: ${owned ? 'in your kitchen' : 'not in your kitchen'}`);
      }
    },
    setLight(light) {
      root.classList.toggle('cbk-light', light);
    },
    setHot(id, hot) {
      buttons.get(id).btn.classList.toggle('cbk-hot', hot);
    },
    /** Moves a badge to canvas pixel (x, y) and keeps its label chip inside the host. */
    place(id, x, y, width, below) {
      const entry = buttons.get(id);
      const transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`;
      if (transform !== entry.transform) {
        entry.transform = transform;
        entry.btn.style.transform = transform;
      }
      entry.chipWidth ||= entry.chip.offsetWidth;
      const half = entry.chipWidth / 2 + 4;
      const shift = `${(_clamp(x, half, Math.max(half, width - half)) - x).toFixed(1)}px`;
      if (shift !== entry.shift) {
        entry.shift = shift;
        entry.btn.style.setProperty('--cbk-shift', shift);
      }
      // The chip sits on the far side of the badge from its appliance, and flips when it would leave the host.
      entry.btn.classList.toggle('cbk-below', below || y < 48);
    },
    /** Without WebGL the same buttons become a plain list of toggles. */
    showList() {
      root.classList.remove('cbk-wait');
      root.classList.add('cbk-list');
      canvas.remove();
      const note = document.createElement('p');
      note.className = 'cbk-note';
      note.textContent = 'The 3D kitchen is not available here — tick your appliances in this list.';
      root.appendChild(note);
    },
    destroy() {
      host.replaceChildren();
      _releaseStyle();
    },
  };
}

// ── Public interface ──

/**
 * Mounts the kitchen into `host` (an empty block element sized by the page).
 *
 * options: { appliances: [{ id, label }], selected: [id], light: boolean, onToggle: (id) => void }
 * returns: { update({ selected, light }), destroy() }
 */
export function mountKitchen(host, options) {
  try {
    return _mount(host, options || {});
  } catch (err) {
    console.error('kitchen: could not mount', err);
    return { update() {}, destroy() {} };
  }
}

function _mount(host, options) {
  const list = Array.isArray(options.appliances) ? options.appliances : [];
  const items = list.filter((item) => item && typeof item.id === 'string').map((item) => ({ id: item.id, label: String(item.label ?? item.id) }));
  const state = {
    selected: new Set(Array.isArray(options.selected) ? options.selected : []),
    light: !!options.light,
    onToggle: typeof options.onToggle === 'function' ? options.onToggle : () => {},
  };
  const ui = _buildDom(host, items);
  ui.setOwned(state.selected);
  ui.setLight(state.light);

  let scene = null;
  let destroyed = false;
  let listAbort = null;

  const showList = () => {
    ui.showList();
    listAbort = new AbortController();
    ui.layer.addEventListener('click', (event) => {
      const badge = event.target.closest('.cbk-badge');
      if (badge) state.onToggle(badge.dataset.id);
    }, { signal: listAbort.signal });
  };

  if (_hasWebGL()) {
    import(THREE_URL).then((mod) => {
      if (destroyed) return;
      THREE = mod;
      scene = _createScene(ui, state);
    }).catch((err) => {
      if (destroyed) return;
      console.warn('kitchen: falling back to the list', err);
      showList();
    });
  } else {
    showList();
  }

  return {
    update(next) {
      if (destroyed || !next) return;
      const changed = { selected: Array.isArray(next.selected), light: typeof next.light === 'boolean' };
      if (changed.selected) {
        state.selected = new Set(next.selected);
        ui.setOwned(state.selected);
      }
      if (changed.light) {
        state.light = next.light;
        ui.setLight(state.light);
      }
      if (scene) scene.sync(changed);
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      if (scene) scene.destroy();
      if (listAbort) listAbort.abort();
      ui.destroy();
    },
  };
}
