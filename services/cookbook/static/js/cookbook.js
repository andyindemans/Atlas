/**
 * Cookbook module — who is eating, what the kitchen holds and which days need
 * a dinner on one page. The local model then picks a real recipe per day, and
 * the chosen dinners become one shopping list priced at two supermarkets.
 * Backed by the FastAPI service under /api/cookbook; the 3D kitchen is the
 * separate module kitchen.js.
 */

import {
  ICONS, esc, safeUrl, sentence, plural,
  fmtEuro, fmtEuroShort, fmtEuroRound, fmtDayShort, fmtStamp, fmtDaysAgo, fmtElapsed,
} from './utils.js';

const API = (window.COOKBOOK_BASE || '') + '/api/cookbook';
const REFRESH_MS = 5 * 60 * 1000;   // when nothing is happening
const BUSY_POLL_MS = 3 * 1000;      // while a menu is made or a dinner swapped
const SOURCE_POLL_MS = 10 * 1000;   // while the recipes or the prices are still loading
const SAVE_DEBOUNCE_MS = 400;
const FIT_LIMIT = 8;
const COUNTER_FROM = 0.8;           // the wishes counter shows from this share of the limit
const STAGES = ['reading_note', 'shortlisting', 'choosing', 'checking', 'pricing'];
const LEVELS = [
  { id: 'contains', label: 'Contains' },
  { id: 'may', label: 'May contain' },
  { id: 'method', label: 'Mentioned in the method' },
];

// ── State ──

let _data = null;            // the last GET /state answer, with the user's own changes on top
let _loadError = null;
let _loadSeq = 0;
let _loadFailing = false;
let _pollTimer = null;
let _shellReady = false;
const _sigs = new Map();     // region id -> signature of what it shows
const _rowSigs = new WeakMap(); // list child -> signature of what it shows

// Profile: changes are shown at once and saved a moment later.
let _saved = null;           // the profile as the server last confirmed it
const _dirty = new Set();    // profile keys changed since the last save went out
let _saveTimer = null;
let _saving = null;          // the save in flight
let _profileRev = 0;         // bumped on every change the user makes

// Plan form: lives in the page until a menu is created.
const _plan = { days: new Set(), offered: '', touched: { days: false, budget: false, notes: false } };
let _creating = false;

// Menu and shopping list
let _menuRev = 0;            // bumped when the user starts a menu or a swap
let _shopRev = 0;            // bumped when the user changes the shopping list
let _shopBusy = 0;           // list requests in flight
let _shopOverlap = false;    // two list requests ran at once: re-read the totals after
const _busyItems = new Set();
const _busyCells = new Set();
let _syncing = false;        // "Try again" for the recipe catalogue is running
let _retrying = false;
let _homeOpen = (() => {
  try { return localStorage.getItem('cookbook-home-open') === '1'; } catch { return false; }
})();

// "A good fit": fetched again whenever the saved profile changes.
let _fit = null;             // { count, of, recipes }
let _fitKey = '';
let _fitSeq = 0;
let _fitLoading = false;
let _fitError = '';

// The kitchen scene
let _kitchen = null;
let _kitchenShown = '';

// ── Toast ──

let _toastTimer = null;
function toast(msg) {
  let el = document.getElementById('cb-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'cb-toast';
    el.className = 'cb-toast';
    el.setAttribute('role', 'status');
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
}

// ── API ──

async function api(path, opts = {}) {
  const res = await fetch(API + path, { headers: { 'Content-Type': 'application/json' }, cache: 'no-store', ...opts });
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const detail = data && (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return data;
}

const _send = (method, path, body) => api(path, { method, body: JSON.stringify(body || {}) });
const _clone = (o) => JSON.parse(JSON.stringify(o));

function _profileUnsaved() { return _dirty.size > 0 || !!_saving; }

// Returns false when a newer request has been started meanwhile.
async function _load() {
  const seq = ++_loadSeq;
  const rev = { profile: _profileRev, menu: _menuRev, shop: _shopRev };
  let next;
  try {
    next = await api('/state');
  } catch (e) {
    if (seq !== _loadSeq) return false;
    console.error('Cookbook: failed to load', e);
    _loadError = e.message || 'Could not reach the cookbook service.';
    if (_data && !_loadFailing) toast(`Could not refresh: ${_loadError}`);
    _loadFailing = true;
    return true;
  }
  if (seq !== _loadSeq) return false;
  _loadError = null;
  _loadFailing = false;
  _adopt(next, rev);
  return true;
}

// Takes over a fresh answer, except for what the user changed while it was on
// its way: that answer was written before the change and would undo it.
function _adopt(next, rev) {
  const prev = _data;
  if (prev && (rev.profile !== _profileRev || _profileUnsaved())) {
    next.profile = prev.profile;
    next.fit = prev.fit;
  } else {
    _saved = _clone(next.profile);
  }
  if (prev && rev.menu !== _menuRev) {
    next.menu = prev.menu;
    next.busy = prev.busy;
  } else if (prev && prev.menu && next.menu && prev.menu.id === next.menu.id && (rev.shop !== _shopRev || _shopBusy > 0)) {
    next.menu.shopping = prev.menu.shopping;
  }
  const was = prev && prev.menu;
  if (was && was.status === 'pending' && next.menu && next.menu.id === was.id && next.menu.status === 'ready') toast('Your menu is ready.');
  _data = next;
}

async function _reload() {
  const current = await _load();
  if (!current) return;
  _render();
  _schedulePoll();
}

function _jobRunning() {
  const d = _data;
  return !!(d && (d.busy || (d.menu && d.menu.status === 'pending')));
}

function _pollDelay() {
  if (!_data) return REFRESH_MS;
  if (_jobRunning()) return BUSY_POLL_MS;
  const rec = _recipes().status;
  if (rec === 'syncing' || rec === 'empty' || _prices().status === 'loading') return SOURCE_POLL_MS;
  return REFRESH_MS;
}

function _schedulePoll() {
  clearTimeout(_pollTimer);
  _pollTimer = setTimeout(() => { if (!document.hidden) _reload(); else _schedulePoll(); }, _pollDelay());
}

// ── Lookups ──

function _el(id) { return document.getElementById(id); }
function _recipes() { return (_data.sources && _data.sources.recipes) || {}; }
function _prices() { return (_data.sources && _data.sources.prices) || {}; }
function _list(kind) { return (_data.options && _data.options[kind]) || []; }
function _label(kind, id) { return (_list(kind).find(o => o.id === id) || {}).label || id; }
function _k(...parts) { return `data-k="${esc(parts.join(':'))}"`; }

// ── Regions ──
// The page is drawn once and then kept: every block has its own draw step,
// which only touches the DOM when what it shows has changed. A poll therefore
// never wipes a field somebody is typing in, and never re-mounts the kitchen.

function _refocus(root, key) {
  if (key) root.querySelector(`[data-k="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
}

function _draw(id, sig, html) {
  const el = _el(id);
  if (!el) return;
  const s = JSON.stringify(sig);
  if (_sigs.get(id) === s) return;
  _sigs.set(id, s);
  const held = el.contains(document.activeElement) ? document.activeElement.dataset.k : '';
  el.innerHTML = html();
  _refocus(el, held);
}

function _node(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html.trim();
  return tpl.content.firstElementChild;
}

// Keyed list: a child is only rebuilt when its own data changed, so pictures
// do not flash and the other rows stay exactly where they are.
function _drawList(host, items) {
  const old = new Map();
  for (const el of host.children) old.set(el.dataset.key, el);
  let at = host.firstElementChild;
  for (const it of items) {
    let el = old.get(it.key);
    old.delete(it.key);
    if (!el || _rowSigs.get(el) !== it.sig) {
      const fresh = _node(it.html());
      fresh.dataset.key = it.key;
      _rowSigs.set(fresh, it.sig);
      if (el) {
        const held = el.contains(document.activeElement) ? document.activeElement.dataset.k : '';
        if (at === el) at = fresh;
        el.replaceWith(fresh);
        _refocus(fresh, held);
      }
      el = fresh;
    }
    if (el === at) at = el.nextElementSibling;
    else host.insertBefore(el, at);
  }
  for (const el of old.values()) el.remove();
}

// ── Shell ──

function _shellHTML() {
  const o = _data.options || {};
  return `
    <div class="cb-main" id="cb-main">
      <div class="cb-page">
        <header class="cb-hero">
          <div class="cb-hero-text">
            <div class="cb-eyebrow">Good food. Your way.</div>
            <h1 class="cb-hero-title">What’s cooking this week?</h1>
            <p class="cb-hero-sub">Real recipes picked for your kitchen and the people at your table, with one priced shopping list.</p>
          </div>
          <div class="cb-status-wrap" id="cb-status" role="status"></div>
        </header>

        <div class="cb-duo">
          <section class="cb-card cb-kitchen" id="cb-kitchen" aria-label="Your kitchen">
            <div class="cb-card-head">
              <span class="cb-card-icon">${ICONS.at('pot', 16)}</span>
              <h2 class="cb-card-name">Your kitchen</h2>
              <span class="cb-pill" id="cb-kitchen-count"></span>
            </div>
            <div class="cb-kitchen-host" id="cb-kitchen-host"></div>
            <p class="cb-kitchen-hint" id="cb-kitchen-hint">${ICONS.pointer}<span><span class="cb-kitchen-hint-lead">Your kitchen, made personal. </span>Choose the appliances you own.</span></p>
            <div class="cb-kitchen-chips" id="cb-kitchen-chips" role="group" aria-label="Appliances in your kitchen"></div>
          </section>
          <section class="cb-card cb-prefs" id="cb-prefs" aria-label="Make it yours"></section>
        </div>

        <form class="cb-card cb-plan" id="cb-plan" aria-label="Plan your week" novalidate>
          <div class="cb-card-head">
            <span class="cb-card-icon">${ICONS.at('calendar', 16)}</span>
            <h2 class="cb-card-name">Plan your week</h2>
          </div>
          <div class="cb-plan-cols">
            <div class="cb-plan-col">
              <div class="cb-field cb-field-days">
                <div class="cb-field-head">
                  <span class="cb-label" id="cb-days-label">Dinners on</span>
                  <span class="cb-field-tools">
                    <button class="cb-link" type="button" data-act="days-all">All</button>
                    <button class="cb-link" type="button" data-act="days-none">None</button>
                  </span>
                </div>
                <div class="cb-days" id="cb-days" role="group" aria-labelledby="cb-days-label"></div>
              </div>
              <div class="cb-field">
                <label class="cb-label" for="cb-budget">Weekly budget</label>
                <div class="cb-budget-row">
                  <span class="cb-money"><span aria-hidden="true">€</span><input class="cb-input" id="cb-budget" type="number" inputmode="numeric" step="5" min="${esc(o.budget_min)}" max="${esc(o.budget_max)}" autocomplete="off" aria-describedby="cb-budget-help"></span>
                  <span class="cb-helper" id="cb-budget-help"></span>
                </div>
              </div>
            </div>
            <div class="cb-plan-col">
              <div class="cb-field cb-field-grow">
                <div class="cb-field-head">
                  <label class="cb-label" for="cb-notes">Wishes</label>
                  <span class="cb-counter" id="cb-notes-count" hidden></span>
                </div>
                <textarea class="cb-input" id="cb-notes" rows="4" maxlength="${esc(o.notes_max)}" placeholder="Something Italian on Friday, no mushrooms, one soup this week, quick meals on weekdays…"></textarea>
              </div>
            </div>
          </div>
          <div class="cb-plan-actions">
            <button class="cb-btn cb-btn-primary cb-btn-lg" type="submit" id="cb-create">${ICONS.sparkle}<span id="cb-create-label">Create menu</span></button>
            <span class="cb-plan-line" id="cb-create-line"></span>
          </div>
        </form>

        <section class="cb-section" id="cb-menu" aria-label="This week’s menu" hidden>
          <div id="cb-menu-head"></div>
          <div class="cb-grid" id="cb-menu-grid"></div>
        </section>

        <section class="cb-section" id="cb-shop" aria-label="Shopping list" hidden>
          <div id="cb-shop-head"></div>
          <div class="cb-shop-list" id="cb-shop-buy"></div>
          <details class="cb-shop-home" id="cb-shop-home"${_homeOpen ? ' open' : ''}>
            <summary><span id="cb-shop-home-title">Already at home</span></summary>
            <div class="cb-shop-list" id="cb-shop-home-list"></div>
          </details>
        </section>

        <section class="cb-section" id="cb-fit" aria-label="A good fit for your kitchen" hidden>
          <div id="cb-fit-head"></div>
          <div class="cb-grid" id="cb-fit-grid"></div>
        </section>

        <footer class="cb-foot">Recipes: TheMealDB · Prices: Checkjebon open price list · Estimates only</footer>
      </div>
    </div>`;
}

// ── Hero status ──

function _statusView() {
  const rec = _recipes();
  const pr = _prices();
  if (rec.status === 'failed') {
    return { tone: 'bad', icon: ICONS.alert, text: `The recipe catalogue could not be fetched. ${sentence(rec.error)}`.trim(), retry: true };
  }
  if (rec.status !== 'ready') {
    return { tone: 'warn', spinner: true, text: rec.dinners > 0 ? 'Updating the recipe catalogue…' : 'Fetching the recipe catalogue…' };
  }
  const dinners = `${rec.dinners} dinner recipes`;
  if (pr.status === 'loading') return { tone: 'warn', spinner: true, text: `${dinners} · loading supermarket prices…` };
  if (pr.status !== 'ready') {
    return { tone: 'warn', dot: true, text: `${dinners}. Supermarket prices are not available right now, so a shopping list comes without prices.`, title: sentence(pr.error) };
  }
  const checked = fmtDaysAgo(pr.checked_at || pr.updated_at);
  if (pr.stale) {
    const from = fmtDaysAgo(pr.updated_at);
    return { tone: 'warn', dot: true, text: `${dinners} · prices ${from ? `from ${from}` : 'may be out of date'}`, title: sentence(pr.error) || 'The price list could not be refreshed.' };
  }
  return { tone: 'ok', dot: true, text: `${dinners} · prices ${checked ? `checked ${checked}` : 'ready'}` };
}

function _renderStatus() {
  _draw('cb-status', [_recipes(), _prices(), _syncing], () => {
    const v = _statusView();
    const lead = v.spinner ? '<span class="spinner"></span>' : v.icon ? v.icon : '<span class="cb-status-dot"></span>';
    return `
      <div class="cb-status is-${v.tone}"${v.title ? ` title="${esc(v.title)}"` : ''}>
        ${lead}<span class="cb-status-text">${esc(v.text)}</span>
        ${v.retry ? `<button class="cb-btn cb-btn-primary" type="button" data-act="sync" ${_k('sync')}${_syncing ? ' disabled' : ''}>Try again</button>` : ''}
      </div>`;
  });
}

async function _syncRecipes() {
  if (_syncing) return;
  _syncing = true;
  _renderStatus();
  try {
    await _send('POST', '/recipes/sync');
  } catch (e) {
    toast(`Could not start: ${e.message}`);
  } finally {
    _syncing = false;
  }
  await _reload();
}

// ── Chips ──

// A toggle chip. The mark keeps its place when off, so chips do not shift.
function _chipHTML(act, o, on, icon = '') {
  return `
    <button class="cb-chip${on ? ' is-on' : ''}" type="button" data-act="${act}" data-id="${esc(o.id)}" ${_k(act, o.id)} aria-pressed="${on ? 'true' : 'false'}">
      ${icon ? `<span class="cb-chip-icon">${icon}</span>` : ''}<span>${esc(o.label)}</span><span class="cb-chip-mark">${ICONS.check}</span>
    </button>`;
}

// ── Your kitchen ──

function _selectedAppliances() {
  const own = new Set(_data.profile.appliances || []);
  return _list('appliances').filter(a => own.has(a.id)).map(a => a.id);
}

async function _mountKitchen() {
  const host = _el('cb-kitchen-host');
  try {
    const { mountKitchen } = await import('./kitchen.js');
    _kitchen = mountKitchen(host, {
      appliances: _list('appliances').map(a => ({ id: a.id, label: a.label })),
      selected: _selectedAppliances(),
      light: _isLight(),
      onToggle: (id) => _toggle('appliances', id),
    });
    _kitchenShown = JSON.stringify(_selectedAppliances());
  } catch (e) {
    // The chips below do the same job, so the card simply loses its picture.
    console.error('Cookbook: the kitchen scene is not available', e);
    _kitchen = null;
    host.hidden = true;
    _el('cb-kitchen-hint').hidden = true;
  }
}

function _updateKitchen(change) {
  if (!_kitchen) return;
  try { _kitchen.update(change); } catch (e) { console.error('Cookbook: the kitchen scene failed to update', e); }
}

function _renderKitchen() {
  const all = _list('appliances');
  const selected = _selectedAppliances();
  const n = selected.length;
  _el('cb-kitchen-count').textContent = n ? `${plural(n, 'appliance', 'appliances')} selected` : 'No appliances selected';
  _draw('cb-kitchen-chips', [all, selected], () => all.map(a => _chipHTML('appliance', a, selected.includes(a.id), ICONS[a.id] || '')).join(''));
  const sig = JSON.stringify(selected);
  if (_kitchen && sig !== _kitchenShown) {
    _kitchenShown = sig;
    _updateKitchen({ selected });
  }
}

// ── Make it yours ──

function _prefsHTML() {
  const o = _data.options || {};
  const p = _data.profile;
  const allergies = new Set(p.allergies || []);
  const meats = new Set(p.meats || []);
  const allMeats = _list('meats');
  const every = allMeats.length > 0 && allMeats.every(m => meats.has(m.id));
  const none = !allMeats.some(m => meats.has(m.id));
  return `
    <div class="cb-card-head">
      <span class="cb-card-icon">${ICONS.at('sliders', 16)}</span>
      <h2 class="cb-card-name">Make it yours</h2>
    </div>

    <div class="cb-group">
      <div class="cb-group-head"><span class="cb-group-icon">${ICONS.users}</span><h3 class="cb-group-name">Around the table</h3></div>
      <div class="cb-people">
        <span class="cb-people-q" id="cb-people-q">How many people are eating?</span>
        <div class="cb-stepper" role="group" aria-labelledby="cb-people-q">
          <button class="cb-step" type="button" data-act="people" data-step="-1" ${_k('people', 'less')} title="One fewer" aria-label="One person fewer"${p.people <= o.people_min ? ' disabled' : ''}>${ICONS.minus}</button>
          <output class="cb-stepper-value" id="cb-people" aria-live="polite">${esc(p.people)}</output>
          <button class="cb-step" type="button" data-act="people" data-step="1" ${_k('people', 'more')} title="One more" aria-label="One person more"${p.people >= o.people_max ? ' disabled' : ''}>${ICONS.plus}</button>
        </div>
      </div>
    </div>

    <div class="cb-group">
      <div class="cb-group-head">
        <span class="cb-group-icon">${ICONS.shield}</span><h3 class="cb-group-name">Food allergies</h3>
        <span class="cb-group-hint" id="cb-allergy-hint">${allergies.size ? `${allergies.size} selected` : 'None selected'}</span>
      </div>
      <div class="cb-chips" role="group" aria-label="Food allergies">
        ${_list('allergens').map(a => _chipHTML('allergen', a, allergies.has(a.id))).join('')}
      </div>
    </div>

    <div class="cb-group">
      <div class="cb-group-head">
        <span class="cb-group-icon">${ICONS.utensils}</span><h3 class="cb-group-name">On the menu</h3>
        ${none ? `<span class="cb-veg">${ICONS.leaf}<span>Vegetarian</span></span>` : ''}
        <button class="cb-quick${every ? ' is-on' : ''}" type="button" data-act="meats-all" ${_k('meats-all')} aria-pressed="${every ? 'true' : 'false'}" title="${every ? 'Tap for no meat at all' : 'Tap to select all meats'}"><span class="cb-quick-mark">${ICONS.check}</span><span>All meats</span></button>
      </div>
      <div class="cb-meats" role="group" aria-label="Meat and fish you eat">
        ${allMeats.map(m => `
          <button class="cb-meat${meats.has(m.id) ? ' is-on' : ''}" type="button" data-act="meat" data-id="${esc(m.id)}" ${_k('meat', m.id)} aria-pressed="${meats.has(m.id) ? 'true' : 'false'}">
            ${ICONS.at(m.id, 20, 1.8)}<span>${esc(m.label)}</span>
          </button>`).join('')}
      </div>
    </div>

    <p class="cb-footnote">${ICONS.shield}<span>Always check ingredient labels for allergens.</span></p>`;
}

function _renderPrefs() {
  const o = _data.options || {};
  const p = _data.profile;
  _draw('cb-prefs', [o.allergens, o.meats, o.people_min, o.people_max, p.people, p.allergies, p.meats], _prefsHTML);
}

// ── Saving the profile ──

function _setProfile(key, value) {
  _data.profile[key] = value;
  _profileRev++;
  _dirty.add(key);
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(_flushProfile, SAVE_DEBOUNCE_MS);
  _render();
}

function _toggle(key, id) {
  const kind = { appliances: 'appliances', allergies: 'allergens', meats: 'meats' }[key];
  const have = new Set(_data.profile[key] || []);
  if (have.has(id)) have.delete(id); else have.add(id);
  _setProfile(key, _list(kind).filter(o => have.has(o.id)).map(o => o.id));
}

function _stepPeople(step) {
  const o = _data.options || {};
  const n = Math.min(o.people_max, Math.max(o.people_min, (_data.profile.people || 0) + step));
  if (n !== _data.profile.people) _setProfile('people', n);
}

function _toggleAllMeats() {
  const all = _list('meats').map(m => m.id);
  const have = new Set(_data.profile.meats || []);
  _setProfile('meats', all.every(id => have.has(id)) ? [] : all);
}

// Sends what changed, one request at a time. Resolves to false when a save
// failed (the page is then back at what the server has).
async function _flushProfile() {
  clearTimeout(_saveTimer);
  _saveTimer = null;
  if (!_saving) {
    _saving = (async () => {
      let ok = true;
      while (ok && _dirty.size && !_saveTimer) ok = await _saveProfileOnce();
      return ok;
    })();
    _saving.finally(() => {
      _saving = null;
      if (_data && _shellReady) { _syncFit(); _renderFit(); }
    });
  }
  return _saving;
}

async function _saveProfileOnce() {
  const body = {};
  for (const key of _dirty) body[key] = _data.profile[key];
  _dirty.clear();
  const rev = _profileRev;
  try {
    const r = await _send('PUT', '/profile', body);
    _saved = _clone(r.profile);
    // Unless there is a newer change, the server's version is the truth now.
    if (rev === _profileRev) {
      _data.profile = _clone(r.profile);
      if (r.fit) _data.fit = r.fit;
    }
    _render();
    return true;
  } catch (e) {
    clearTimeout(_saveTimer);
    _saveTimer = null;
    _dirty.clear();
    _profileRev++;
    _data.profile = _clone(_saved);
    toast(`Could not save: ${e.message}`);
    _render();
    return false;
  }
}

// ── Plan your week ──

function _offeredDates() { return (_data.days || []).map(d => d.date); }

// Fields nobody touched follow the saved profile; the rest is left alone.
function _syncPlan() {
  const p = _data.profile;
  const offered = _offeredDates();
  const key = offered.join(',');
  if (!_plan.touched.days) {
    const weekdays = new Set(p.weekdays || []);
    _plan.days = new Set((_data.days || []).filter(d => weekdays.has(d.weekday)).map(d => d.date));
  } else if (key !== _plan.offered) {
    _plan.days = new Set(offered.filter(d => _plan.days.has(d)));
  }
  _plan.offered = key;
  const budget = _el('cb-budget');
  const notes = _el('cb-notes');
  if (!_plan.touched.budget && document.activeElement !== budget && p.budget != null) budget.value = String(p.budget);
  if (!_plan.touched.notes && document.activeElement !== notes) notes.value = p.notes || '';
}

function _planDays() { return _offeredDates().filter(d => _plan.days.has(d)); }

// The typed budget as whole euros, or null when it is not usable.
function _planBudget() {
  const o = _data.options || {};
  const raw = _el('cb-budget').value.trim();
  const n = Math.round(Number(raw));
  if (!raw || !Number.isFinite(n) || n < o.budget_min || n > o.budget_max) return null;
  return n;
}

// Why a menu cannot be created right now (null when it can). "wait" marks the
// reasons that pass by themselves; the others are for the household to fix.
function _createBlock() {
  const menu = _data.menu;
  const o = _data.options || {};
  if (menu && menu.status === 'pending') return { text: 'Your menu is being made…', wait: true };
  if (_data.busy) return { text: 'A dinner is being swapped…', wait: true };
  if (_recipes().status === 'failed') return { text: 'The recipe catalogue could not be fetched yet.' };
  if (_recipes().status !== 'ready') return { text: 'The recipe catalogue is still being fetched.', wait: true };
  if (!_data.fit || !_data.fit.count) return { text: 'No recipe fits these choices: relax an allergy, meat or appliance.' };
  if (!_planDays().length) return { text: 'Pick at least one day.' };
  if (_planBudget() == null) return { text: `Set a budget between ${fmtEuroShort(o.budget_min)} and ${fmtEuroShort(o.budget_max)}.` };
  return null;
}

function _renderPlan() {
  const o = _data.options || {};
  const days = _data.days || [];
  const chosen = _planDays();
  _draw('cb-days', [days, chosen], () => days.map(d => {
    const on = _plan.days.has(d.date);
    const label = `${d.name} ${d.day} ${d.month}${d.label ? `, ${d.label.toLowerCase()}` : ''}`;
    return `
      <button class="cb-day${on ? ' is-on' : ''}${d.label ? ' has-tag' : ''}" type="button" data-act="day" data-date="${esc(d.date)}" ${_k('day', d.date)} aria-pressed="${on ? 'true' : 'false'}" aria-label="${esc(label)}">
        <span class="cb-day-name">${esc(d.short)}</span>
        <span class="cb-day-num">${esc(d.day)}</span>
        <span class="cb-day-tag">${esc(d.label || '')}</span>
      </button>`;
  }).join(''));

  const budget = _planBudget();
  const n = chosen.length;
  let help;
  if (budget == null) help = `between ${fmtEuroShort(o.budget_min)} and ${fmtEuroShort(o.budget_max)}`;
  else if (!n) help = 'no dinners picked yet';
  else help = `for ${plural(n, 'dinner', 'dinners')} · about ${fmtEuroRound(budget / n)} per dinner`;
  _el('cb-budget-help').textContent = help;

  const notes = _el('cb-notes');
  const counter = _el('cb-notes-count');
  const used = notes.value.length;
  counter.hidden = !o.notes_max || used < o.notes_max * COUNTER_FROM;
  counter.textContent = `${used} / ${o.notes_max}`;
  counter.classList.toggle('is-full', used >= o.notes_max);

  const block = _createBlock();
  const btn = _el('cb-create');
  btn.disabled = !!block || _creating;
  btn.classList.toggle('is-busy', _creating);
  _el('cb-create-label').textContent = _data.menu ? 'Create a new menu' : 'Create menu';
  const line = _el('cb-create-line');
  const model = (_data.sources && _data.sources.model) || 'The local model';
  line.textContent = block ? block.text : `${model} picks from ${plural(_data.fit.count, 'recipe', 'recipes')} that fit · takes a minute or two`;
  line.classList.toggle('is-reason', !!block && !block.wait);
}

function _submitPlan() {
  if (_creating || _createBlock()) return;
  const budget = _planBudget();
  _el('cb-budget').value = String(budget);
  _createMenu({ days: _planDays(), budget, notes: _el('cb-notes').value.trim() });
}

async function _createMenu(body) {
  if (_creating) return;
  _creating = true;
  _renderPlan();
  let started = false;
  try {
    if (await _flushProfile()) {
      const r = await _send('POST', '/menus', body);
      _menuRev++;
      _data.menu = r.menu;
      _data.busy = true;
      _plan.touched = { days: false, budget: false, notes: false };
      // The server stored these with the menu; the next poll confirms them.
      const weekday = new Map((_data.days || []).map(d => [d.date, d.weekday]));
      const stored = { budget: body.budget, notes: body.notes, weekdays: [...new Set(body.days.map(d => weekday.get(d)))].filter(w => w != null).sort() };
      Object.assign(_data.profile, stored);
      Object.assign(_saved, stored);
      _profileRev++;
      started = true;
    }
  } catch (e) {
    toast(`Could not start: ${e.message}`);
  } finally {
    _creating = false;
  }
  _render();
  _schedulePoll();
  if (started) _el('cb-menu').scrollIntoView({ behavior: _reducedMotion() ? 'auto' : 'smooth', block: 'start' });
}

function _reducedMotion() { return window.matchMedia('(prefers-reduced-motion: reduce)').matches; }

// ── Recipe cards (menu and "a good fit") ──

function _imageURL(id) { return `${API}/recipes/${encodeURIComponent(id)}/image`; }

// The placeholder sits under the picture, so it shows while loading, when
// there is no picture and when the picture fails to load.
function _mediaHTML(r) {
  return `
    <span class="cb-media-ph">${ICONS.at('utensils', 30, 1.5)}</span>
    ${r.has_image ? `<img class="cb-img" src="${esc(_imageURL(r.id))}" loading="lazy" decoding="async" alt="">` : ''}`;
}

function _dotsHTML(level) {
  const n = Math.min(3, Math.max(0, Number(level) || 0));
  if (!n) return '';
  const text = `Difficulty ${n} of 3`;
  return `<span class="cb-dots" role="img" aria-label="${text}" title="${text}">${[1, 2, 3].map(i => `<i${i <= n ? ' class="is-on"' : ''}></i>`).join('')}</span>`;
}

function _metaHTML(r) {
  const bits = [];
  if (r.time_label) bits.push(`<span class="cb-meta-time" title="Estimated time">${ICONS.clock}${esc(r.time_label)}</span>`);
  const dots = _dotsHTML(r.difficulty);
  if (dots) bits.push(dots);
  if (r.cost != null) bits.push(`<span class="cb-meta-cost" title="Estimated cost of the ingredients used">≈ ${esc(fmtEuroRound(r.cost))}</span>`);
  return bits.length ? `<div class="cb-meal-meta">${bits.join('')}</div>` : '';
}

function _matchHTML(r) {
  const needs = (r.also_needs || []).map(id => _label('appliances', id));
  if (needs.length) {
    return `<div class="cb-meal-match is-missing" title="Not in your kitchen: ${esc(needs.join(', '))}">${ICONS.alert}<span>Also needs ${esc(needs.join(', ').toLowerCase())}</span></div>`;
  }
  const uses = (r.uses || []).map(id => _label('appliances', id));
  if (!uses.length) return '';
  return `<div class="cb-meal-match" title="Uses your ${esc(uses.join(', ').toLowerCase())}">${ICONS.sparkle}<span>Kitchen match · ${esc(uses.join(', '))}</span></div>`;
}

function _dayBadgeHTML(date, label) {
  return `<div class="cb-meal-day"><strong>${esc(fmtDayShort(date))}</strong>${label ? `<span>${esc(label)}</span>` : ''}</div>`;
}

function _mealHTML(menu, meal) {
  const r = meal.recipe || {};
  const open = `data-act="recipe" data-id="${esc(r.id)}" data-people="${esc(menu.people)}"`;
  return `
    <article class="cb-meal${meal.swapping ? ' is-swapping' : ''}"${meal.swapping ? ' aria-busy="true"' : ''}>
      <div class="cb-meal-media" ${open}>
        ${_mediaHTML(r)}
        ${meal.swapping ? '<div class="cb-meal-veil"><span class="spinner"></span><span>Finding another dinner…</span></div>' : ''}
      </div>
      ${_dayBadgeHTML(meal.date, meal.label)}
      ${_matchHTML(r)}
      <div class="cb-meal-body">
        <h3 class="cb-meal-title" title="${esc(r.title)}">${esc(r.title)}</h3>
        ${meal.reason ? `<p class="cb-meal-reason" title="${esc(meal.reason)}">${esc(meal.reason)}</p>` : ''}
        ${_metaHTML(r)}
      </div>
      <div class="cb-meal-actions">
        <button class="cb-btn" type="button" ${open} ${_k('recipe', meal.date)}>${ICONS.book}<span>Recipe</span></button>
        <button class="cb-btn" type="button" data-act="swap" data-date="${esc(meal.date)}" ${_k('swap', meal.date)} title="Pick a different dinner for this day">${ICONS.swap}<span>Swap</span></button>
      </div>
    </article>`;
}

// A day the model has not filled in yet.
function _ghostHTML(date) {
  const day = (_data.days || []).find(d => d.date === date);
  return `
    <article class="cb-meal is-ghost" aria-hidden="true">
      <div class="cb-meal-media cb-shimmer"></div>
      ${_dayBadgeHTML(date, day ? day.label : '')}
      <div class="cb-meal-body">
        <span class="cb-shimmer cb-ghost-line" style="width: 78%"></span>
        <span class="cb-shimmer cb-ghost-line is-thin" style="width: 94%"></span>
        <span class="cb-shimmer cb-ghost-line is-thin" style="width: 52%"></span>
      </div>
    </article>`;
}

function _fitCardHTML(r, people) {
  const sub = [r.cuisine, r.dish ? r.dish[0].toUpperCase() + r.dish.slice(1) : ''].filter(Boolean).join(' · ');
  return `
    <article class="cb-meal is-link">
      <div class="cb-meal-media">${_mediaHTML(r)}</div>
      ${_matchHTML(r)}
      <div class="cb-meal-body">
        <h3 class="cb-meal-title" title="${esc(r.title)}"><button class="cb-meal-open" type="button" data-act="recipe" data-id="${esc(r.id)}" data-people="${esc(people)}" ${_k('fit', r.id)}>${esc(r.title)}</button></h3>
        ${sub ? `<p class="cb-meal-reason">${esc(sub)}</p>` : ''}
        ${_metaHTML(r)}
      </div>
    </article>`;
}

// ── This week's menu ──

// "no mushroom", "soup ×1", "Friday: italian", "weekdays ≤ 30 min", "likes wraps"
function _understoodChips(u) {
  if (!u) return [];
  const out = [];
  for (const x of u.exclude || []) out.push(`no ${x}`);
  for (const c of u.counts || []) {
    const min = Number(c.min) || 0;
    const max = Number(c.max) || 0;
    if (!c.what) continue;
    if (min && max === min) out.push(`${c.what} ×${min}`);
    else if (min && max > min) out.push(`${c.what} ×${min}–${max}`);
    else if (min) out.push(`${c.what} ×${min} or more`);
    else if (max) out.push(`${c.what}: at most ${max}`);
  }
  for (const w of u.day_wishes || []) {
    const bits = [w.wish, w.max_minutes > 0 ? `≤ ${w.max_minutes} min` : ''].filter(Boolean);
    if (w.weekday && bits.length) out.push(`${w.weekday}: ${bits.join(', ')}`);
  }
  if (u.max_minutes_weekdays > 0) out.push(`weekdays ≤ ${u.max_minutes_weekdays} min`);
  if (u.max_minutes_weekend > 0) out.push(`weekend ≤ ${u.max_minutes_weekend} min`);
  for (const x of u.likes || []) out.push(`likes ${x}`);
  return out;
}

function _menuHeadHTML(m) {
  const pending = m.status === 'pending';
  const sub = [`Dinners for ${m.people}`];
  const stamp = fmtStamp(pending ? (m.started_at || m.created_at) : m.created_at);
  if (stamp) sub.push(`${pending ? 'started' : 'created'} ${stamp}`);
  if (m.picked_by === 'model') sub.push(`picked by ${m.model || 'the local model'}`);
  else if (m.picked_by === 'rules') sub.push('picked by rule, because the model did not answer');

  const read = _understoodChips(m.understood);
  let state = '';
  if (pending) {
    const at = STAGES.indexOf(m.stage);
    const label = m.stage_label || 'Working on your menu…';
    state = `
      <div class="cb-progress">
        <div class="cb-progress-line" role="status"><span class="spinner"></span><span class="cb-progress-label">${esc(label)}</span><span class="cb-elapsed" id="cb-elapsed" data-since="${esc(m.started_at || m.created_at)}">${esc(fmtElapsed(m.started_at || m.created_at))}</span></div>
        <div class="cb-steps" role="progressbar" aria-label="Progress of the menu" aria-valuemin="0" aria-valuemax="${STAGES.length}" aria-valuenow="${Math.max(0, at)}" aria-valuetext="${esc(label)}">
          ${STAGES.map((s, i) => `<span class="${i < at ? 'is-done' : i === at ? 'is-now' : ''}"></span>`).join('')}
        </div>
        <p class="cb-progress-hint">The model runs on this server’s own processor, so this takes a minute or two. You can leave the page; the menu keeps cooking.</p>
      </div>`;
  } else if (m.status === 'failed') {
    const offered = new Set(_offeredDates());
    const again = (m.days || []).filter(d => offered.has(d));
    state = `
      <div class="cb-fail">
        <p><strong>The menu could not be made.</strong> ${esc(sentence(m.error || 'Unknown error'))}</p>
        ${again.length
          ? `<button class="cb-btn cb-btn-primary" type="button" data-act="retry-menu" ${_k('retry-menu')}${_retrying || _jobRunning() ? ' disabled' : ''}>Try again</button>`
          : '<p class="cb-fail-hint">Its days have passed: pick new days above and create a menu.</p>'}
      </div>`;
  }

  return `
    <div class="cb-section-head">
      <h2 class="cb-section-title">This week’s menu</h2>
      <p class="cb-section-sub">${esc(sub.join(' · '))}</p>
    </div>
    ${read.length ? `<div class="cb-read"><span class="cb-read-label">How your note was read:</span>${read.map(t => `<span class="cb-tag">${esc(t)}</span>`).join('')}</div>` : ''}
    ${(m.warnings || []).length ? `<div class="cb-notes">${m.warnings.map(w => `<div class="cb-note">${ICONS.alert}<span>${esc(w)}</span></div>`).join('')}</div>` : ''}
    ${state}`;
}

function _renderMenu() {
  const m = _data.menu;
  _el('cb-menu').hidden = !m;
  if (!m) return;
  const meals = new Map((m.meals || []).map(x => [x.date, x]));
  _draw('cb-menu-head', [m.id, m.status, m.error, m.stage, m.stage_label, m.created_at, m.started_at, m.people, m.picked_by, m.model, m.understood, m.warnings, m.days, _offeredDates(), _retrying, _jobRunning()], () => _menuHeadHTML(m));
  const dates = m.status === 'pending' ? [...new Set([...(m.days || []), ...meals.keys()])].sort() : [...meals.keys()];
  const grid = _el('cb-menu-grid');
  grid.hidden = !dates.length;
  _drawList(grid, dates.map(date => {
    const meal = meals.get(date);
    if (!meal) return { key: `ghost:${date}`, sig: date, html: () => _ghostHTML(date) };
    return { key: `meal:${date}`, sig: JSON.stringify([meal, m.people, _list('appliances')]), html: () => _mealHTML(m, meal) };
  }));
  // Swapping is one job at a time; patched here so the cards are not rebuilt for it.
  const locked = _jobRunning();
  grid.querySelectorAll('[data-act="swap"]').forEach(b => { b.disabled = locked; });
}

async function _swap(date) {
  const m = _data.menu;
  const meal = m && (m.meals || []).find(x => x.date === date);
  if (!meal || _jobRunning()) return;
  _menuRev++;
  _data.busy = true;
  meal.swapping = true;
  _render();
  try {
    const r = await _send('POST', `/menus/${encodeURIComponent(m.id)}/meals/${encodeURIComponent(date)}/swap`);
    _menuRev++;
    if (r && r.menu) _data.menu = r.menu;
  } catch (e) {
    _menuRev++;
    meal.swapping = false;
    _data.busy = false;
    toast(`Could not swap: ${e.message}`);
    _render();
    await _reload();
    return;
  }
  _render();
  _schedulePoll();
}

async function _retryMenu() {
  const m = _data.menu;
  if (!m || _retrying || _jobRunning()) return;
  const offered = new Set(_offeredDates());
  _retrying = true;
  _renderMenu();
  try {
    await _createMenu({ days: (m.days || []).filter(d => offered.has(d)), budget: m.budget, notes: m.notes || '' });
  } finally {
    _retrying = false;
    _renderMenu();
  }
}

// ── Shopping list ──

function _stores() { return _list('stores'); }

function _amountLabel(it) {
  if (it.amount_label) return it.amount_label;
  return it.amount != null ? [it.amount, it.unit].filter(Boolean).join(' ') : '';
}

function _cheapest(shop) {
  const priced = (shop.totals || []).filter(t => t.priced > 0);
  if (priced.length < 2) return '';
  const low = Math.min(...priced.map(t => t.pay));
  const at = priced.filter(t => t.pay === low);
  return at.length === 1 ? at[0].store : '';
}

function _budgetHTML(b) {
  if (!b) return '';
  const store = (_stores().find(s => s.id === b.store) || {}).name || '';
  const amount = fmtEuroShort(b.amount);
  const share = b.amount > 0 ? Math.min(100, Math.max(0, (b.total / b.amount) * 100)) : 100;
  const text = b.within
    ? `<strong>${esc(fmtEuro(Math.max(0, b.amount - b.total)))} under</strong> your ${esc(amount)} budget${store ? ` at ${esc(store)}` : ''}`
    : `<strong>${esc(fmtEuro(b.over))} over</strong> your ${esc(amount)} budget${store ? ` at ${esc(store)}` : ''}`;
  return `
    <div class="cb-budget${b.within ? '' : ' is-over'}">
      <div class="cb-budget-text">${text}</div>
      <div class="cb-budget-bar" role="progressbar" aria-label="Share of the budget used" aria-valuemin="0" aria-valuemax="${esc(b.amount)}" aria-valuenow="${esc(Math.min(b.total, b.amount))}" aria-valuetext="${esc(`${fmtEuro(b.total)} of ${amount}`)}"><span style="width: ${share.toFixed(1)}%"></span></div>
    </div>`;
}

function _shopHeadHTML(m, shop, priced) {
  const cheapest = _cheapest(shop);
  const toBuy = shop.items.filter(i => !i.have).length;
  const tiles = priced ? (shop.totals || []).map(t => `
    <div class="cb-total${t.store === cheapest ? ' is-cheapest' : ''}">
      <div class="cb-total-store"><span>${esc(t.name)}</span>${t.store === cheapest ? '<span class="cb-tag cb-tag-ok">Cheapest</span>' : ''}</div>
      <div class="cb-total-pay">${t.priced > 0 ? esc(fmtEuro(t.pay)) : '—'}</div>
      <div class="cb-total-meta">${esc(plural(t.priced, 'item', 'items'))}${t.unpriced > 0 ? ` · <span class="cb-total-miss">${esc(t.unpriced)} not priced</span>` : ''}</div>
      ${t.priced > 0 && t.used != null ? `<div class="cb-total-used" title="Whole packs are paid for; this is the part these dinners use">≈ ${esc(fmtEuro(t.used))} of it is used</div>` : ''}
    </div>`).join('') : '';

  let source;
  if (priced) {
    const when = fmtDaysAgo(shop.prices_updated_at);
    source = `Prices: Checkjebon price list${when ? `, updated ${esc(when)}` : ''}. Offers are not included.`;
  } else {
    source = _prices().status === 'ready'
      ? 'No prices could be found for this list.'
      : 'Supermarket prices are not available right now, so this list comes without prices.';
  }
  const swapping = (m.meals || []).some(x => x.swapping);

  return `
    <div class="cb-section-head">
      <h2 class="cb-section-title">Shopping list</h2>
      <p class="cb-section-sub">${esc(plural(toBuy, 'thing', 'things'))} to buy for ${esc(plural((m.meals || []).length, 'dinner', 'dinners'))}${swapping ? ' · it is updated when the swap is done' : ''}</p>
    </div>
    <div class="cb-shop-top">
      ${tiles ? `<div class="cb-totals">${tiles}</div>` : ''}
      <div class="cb-shop-side">
        ${priced ? _budgetHTML(shop.budget) : ''}
        <div class="cb-shop-tools">
          <button class="cb-btn" type="button" data-act="copy" ${_k('copy')}${toBuy ? '' : ' disabled'}>${ICONS.copy}<span>Copy list</span></button>
          <span class="cb-shop-source${priced ? '' : ' is-warn'}">${source}</span>
        </div>
      </div>
    </div>
    ${priced ? `<div class="cb-shop-cols" aria-hidden="true"><span></span><span>Item</span>${_stores().map(s => `<span>${esc(s.name)}</span>`).join('')}</div>` : ''}
    ${toBuy ? '' : '<p class="cb-shop-none">Everything is already at home.</p>'}`;
}

function _storeCellHTML(it, store) {
  const mt = (it.stores && it.stores[store.id]) || { status: 'none' };
  const busy = _busyCells.has(`${it.id}:${store.id}`);
  const canChange = (mt.alternatives || []).length > 0 || mt.chosen;
  const change = canChange
    ? `<button class="cb-link cb-change" type="button" data-act="change" data-id="${esc(it.id)}" data-store="${esc(store.id)}" ${_k('change', it.id, store.id)} aria-haspopup="menu" aria-label="Choose another ${esc(store.name)} product for ${esc(it.name)}"${busy ? ' disabled' : ''}>change</button>`
    : '';
  if (mt.status === 'none' || !mt.product) {
    return `
      <div class="cb-store is-none${busy ? ' is-busy' : ''}">
        <div class="cb-store-name">${esc(store.name)}</div>
        <div class="cb-store-main"><span class="cb-store-missing">not found</span></div>
        ${change ? `<div class="cb-store-sub">${change}</div>` : ''}
      </div>`;
  }
  const url = safeUrl(mt.url);
  const product = url
    ? `<a class="cb-store-product" href="${esc(url)}" target="_blank" rel="noopener noreferrer" title="${esc(mt.product)}">${esc(mt.product)}</a>`
    : `<span class="cb-store-product" title="${esc(mt.product)}">${esc(mt.product)}</span>`;
  const notes = (mt.notes || []).join(' · ') || 'An approximate match';
  const approx = mt.status === 'approximate'
    ? `<button class="cb-approx" type="button" data-act="notes" data-notes="${esc(notes)}" title="${esc(notes)}" aria-label="Approximate: ${esc(notes)}">≈</button>`
    : '';
  const packs = Number(mt.packs) || 1;
  const size = [mt.size, packs > 1 ? `× ${packs}` : ''].filter(Boolean).join(' ');
  const each = packs > 1 ? ` title="${esc(`${packs} × ${fmtEuro(mt.price)}`)}"` : '';
  return `
    <div class="cb-store${busy ? ' is-busy' : ''}">
      <div class="cb-store-name">${esc(store.name)}</div>
      <div class="cb-store-main">${approx}${product}<span class="cb-store-price"${each}>${esc(fmtEuro(mt.pay))}</span></div>
      <div class="cb-store-sub">${size ? `<span>${esc(size)}</span>` : ''}${mt.chosen ? '<span class="cb-store-own">your choice</span>' : ''}${change}</div>
    </div>`;
}

function _itemHTML(it, priced) {
  const amount = _amountLabel(it);
  const label = it.have ? `Put ${it.name} back on the list` : `${it.name} is already at home`;
  return `
    <div class="cb-item${it.have ? ' is-have' : ''}">
      <button class="cb-check${it.have ? ' is-on' : ''}" type="button" data-act="have" data-id="${esc(it.id)}" ${_k('have', it.id)} aria-pressed="${it.have ? 'true' : 'false'}" title="${esc(label)}" aria-label="${esc(label)}"${_busyItems.has(it.id) ? ' disabled' : ''}>${ICONS.check}</button>
      <div class="cb-item-info">
        <div class="cb-item-name">${esc(it.name)}${amount ? `<span class="cb-item-amount"> · ${esc(amount)}</span>` : ''}${it.pantry ? '<span class="cb-tag cb-tag-soft">pantry</span>' : ''}</div>
        ${(it.used_in || []).length ? `<div class="cb-item-for" title="${esc(`For ${it.used_in.join(', ')}`)}">${esc(it.used_in.join(' · '))}</div>` : ''}
      </div>
      ${priced ? _stores().map(s => _storeCellHTML(it, s)).join('') : ''}
    </div>`;
}

function _renderShop() {
  const m = _data.menu;
  const shop = m && m.shopping;
  const sec = _el('cb-shop');
  sec.hidden = !shop;
  if (!shop) return;
  const items = shop.items || [];
  const priced = (shop.totals || []).some(t => t.priced > 0);
  sec.classList.toggle('is-unpriced', !priced);
  sec.style.setProperty('--stores', String(Math.max(1, _stores().length)));
  const home = items.filter(i => i.have);
  _draw('cb-shop-head', [m.id, shop.totals, shop.budget, shop.prices_updated_at, _stores(), _prices().status, items.length, home.length, (m.meals || []).map(x => !!x.swapping)], () => _shopHeadHTML(m, shop, priced));
  const entry = (it) => ({
    key: `item:${it.id}`,
    sig: JSON.stringify([it, priced, _stores(), _busyItems.has(it.id), _stores().map(s => _busyCells.has(`${it.id}:${s.id}`))]),
    html: () => _itemHTML(it, priced),
  });
  _drawList(_el('cb-shop-buy'), items.filter(i => !i.have).map(entry));
  _drawList(_el('cb-shop-home-list'), home.map(entry));
  _el('cb-shop-home').hidden = !home.length;
  _el('cb-shop-home-title').textContent = `Already at home (${home.length})`;
}

function _findItem(id) {
  const shop = _data.menu && _data.menu.shopping;
  return shop ? (shop.items || []).find(i => i.id === id) : null;
}

// Puts the answer of a list change in place: the item, the totals, the budget.
function _applyShop(menuId, r) {
  const m = _data.menu;
  if (!m || m.id !== menuId || !m.shopping || !r) return;
  if (r.item) {
    const at = m.shopping.items.findIndex(i => i.id === r.item.id);
    if (at >= 0) m.shopping.items[at] = r.item;
  }
  if (Array.isArray(r.totals)) m.shopping.totals = r.totals;
  if ('budget' in r) m.shopping.budget = r.budget;
}

async function _shopRequest(run) {
  _shopRev++;
  if (_shopBusy > 0) _shopOverlap = true;
  _shopBusy++;
  try {
    await run();
  } finally {
    _shopBusy--;
    _shopRev++;
    _renderShop();
    // Two answers may have crossed; the server knows the real totals.
    if (!_shopBusy && _shopOverlap) { _shopOverlap = false; _reload(); }
  }
}

function _toggleHave(id) {
  const m = _data.menu;
  const it = _findItem(id);
  if (!it || _busyItems.has(id)) return;
  const was = !!it.have;
  it.have = !was;
  _busyItems.add(id);
  if (!was && !_homeOpen) toast(`${it.name} moved to “Already at home”.`);
  _shopRequest(async () => {
    _renderShop();
    try {
      _applyShop(m.id, await _send('PUT', `/menus/${encodeURIComponent(m.id)}/items/${encodeURIComponent(id)}`, { have: !was }));
    } catch (e) {
      const now = _findItem(id);
      if (now) now.have = was;
      toast(`Could not update “${it.name}”: ${e.message}`);
    } finally {
      _busyItems.delete(id);
    }
  });
}

function _chooseProduct(id, storeId, key) {
  const m = _data.menu;
  const it = _findItem(id);
  const cell = `${id}:${storeId}`;
  if (!it || _busyCells.has(cell)) return;
  _busyCells.add(cell);
  _shopRequest(async () => {
    _renderShop();
    try {
      _applyShop(m.id, await _send('PUT', `/menus/${encodeURIComponent(m.id)}/items/${encodeURIComponent(id)}/product`, { store: storeId, key }));
    } catch (e) {
      toast(`Could not change the product: ${e.message}`);
    } finally {
      _busyCells.delete(cell);
    }
  });
}

function _showAlternatives(anchor) {
  const it = _findItem(anchor.dataset.id);
  const store = _stores().find(s => s.id === anchor.dataset.store);
  const mt = it && store && it.stores && it.stores[store.id];
  if (!mt) return;
  const isCurrent = (a) => (mt.url && a.key && mt.url.endsWith(a.key)) || (a.product === mt.product && a.size === mt.size && a.price === mt.price);
  const items = [{
    name: 'Automatic', sub: 'The best match, picked for you', checked: !mt.chosen,
    onClick: () => { if (mt.chosen) _chooseProduct(it.id, store.id, ''); },
  }];
  for (const a of mt.alternatives || []) {
    const current = isCurrent(a);
    items.push({
      name: a.product, sub: [a.size, current && !mt.chosen ? 'picked now' : ''].filter(Boolean).join(' · '), price: fmtEuro(a.price),
      checked: !!mt.chosen && current,
      onClick: () => { if (!(mt.chosen && current)) _chooseProduct(it.id, store.id, a.key); },
    });
  }
  _showMenu(anchor, items, `${store.name} products for ${it.name}`);
}

function _copyText() {
  const shop = _data.menu && _data.menu.shopping;
  if (!shop) return '';
  return shop.items.filter(i => !i.have).map(i => {
    const amount = _amountLabel(i);
    return amount ? `${i.name} (${amount})` : i.name;
  }).join('\n');
}

async function _copyList() {
  const text = _copyText();
  if (!text) return;
  let done = false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      done = true;
    }
  } catch { /* not allowed here: fall back to the old way */ }
  if (!done) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.className = 'cb-copy-buffer';
    document.body.appendChild(ta);
    ta.select();
    try { done = document.execCommand('copy'); } catch { done = false; }
    ta.remove();
  }
  toast(done ? 'Copied' : 'Could not copy the list.');
}

// ── A good fit for your kitchen ──

function _fitWanted() {
  const s = _saved || {};
  return JSON.stringify([s.people, s.allergies, s.meats, s.appliances, _recipes().status, _recipes().synced_at, _data.today]);
}

// Fetches the grid again when the saved profile (or the catalogue) changed.
function _syncFit() {
  if (_data.menu || _recipes().status !== 'ready' || _profileUnsaved()) return;
  const key = _fitWanted();
  if (key === _fitKey) return;
  _fitKey = key;
  _fitLoading = true;
  const seq = ++_fitSeq;
  api(`/recipes?limit=${FIT_LIMIT}`).then((r) => {
    if (seq !== _fitSeq) return;
    _fit = r;
    _fitError = '';
  }).catch((e) => {
    if (seq !== _fitSeq) return;
    _fitError = e.message || 'Unknown error';
    _fitKey = '';
  }).finally(() => {
    if (seq !== _fitSeq) return;
    _fitLoading = false;
    _renderFit();
  });
}

function _emptyHTML(icon, title, msg, action = '') {
  return `
    <div class="cb-empty">
      ${ICONS.at(icon, 40, 1.5)}
      <div class="cb-empty-title">${esc(title)}</div>
      <div class="cb-empty-msg">${esc(msg)}</div>
      ${action}
    </div>`;
}

function _renderFit() {
  const sec = _el('cb-fit');
  sec.hidden = !!_data.menu;
  if (_data.menu) return;
  const rec = _recipes();
  const people = (_saved || _data.profile).people;
  const ready = rec.status === 'ready';
  const count = ready && _fit ? _fit.count : null;
  _draw('cb-fit-head', [ready, count, people], () => `
    <div class="cb-section-head">
      <h2 class="cb-section-title">A good fit for your kitchen${count != null ? `<span class="cb-section-count">${esc(count)}</span>` : ''}</h2>
      <p class="cb-section-sub">Dinners for ${esc(people)}, with your appliances and preferences in mind.</p>
    </div>`);

  const grid = _el('cb-fit-grid');
  const stale = ready && (_profileUnsaved() || _fitLoading || _fitWanted() !== _fitKey);
  grid.classList.toggle('is-stale', stale && !!_fit);
  let items;
  if (rec.status === 'failed') {
    items = [{ key: 'empty', sig: 'failed', html: () => _emptyHTML('alert', 'No recipes yet', 'The recipe catalogue could not be fetched. Try again from the status at the top of the page.') }];
  } else if (!ready || (!_fit && !_fitError)) {
    items = [0, 1, 2, 3].map(i => ({ key: `ghost:${i}`, sig: 'ghost', html: () => '<article class="cb-meal is-ghost" aria-hidden="true"><div class="cb-meal-media cb-shimmer"></div><div class="cb-meal-body"><span class="cb-shimmer cb-ghost-line" style="width: 78%"></span><span class="cb-shimmer cb-ghost-line is-thin" style="width: 52%"></span></div></article>' }));
  } else if (!_fit) {
    items = [{ key: 'empty', sig: `error:${_fitError}`, html: () => _emptyHTML('alert', 'The recipes could not be loaded', sentence(_fitError)) }];
  } else if (!(_fit.recipes || []).length) {
    items = [{ key: 'empty', sig: 'none', html: () => _emptyHTML('utensils', 'No recipe fits these choices', 'Relax an allergy, a meat or an appliance and dinners show up here.') }];
  } else {
    items = _fit.recipes.map(r => ({ key: `fit:${r.id}`, sig: JSON.stringify([r, people, _list('appliances')]), html: () => _fitCardHTML(r, people) }));
  }
  _drawList(grid, items);
}

// ── Render ──

function _render() {
  const root = _el('cb-body');
  if (!_data) {
    root.innerHTML = `
      <div class="cb-error-state">
        <div class="cb-error-title">Could not load the cookbook</div>
        <div class="cb-error-msg">${esc(_loadError || 'Unknown error.')}</div>
        <button class="cb-btn cb-btn-primary" type="button" data-act="retry">Retry</button>
      </div>`;
    return;
  }
  if (!_shellReady) {
    _sigs.clear();
    root.innerHTML = _shellHTML();
    _shellReady = true;
    _mountKitchen();
  }
  _syncPlan();
  _renderStatus();
  _renderKitchen();
  _renderPrefs();
  _renderPlan();
  _renderMenu();
  _renderShop();
  _syncFit();
  _renderFit();
}

// The clock of a menu in the making, without asking the server.
function _tick() {
  const el = _el('cb-elapsed');
  if (el) el.textContent = fmtElapsed(el.dataset.since);
}

// ── Dropdown menu ──

function _closeMenus() {
  document.querySelectorAll('.cb-dropdown').forEach(d => d.remove());
}

function _showMenu(anchor, items, label) {
  _closeMenus();
  const dropdown = document.createElement('div');
  dropdown.className = 'cb-dropdown';
  dropdown.setAttribute('role', 'menu');
  dropdown.setAttribute('aria-label', label);
  for (const { name, sub, price, checked, onClick } of items) {
    const it = document.createElement('button');
    it.type = 'button';
    it.className = 'dropdown-item-compact' + (checked ? ' dropdown-item-active' : '');
    it.setAttribute('role', 'menuitemradio');
    it.setAttribute('aria-checked', checked ? 'true' : 'false');
    it.innerHTML = `
      <span class="dropdown-icon">${checked ? ICONS.check : ''}</span>
      <span class="cb-alt-text"><span class="cb-alt-name">${esc(name)}</span>${sub ? `<span class="cb-alt-sub">${esc(sub)}</span>` : ''}</span>
      ${price ? `<span class="cb-alt-price">${esc(price)}</span>` : ''}`;
    it.addEventListener('click', (e) => { e.stopPropagation(); close(); onClick(); });
    dropdown.appendChild(it);
  }
  document.body.appendChild(dropdown);

  const rect = anchor.getBoundingClientRect();
  const r = dropdown.getBoundingClientRect();
  const margin = 8;
  let left = rect.left;
  if (left + r.width > window.innerWidth - margin) left = window.innerWidth - margin - r.width;
  if (left < margin) left = margin;
  let top = rect.bottom + 4;
  if (top + r.height > window.innerHeight - margin) top = Math.max(margin, rect.top - 4 - r.height);
  dropdown.style.left = `${left}px`;
  dropdown.style.top = `${top}px`;

  const buttons = [...dropdown.querySelectorAll('button')];
  const close = (refocus = false) => {
    dropdown.remove();
    document.removeEventListener('click', dismiss, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', dismiss);
    document.removeEventListener('scroll', dismiss, true);
    if (refocus && document.body.contains(anchor)) anchor.focus({ preventScroll: true });
  };
  const dismiss = (e) => {
    if (e.type === 'click' && (dropdown.contains(e.target) || anchor.contains(e.target))) return;
    if (e.type === 'scroll' && dropdown.contains(e.target)) return;
    close();
  };
  const onKey = (e) => {
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close(true); return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const at = buttons.indexOf(document.activeElement);
    buttons[(at + (e.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length].focus();
  };
  (buttons.find(b => b.getAttribute('aria-checked') === 'true') || buttons[0])?.focus({ preventScroll: true });
  setTimeout(() => {
    if (!document.body.contains(dropdown)) return;
    document.addEventListener('click', dismiss, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', dismiss);
    document.addEventListener('scroll', dismiss, true);
  }, 0);
}

// ── Recipe detail ──

// A windowed overlay. Returns { overlay, body, close }.
function _openWindow({ id, title, bodyHTML, onClose }) {
  document.getElementById(id)?.remove();
  const opener = document.activeElement;
  const overlay = document.createElement('div');
  overlay.id = id;
  overlay.className = 'cb-overlay';
  overlay.innerHTML = `
    <div class="cb-window cb-panel-window" role="dialog" aria-modal="true" aria-label="${esc(title)}">
      <div class="cb-window-header">
        <h4>${esc(title)}</h4>
        <button class="close-btn" type="button" data-close title="Close" aria-label="Close"></button>
      </div>
      <div class="cb-panel-body">${bodyHTML}</div>
    </div>`;
  const onKey = (e) => {
    if (e.key !== 'Escape' || !document.body.contains(overlay)) return;
    if (document.querySelector('.cb-dropdown')) return; // an open menu handles its own Escape
    close();
  };
  const close = () => {
    overlay.remove();
    document.removeEventListener('keydown', onKey);
    onClose?.();
    if (opener && document.body.contains(opener)) opener.focus({ preventScroll: true });
  };
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  overlay.querySelector('[data-close]').addEventListener('click', close);
  document.addEventListener('keydown', onKey);
  document.body.appendChild(overlay);
  overlay.querySelector('[data-close]').focus({ preventScroll: true });
  return { overlay, body: overlay.querySelector('.cb-panel-body'), close };
}

function _knownCard(id) {
  const meals = (_data.menu && _data.menu.meals) || [];
  const hit = meals.find(x => x.recipe && x.recipe.id === id);
  if (hit) return hit.recipe;
  return ((_fit && _fit.recipes) || []).find(r => r.id === id) || null;
}

function _allergensHTML(list) {
  const mine = new Set(_data.profile.allergies || []);
  const rows = LEVELS.map(({ id, label }) => {
    const hits = (list || []).filter(a => a.level === id);
    if (!hits.length) return '';
    return `
      <div class="cb-rd-allergen-row">
        <span class="cb-rd-level">${label}</span>
        <span class="cb-rd-allergen-list">${hits.map(a => `<span class="cb-tag${mine.has(a.id) ? ' cb-tag-hot' : ''}"${mine.has(a.id) ? ' title="One of your household’s allergies"' : ''}>${esc(a.label)}${a.because ? `<small> (${esc(a.because)})</small>` : ''}</span>`).join('')}</span>
      </div>`;
  }).join('');
  return rows ? `<div class="cb-rd-allergens">${rows}</div>` : '<p class="cb-rd-quiet">No allergens were recognised in this recipe. Check the labels all the same.</p>';
}

function _recipeHTML(card, detail, state) {
  const r = { ...(card || {}), ...(detail || {}) };
  const chips = [];
  if (r.cuisine) chips.push(`<span class="cb-tag">${esc(r.cuisine)}</span>`);
  if (r.time_label) chips.push(`<span class="cb-tag">${ICONS.clock}${esc(r.time_label)}</span>`);
  const dots = _dotsHTML(r.difficulty);
  if (dots) chips.push(`<span class="cb-tag">Difficulty ${dots}</span>`);
  if (detail && detail.people) chips.push(`<span class="cb-tag cb-tag-hot">${ICONS.users}for ${esc(detail.people)}</span>`);
  if (r.cost != null) chips.push(`<span class="cb-tag" title="Estimated cost of the ingredients used">≈ ${esc(fmtEuroRound(r.cost))}</span>`);

  let rest;
  if (state === 'loading') {
    rest = '<div class="cb-loading"><div class="spinner"></div></div>';
  } else if (state === 'error') {
    rest = `<div class="cb-rd-error"><p>${esc(sentence(detail && detail.error))}</p><button class="cb-btn cb-btn-primary" type="button" data-retry>Try again</button></div>`;
  } else {
    const source = safeUrl(detail.source_url);
    const video = safeUrl(detail.video_url);
    rest = `
      <h5 class="cb-rd-h">Ingredients</h5>
      <ul class="cb-rd-ingredients">
        ${(detail.ingredients || []).map(i => `<li${i.original ? ` title="As written: ${esc(i.original)}"` : ''}><span class="cb-rd-amount">${esc(i.amount || i.original || '')}</span><span>${esc(i.name)}</span></li>`).join('')}
      </ul>
      <h5 class="cb-rd-h">Method</h5>
      <ol class="cb-rd-steps">${(detail.steps || []).map(s => `<li>${esc(s)}</li>`).join('')}</ol>
      ${source || video ? `
        <div class="cb-rd-links">
          ${source ? `<a class="cb-btn" href="${esc(source)}" target="_blank" rel="noopener noreferrer">${ICONS.external}<span>Original recipe</span></a>` : ''}
          ${video ? `<a class="cb-btn" href="${esc(video)}" target="_blank" rel="noopener noreferrer">${ICONS.video}<span>Video</span></a>` : ''}
        </div>` : ''}`;
  }

  return `
    <div class="cb-rd">
      <div class="cb-rd-top">
        <div class="cb-rd-media">${r.id != null ? _mediaHTML({ id: r.id, has_image: r.has_image }) : ''}</div>
        <div class="cb-rd-info">
          <h3 class="cb-rd-title">${esc(r.title || 'Recipe')}</h3>
          ${chips.length ? `<div class="cb-rd-chips">${chips.join('')}</div>` : ''}
          ${detail && detail.servings_assumed && detail.servings ? `<p class="cb-rd-quiet">Amounts are scaled from a recipe for about ${esc(detail.servings)}.</p>` : ''}
          ${state === 'ready' ? _allergensHTML(detail.allergens) : ''}
          ${state === 'ready' && (detail.notes || []).length ? `<ul class="cb-rd-notes">${detail.notes.map(n => `<li>${esc(n)}</li>`).join('')}</ul>` : ''}
        </div>
      </div>
      ${rest}
    </div>`;
}

function _openRecipe(id, people) {
  const card = _knownCard(id);
  const win = _openWindow({ id: 'cb-recipe', title: 'Recipe', bodyHTML: _recipeHTML(card || { id }, null, 'loading') });
  const query = people ? `?people=${encodeURIComponent(people)}` : '';
  const load = async () => {
    try {
      const detail = await api(`/recipes/${encodeURIComponent(id)}${query}`);
      if (!document.body.contains(win.overlay)) return;
      win.body.innerHTML = _recipeHTML(card, detail, 'ready');
    } catch (e) {
      if (!document.body.contains(win.overlay)) return;
      win.body.innerHTML = _recipeHTML(card || { id }, { error: e.message }, 'error');
      win.body.querySelector('[data-retry]').addEventListener('click', () => {
        win.body.innerHTML = _recipeHTML(card || { id }, null, 'loading');
        load();
      });
    }
  };
  load();
}

// ── Theme ──

function _isLight() { return document.documentElement.classList.contains('light'); }

function _setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  try { localStorage.setItem('cookbook-theme', light ? 'light' : 'dark'); } catch { /* private mode */ }
  const btn = _el('cb-theme-toggle');
  if (btn) { btn.innerHTML = light ? ICONS.moon : ICONS.sun; btn.title = light ? 'Switch to dark theme' : 'Switch to light theme'; }
  _updateKitchen({ light });
}

// ── Init ──

function _onClick(e) {
  const act = e.target.closest('[data-act]');
  if (!act || act.disabled) return;
  const d = act.dataset;
  switch (d.act) {
    case 'retry': _reload(); break;
    case 'sync': _syncRecipes(); break;
    case 'appliance': _toggle('appliances', d.id); break;
    case 'allergen': _toggle('allergies', d.id); break;
    case 'meat': _toggle('meats', d.id); break;
    case 'meats-all': _toggleAllMeats(); break;
    case 'people': _stepPeople(Number(d.step)); break;
    case 'day':
      if (_plan.days.has(d.date)) _plan.days.delete(d.date); else _plan.days.add(d.date);
      _plan.touched.days = true;
      _renderPlan();
      break;
    case 'days-all':
    case 'days-none':
      _plan.days = new Set(d.act === 'days-all' ? _offeredDates() : []);
      _plan.touched.days = true;
      _renderPlan();
      break;
    case 'retry-menu': _retryMenu(); break;
    case 'recipe': _openRecipe(d.id, d.people); break;
    case 'swap': _swap(d.date); break;
    case 'have': _toggleHave(d.id); break;
    case 'change': _showAlternatives(act); break;
    case 'notes': toast(d.notes); break;
    case 'copy': _copyList(); break;
  }
}

async function init() {
  let light = false;
  try { light = localStorage.getItem('cookbook-theme') === 'light'; } catch { /* ignore */ }
  _setTheme(light);
  _el('cb-theme-toggle')?.addEventListener('click', () => _setTheme(!_isLight()));

  const root = _el('cb-body');
  root.addEventListener('click', _onClick);
  root.addEventListener('submit', (e) => { e.preventDefault(); if (e.target.id === 'cb-plan') _submitPlan(); });
  root.addEventListener('input', (e) => {
    if (e.target.id === 'cb-budget') _plan.touched.budget = true;
    else if (e.target.id === 'cb-notes') _plan.touched.notes = true;
    else return;
    _renderPlan();
  });
  // Leaving the field settles the budget on the whole euros that will be sent.
  root.addEventListener('change', (e) => {
    if (e.target.id !== 'cb-budget' || !_data) return;
    const n = _planBudget();
    if (n != null) e.target.value = String(n);
    _renderPlan();
  });
  // "toggle" and "error" do not bubble, hence the capture phase.
  root.addEventListener('toggle', (e) => {
    if (e.target.id !== 'cb-shop-home') return;
    _homeOpen = e.target.open;
    try { localStorage.setItem('cookbook-home-open', _homeOpen ? '1' : '0'); } catch { /* private mode */ }
  }, true);
  document.addEventListener('error', (e) => {
    if (e.target instanceof HTMLImageElement && e.target.classList.contains('cb-img')) e.target.remove();
  }, true);

  document.addEventListener('visibilitychange', () => { if (!document.hidden) _reload(); });
  setInterval(_tick, 1000);
  await _reload();
}

init();
