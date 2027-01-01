export const WEEKDAYS_SHORT = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
export const MON_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const S = 'width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"';
export const ICONS = {
  sun: `<svg ${S}><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>`,
  moon: `<svg ${S}><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>`,
  check: `<svg ${S.replace('stroke-width="2"', 'stroke-width="2.6"')}><polyline points="20 6 9 17 4 12"/></svg>`,
  plus: `<svg ${S}><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>`,
  minus: `<svg ${S}><line x1="5" y1="12" x2="19" y2="12"/></svg>`,
  alert: `<svg ${S}><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="12"/><line x1="12" y1="16" x2="12.01" y2="16"/></svg>`,
  clock: `<svg ${S}><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>`,
  calendar: `<svg ${S}><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>`,
  users: `<svg ${S}><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`,
  shield: `<svg ${S}><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>`,
  sliders: `<svg ${S}><line x1="4" y1="6" x2="11" y2="6"/><line x1="15" y1="6" x2="20" y2="6"/><line x1="4" y1="12" x2="7" y2="12"/><line x1="11" y1="12" x2="20" y2="12"/><line x1="4" y1="18" x2="13" y2="18"/><line x1="17" y1="18" x2="20" y2="18"/><circle cx="13" cy="6" r="2"/><circle cx="9" cy="12" r="2"/><circle cx="15" cy="18" r="2"/></svg>`,
  chef: `<svg ${S}><path d="M17 21a1 1 0 0 0 1-1v-5.35c0-.46.32-.84.73-1.04a4 4 0 0 0-2.14-7.59 5 5 0 0 0-9.18 0 4 4 0 0 0-2.14 7.59c.41.2.73.58.73 1.04V20a1 1 0 0 0 1 1Z"/><path d="M6 17h12"/></svg>`,
  pot: `<svg ${S}><path d="M4 11h16v6a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3z"/><path d="M2 11h20"/><path d="M9 7h6"/><path d="M12 7V5"/><path d="M8 15h.01"/></svg>`,
  utensils: `<svg ${S}><path d="M3 2v7c0 1.1.9 2 2 2h4a2 2 0 0 0 2-2V2"/><path d="M7 2v20"/><path d="M21 15V2a5 5 0 0 0-5 5v6c0 1.1.9 2 2 2h3zm0 0v7"/></svg>`,
  leaf: `<svg ${S}><path d="M11 20A7 7 0 0 1 9.8 6.1C15.5 5 17 4.48 19 2c1 2 2 4.18 2 8 0 5.5-4.78 10-10 10Z"/><path d="M2 21c0-3 1.85-5.36 5.08-6C9.5 14.52 12 13 13 12"/></svg>`,
  sparkle: `<svg ${S}><path d="M12 3l1.9 5.6a2 2 0 0 0 1.5 1.5L21 12l-5.6 1.9a2 2 0 0 0-1.5 1.5L12 21l-1.9-5.6a2 2 0 0 0-1.5-1.5L3 12l5.6-1.9a2 2 0 0 0 1.5-1.5z"/><path d="M19 3v4"/><path d="M21 5h-4"/></svg>`,
  copy: `<svg ${S}><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>`,
  swap: `<svg ${S}><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>`,
  book: `<svg ${S}><path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z"/><path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/></svg>`,
  external: `<svg ${S}><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>`,
  video: `<svg ${S}><polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>`,
  pointer: `<svg ${S}><path d="M3 3l7.07 16.97 2.51-7.39 7.39-2.51L3 3z"/><path d="M13 13l6 6"/></svg>`,

  // Appliances
  oven: `<svg ${S}><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 8h18"/><rect x="7" y="12" width="10" height="5" rx="1"/><path d="M7 5.5h.01"/><path d="M11 5.5h.01"/></svg>`,
  hob: `<svg ${S}><path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z"/></svg>`,
  microwave: `<svg ${S}><rect x="2" y="4" width="20" height="15" rx="2"/><rect x="6" y="8" width="8" height="7" rx="1"/><path d="M18 8v7"/><path d="M6 19v2"/><path d="M18 19v2"/></svg>`,
  airfryer: `<svg ${S}><path d="M6 21h12a1 1 0 0 0 1-1V8a5 5 0 0 0-5-5h-4a5 5 0 0 0-5 5v12a1 1 0 0 0 1 1z"/><path d="M5 12h14"/><path d="M10 16.5h4"/><path d="M10 7.5h4"/></svg>`,
  blender: `<svg ${S}><path d="M7 3h10l-1.5 11h-7z"/><path d="M17 5h2v4h-2.5"/><path d="M8 14h8l1 7H7z"/><path d="M12 17.5h.01"/></svg>`,
  slowcooker: `<svg ${S}><path d="M4 10h16v7a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3z"/><path d="M5 10a7 4 0 0 1 14 0"/><path d="M12 6V4.5"/><path d="M2 13h2"/><path d="M20 13h2"/><path d="M12 15.5h.01"/></svg>`,
  pressurecooker: `<svg ${S}><path d="M5 11h14v6a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3z"/><path d="M3 11h18"/><path d="M7 11V9a2 2 0 0 1 2-2h6a2 2 0 0 1 2 2v2"/><path d="M12 7V4"/><path d="M10 4h4"/><path d="M19 14h3"/></svg>`,
  deepfryer: `<svg ${S}><rect x="4" y="9" width="16" height="11" rx="2"/><path d="M8 9V6h8v3"/><path d="M16 7h5"/><path d="M8 14c1.3-1 2.7 1 4 0s2.7 1 4 0"/></svg>`,

  // Meats
  chicken: `<svg ${S}><path d="M15.4 15.63a7.875 6 135 1 1 6.23-6.23 4.5 3.43 135 0 0-6.23 6.23"/><path d="m8.29 12.71-2.6 2.6a2.5 2.5 0 1 0-1.65 4.65A2.5 2.5 0 1 0 8.7 18.3l2.59-2.59"/></svg>`,
  beef: `<svg ${S}><circle cx="12.5" cy="8.5" r="2.5"/><path d="M12.5 2a6.5 6.5 0 0 0-6.22 4.6c-1.1 3.13-.78 3.9-3.18 6.08A3 3 0 0 0 5 18c4 0 8.4-1.8 11.4-4.3A6.5 6.5 0 0 0 12.5 2Z"/><path d="m18.5 6 2.19 4.5a6.48 6.48 0 0 1 .31 2 6.49 6.49 0 0 1-2.6 5.2C15.4 20.2 11 22 7 22a3 3 0 0 1-2.68-1.66L2.4 16.5"/></svg>`,
  pork: `<svg ${S}><path d="M13.144 21.144A7.274 10.445 45 1 0 2.856 10.856"/><path d="M13.144 21.144A7.274 4.365 45 0 0 2.856 10.856a7.274 4.365 45 0 0 10.288 10.288"/><path d="M16.565 10.435 18.6 8.4a2.501 2.501 0 1 0 1.65-4.65 2.5 2.5 0 1 0-4.66 1.66l-2.024 2.025"/><path d="m8.5 16.5-1-1"/></svg>`,
  lamb: `<svg ${S}><path d="M7.5 10a3 3 0 0 1 1.8-5.2 3.2 3.2 0 0 1 5.4 0A3 3 0 0 1 16.5 10"/><path d="M7.5 10v4a4.5 4.5 0 0 0 9 0v-4"/><path d="M7.5 10.5 4.5 12"/><path d="m16.5 10.5 3 1.5"/><path d="M10 13.5h.01"/><path d="M14 13.5h.01"/></svg>`,
  fish: `<svg ${S}><path d="M6.5 12c.94-3.46 4.94-6 8.5-6 3.56 0 6.06 2.54 7 6-.94 3.47-3.44 6-7 6s-7.56-2.53-8.5-6Z"/><path d="M18 12v.5"/><path d="M16 17.93a9.77 9.77 0 0 1 0-11.86"/><path d="M7 10.67C7 8 5.58 5.97 2.73 5.5c-1 1.5-1 5 .23 6.5-1.24 1.5-1.24 5-.23 6.5C5.58 18.03 7 16 7 13.33"/></svg>`,
  shellfish: `<svg ${S}><path d="M11 12h.01"/><path d="M13 22c.5-.5 1.12-1 2.5-1-1.38 0-2-.5-2.5-1"/><path d="M14 2a3.28 3.28 0 0 1-3.227 1.798l-6.17-.561A2.387 2.387 0 1 0 4.387 8H15.5a1 1 0 0 1 0 13 1 1 0 0 0 0-5H12a7 7 0 0 1-7-7V8"/><path d="M14 8a8.5 8.5 0 0 1 0 8"/><path d="M16 16c2 0 4.5-4 4-6"/></svg>`,

  // The same drawing at another size, e.g. ICONS.at('utensils', 28, 1.5).
  at: (name, px, stroke = 2) => (ICONS[name] || '').replace('width="14" height="14"', `width="${px}" height="${px}"`).replace(/stroke-width="[\d.]+"/, `stroke-width="${stroke}"`),
  big: (name) => ICONS.at(name, 28, 1.5),
};

export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// A link target from the API is only used when it is a plain web address.
export function safeUrl(url) {
  const u = String(url == null ? '' : url).trim();
  return /^https?:\/\//i.test(u) ? u : '';
}

// A one-line error as a sentence: capitalised, ending in a full stop. A host
// name or an address at the start ("www.example.com did not answer") is left
// as it is written.
export function sentence(s) {
  s = String(s || '').trim();
  if (!s) return '';
  if (/^[a-z]+(\s|$)/.test(s)) s = s[0].toUpperCase() + s.slice(1);
  return /[.!?…]$/.test(s) ? s : s + '.';
}

export function plural(n, one, many) { return `${n} ${n === 1 ? one : many}`; }

// ── Money ──

function _num(n) { return typeof n === 'number' && Number.isFinite(n); }

// "€58.10": a price as it is paid.
export function fmtEuro(n) { return _num(n) ? `€${n.toFixed(2)}` : ''; }

// "€75" or "€72.50": an amount somebody typed, without needless cents.
export function fmtEuroShort(n) {
  if (!_num(n)) return '';
  return Number.isInteger(n) ? `€${n}` : `€${n.toFixed(2)}`;
}

// "€12": an estimate, where cents would suggest a precision that is not there.
export function fmtEuroRound(n) { return _num(n) ? `€${Math.round(n)}` : ''; }

// ── Dates ──

// `YYYY-MM-DD` -> local Date at midnight.
export function dateOf(ymd) { return new Date(ymd + 'T00:00:00'); }

// "Fri 12 Dec" for a YYYY-MM-DD day.
export function fmtDayShort(ymd) {
  const d = dateOf(ymd);
  if (isNaN(d)) return '';
  return `${WEEKDAYS_SHORT[d.getDay()]} ${d.getDate()} ${MON_SHORT[d.getMonth()]}`;
}

// "Thu 10 Dec, 21:50" for an ISO UTC timestamp, in this browser's time zone.
export function fmtStamp(iso) {
  const d = iso ? new Date(iso) : new Date(NaN);
  if (isNaN(d)) return '';
  const hm = `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
  return `${WEEKDAYS_SHORT[d.getDay()]} ${d.getDate()} ${MON_SHORT[d.getMonth()]}, ${hm}`;
}

// "today" / "yesterday" / "3 days ago" for an ISO UTC timestamp.
export function fmtDaysAgo(iso) {
  const then = iso ? new Date(iso) : new Date(NaN);
  if (isNaN(then)) return '';
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = new Date(then); day.setHours(0, 0, 0, 0);
  const days = Math.round((today - day) / 86400000);
  if (days <= 0) return 'today';
  if (days === 1) return 'yesterday';
  if (days < 14) return `${days} days ago`;
  if (days < 60) return `${Math.round(days / 7)} weeks ago`;
  return `${Math.round(days / 30)} months ago`;
}

// "1:12" since an ISO UTC timestamp; never negative when the clocks disagree.
export function fmtElapsed(iso, nowMs = Date.now()) {
  const then = iso ? new Date(iso).getTime() : NaN;
  if (isNaN(then)) return '';
  const s = Math.max(0, Math.floor((nowMs - then) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}
