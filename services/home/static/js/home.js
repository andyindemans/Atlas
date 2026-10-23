/**
 * Atlas home — sidebar of services on the left, the selected service framed
 * in the viewport on the right. Each service gets its own iframe the first
 * time it is opened and keeps it afterwards, so switching back does not lose
 * whatever you were doing there.
 */
(function () {
  'use strict';

  const BASE = window.HOME_BASE || '';
  const SERVICES = Array.isArray(window.HOME_SERVICES) ? window.HOME_SERVICES : [];
  const STATUS_POLL_MS = 30000;
  const CLOCK_TICK_MS = 10000;

  const ICONS = {
    overview: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>',
    planner: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 9h18M9 9v12M15 9v12"/></svg>',
    calendar: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
    tasks: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>',
    documents: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>',
    budgets: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="6" width="20" height="13" rx="2"/><path d="M16 6V4a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v2"/><circle cx="16.5" cy="12.5" r="1.5"/></svg>',
    search: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/></svg>',
    default: '<svg viewBox="0 0 24 24" fill="currentColor"><rect x="8" y="8" width="8" height="8" rx="1"/></svg>',
  };

  const nav = document.getElementById('services');
  const viewport = document.getElementById('viewport');
  const loading = document.getElementById('viewport-loading');
  const offline = document.getElementById('viewport-offline');
  const offlineTitle = document.getElementById('offline-title');
  const offlineMsg = document.getElementById('offline-msg');
  const statusDot = document.getElementById('status-dot');
  const statusTitle = document.getElementById('status-title');
  const statusSub = document.getElementById('status-sub');

  let active = null;            // slug of the service in the viewport
  const FULLSCREEN_KEY = 'home-fullscreen';
  let fullscreenSlug = '';      // service that asked for the sidebar to be hidden
  try { fullscreenSlug = localStorage.getItem(FULLSCREEN_KEY) || ''; } catch (e) { /* private mode */ }
  const frames = new Map();     // slug -> iframe
  let status = {};              // slug -> { ok, latency_ms }
  let statusAt = null;          // Date of the last successful status fetch
  let statusFailed = false;
  const offlineDismissed = new Set();

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function findService(slug) {
    return SERVICES.find(s => s.slug === slug) || null;
  }

  // ── Sidebar ──

  function renderNav() {
    nav.innerHTML = SERVICES.map(s => `
      <button class="service-item" type="button" data-slug="${esc(s.slug)}" title="Open ${esc(s.name)}">
        <span class="service-icon">${ICONS[s.icon] || ICONS.default}</span>
        <span class="service-text">
          <span class="service-name">${esc(s.name)}<span class="status-dot status-dot-unknown" data-status="${esc(s.slug)}"></span></span>
          <span class="service-tagline">${esc(s.tagline)}</span>
        </span>
      </button>`).join('');
    nav.querySelectorAll('.service-item').forEach(btn => {
      btn.addEventListener('click', () => {
        const target = `#${btn.dataset.slug}`;
        if (location.hash === target) select(btn.dataset.slug);
        else location.hash = target; // hashchange -> select()
      });
    });
  }

  // ── Viewport ──

  function frameFor(svc) {
    let frame = frames.get(svc.slug);
    if (frame) return frame;
    frame = document.createElement('iframe');
    frame.title = svc.name;
    frame.hidden = true;
    frame.dataset.slug = svc.slug;
    frame.addEventListener('load', () => {
      frame.dataset.loaded = '1';
      if (active === svc.slug) loading.hidden = true;
    });
    frame.src = svc.url;
    viewport.appendChild(frame);
    frames.set(svc.slug, frame);
    return frame;
  }

  function select(slug) {
    const svc = findService(slug) || SERVICES[0];
    if (!svc) return;
    active = svc.slug;
    nav.querySelectorAll('.service-item').forEach(b => {
      const on = b.dataset.slug === svc.slug;
      b.classList.toggle('active', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
    document.title = `${svc.name} — ATLAS`;
    frames.forEach((f, s) => { f.hidden = s !== svc.slug; });
    const frame = frameFor(svc);
    frame.hidden = false;
    loading.hidden = frame.dataset.loaded === '1';
    updateOffline();
  }

  function reloadActive() {
    const svc = findService(active);
    if (!svc) return;
    const frame = frames.get(svc.slug);
    if (!frame) return;
    delete frame.dataset.loaded;
    loading.hidden = false;
    frame.src = svc.url;
  }

  // Overlay shown when the probe says the active service is down (and the
  // user has not asked to see the frame anyway).
  function updateOffline() {
    const svc = findService(active);
    const st = svc ? status[svc.slug] : null;
    const down = !!(st && st.ok === false);
    const show = down && !offlineDismissed.has(active);
    if (show) {
      offlineTitle.textContent = `${svc.name} is unreachable`;
      offlineMsg.textContent = 'It is not answering right now. It may still be starting up, or its container may be stopped.';
    }
    offline.hidden = !show;
    if (show) loading.hidden = true;
    applyFullscreen();
  }

  // ── Status ──

  async function refreshStatus(fresh) {
    try {
      const r = await fetch(`${BASE}/api/status${fresh ? '?fresh=1' : ''}`, { cache: 'no-store' });
      if (!r.ok) throw new Error(r.statusText);
      status = await r.json();
      statusAt = new Date();
      statusFailed = false;
    } catch (e) {
      statusFailed = true;
    }
    renderStatus();
  }

  function timeAgo(date) {
    if (!date) return '';
    const s = Math.max(0, Math.round((Date.now() - date.getTime()) / 1000));
    if (s < 45) return 'just now';
    const m = Math.round(s / 60);
    if (m < 60) return `${m} min ago`;
    const h = Math.round(m / 60);
    return h === 1 ? '1 hour ago' : `${h} hours ago`;
  }

  function renderStatus() {
    let up = 0, total = 0;
    const downNames = [];
    for (const s of SERVICES) {
      const st = status[s.slug];
      const known = !!st && st.ok != null;
      const dot = nav.querySelector(`[data-status="${s.slug}"]`);
      if (dot) dot.className = 'status-dot ' + (!known ? 'status-dot-unknown' : st.ok ? '' : 'status-dot-down');
      if (known) { total++; if (st.ok) up++; else downNames.push(s.name); }
    }

    if (statusFailed && !statusAt) {
      statusDot.className = 'status-dot status-dot-unknown';
      statusTitle.textContent = 'Status unavailable';
      statusSub.textContent = 'Could not reach the dashboard';
    } else if (downNames.length === 0) {
      statusDot.className = 'status-dot';
      statusTitle.textContent = total ? 'All services running' : 'No services configured';
      statusSub.textContent = `Updated ${timeAgo(statusAt)}`;
    } else {
      statusDot.className = 'status-dot ' + (up ? 'status-dot-accent' : 'status-dot-down');
      statusTitle.textContent = `${up} of ${total} services running`;
      statusSub.textContent = `${downNames.join(', ')} unreachable`;
    }
    updateOffline();
  }

  // ── Fullscreen ──

  // A framed service can hide the sidebar to get the whole screen (the
  // planner on a wall tablet) through window.parent.AtlasHome, and bring it
  // back the same way. The choice is remembered on this device per service
  // (see the inline script in index.html), and only applies while that
  // service is the one showing and reachable: anywhere else its toggle would
  // be out of reach. The browser's own fullscreen is asked for too; browsers
  // only grant that on a tap, so after a reload just the sidebar stays hidden.

  function frameSlug(win) {
    for (const [slug, f] of frames) if (f.contentWindow === win) return slug;
    return null;
  }

  function applyFullscreen() {
    const on = !!active && fullscreenSlug === active && offline.hidden;
    document.documentElement.classList.toggle('is-fullscreen', on);
  }

  function browserFullscreen(on) {
    const current = document.fullscreenElement || document.webkitFullscreenElement;
    const el = document.documentElement;
    const call = on
      ? (!current && (el.requestFullscreen || el.webkitRequestFullscreen))
      : (current && (document.exitFullscreen || document.webkitExitFullscreen));
    if (!call) return;
    try {
      const p = call.call(on ? el : document);
      if (p && p.catch) p.catch(() => {}); // refused (no tap, iPhone): the sidebar is hidden anyway
    } catch (e) { /* not supported here */ }
  }

  window.AtlasHome = {
    isFullscreen(win) {
      const slug = frameSlug(win);
      return !!slug && slug === fullscreenSlug;
    },
    // Returns the new state, so the caller can update its toggle.
    setFullscreen(win, on) {
      const slug = frameSlug(win);
      if (!slug) return false;
      fullscreenSlug = on ? slug : '';
      try { localStorage.setItem(FULLSCREEN_KEY, fullscreenSlug); } catch (e) { /* private mode */ }
      applyFullscreen();
      browserFullscreen(on);
      return on;
    },
  };

  // ── Init ──

  // Some framed apps (Actual Budget) register a service worker at scope "/",
  // which would then answer every same-origin navigation -- including the
  // other frames -- with their own app shell. This shell has no worker of its
  // own, so drop whatever is registered on this origin before loading frames.
  function dropServiceWorkers() {
    if (!('serviceWorker' in navigator)) return Promise.resolve();
    return navigator.serviceWorker.getRegistrations()
      .then(regs => Promise.all(regs.map(r => r.unregister())))
      .catch(() => {});
  }

  function slugFromHash() {
    const m = location.hash.match(/^#([a-z0-9-]+)$/i);
    return m && findService(m[1]) ? m[1] : null;
  }

  document.getElementById('offline-retry').addEventListener('click', async () => {
    const btn = document.getElementById('offline-retry');
    btn.disabled = true;
    await refreshStatus(true);
    btn.disabled = false;
    const st = status[active];
    if (st && st.ok) reloadActive();
  });
  document.getElementById('offline-dismiss').addEventListener('click', () => {
    offlineDismissed.add(active);
    updateOffline();
  });

  window.addEventListener('hashchange', () => select(slugFromHash() || (SERVICES[0] && SERVICES[0].slug)));

  renderNav();
  dropServiceWorkers().then(() => select(slugFromHash() || (SERVICES[0] && SERVICES[0].slug)));
  refreshStatus(false);
  setInterval(() => refreshStatus(false), STATUS_POLL_MS);
  setInterval(dropServiceWorkers, STATUS_POLL_MS);
  setInterval(() => { if (statusAt && !statusFailed) renderStatus(); }, CLOCK_TICK_MS);
})();
