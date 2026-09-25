/**
 * Overview module — one page for today and the coming days: the LLM-written
 * briefing on top, then today's events, what is coming up, open tasks and
 * upcoming deadlines, backed by the FastAPI service under /api/overview.
 */

import {
  ICONS, esc, clock, fmtDateLong, dayLabel, daysBetween, inDays, fmtTimeAgo, greeting,
} from './utils.js';

const API = (window.OVERVIEW_BASE || '') + '/api/overview';
const REFRESH_MS = 5 * 60 * 1000;   // lists, when nothing is happening
const PENDING_POLL_MS = 8 * 1000;   // while the model is writing
const CLOCK_MS = 30 * 1000;         // re-mark past/current events
const SHOW_EVENTS = 8;
const SHOW_TASKS = 8;
const SHOW_DEADLINES = 8;

// ── State ──

let _data = null;
let _loadError = null;
let _regenBusy = false;
let _pollTimer = null;

// ── Toast ──

let _toastTimer = null;
function toast(msg) {
  let el = document.getElementById('ov-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'ov-toast';
    el.className = 'ov-toast';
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

async function _load(fresh = false) {
  try {
    _data = await api(fresh ? '?fresh=1' : '');
    _loadError = null;
  } catch (e) {
    console.error('Overview: failed to load', e);
    _loadError = e.message || 'Could not reach the overview service.';
  }
}

async function _reload(fresh = false) {
  await _load(fresh);
  _render();
  _schedulePoll();
}

// While the briefing is being written, poll often; otherwise rarely.
function _schedulePoll() {
  clearTimeout(_pollTimer);
  const b = _data && _data.briefing;
  const busy = _data && (_data.generating || (b && b.status === 'pending'));
  _pollTimer = setTimeout(() => { if (!document.hidden) _reload(); else _schedulePoll(); }, busy ? PENDING_POLL_MS : REFRESH_MS);
}

// ── Links to the other services ──

// Inside the home dashboard, switching the sidebar beats opening a new tab.
function _openService(slug, href) {
  try {
    if (window.top !== window && window.top.location.hash !== undefined) {
      window.top.location.hash = `#${slug}`;
      return;
    }
  } catch { /* cross-origin top: fall through */ }
  window.open(href, '_blank', 'noopener');
}

function _linkHTML(slug, href, label) {
  return `<a class="ov-card-link" href="${esc(href)}" data-open="${esc(slug)}">${esc(label)} →</a>`;
}

// ── Hero ──

// A one-line error as a sentence: capitalised, ending in a full stop.
function sentence(s) {
  s = String(s || '').trim();
  if (!s) return '';
  s = s[0].toUpperCase() + s.slice(1);
  return /[.!?]$/.test(s) ? s : s + '.';
}

function _heroHTML() {
  const d = _data;
  const b = d.briefing;
  const now = new Date(d.now);
  const hour = isNaN(now) ? new Date().getHours() : now.getHours();
  const writing = d.generating || (b && b.status === 'pending');
  const hasText = !!(b && b.has_text);

  let status = '';
  if (writing) {
    status = `<span class="ov-hero-status"><span class="spinner"></span>${hasText ? 'Updating the summary…' : 'Writing today’s summary…'}</span>`;
  } else if (b && b.status === 'failed') {
    status = `<span class="ov-hero-status is-error" title="${esc(b.error)}">${ICONS.alert} ${hasText ? 'Update failed' : 'Could not write the summary'}</span>`;
  } else if (b && b.status === 'ready' && b.generated_at) {
    status = `<span class="ov-hero-status" title="Written by ${esc(b.model || 'the local model')}">Written ${esc(fmtTimeAgo(b.generated_at))}</span>`;
  }

  let body;
  if (hasText) {
    body = `
      <h1 class="ov-hero-title">${esc(b.title || greeting(hour))}</h1>
      <div class="ov-hero-cols">
        <div class="ov-hero-text">
          <p class="ov-hero-summary">${esc(b.summary)}</p>
          ${b.week_ahead ? `<p class="ov-hero-week">${esc(b.week_ahead)}</p>` : ''}
        </div>
        ${b.quote ? `<blockquote class="ov-hero-quote">“${esc(b.quote)}”${b.quote_author ? `<cite>${esc(b.quote_author)}</cite>` : ''}</blockquote>` : ''}
      </div>`;
  } else if (writing) {
    body = `
      <h1 class="ov-hero-title is-fallback">${esc(greeting(hour))}</h1>
      <div class="ov-shimmer" aria-hidden="true"><span></span><span></span><span></span></div>
      <p class="ov-hero-empty">The local model is writing today’s summary. On a CPU this takes a minute or two; the lists below are already live.</p>`;
  } else if (b && b.status === 'failed') {
    body = `
      <h1 class="ov-hero-title is-fallback">${esc(greeting(hour))}</h1>
      <p class="ov-hero-empty"><strong>The summary could not be written.</strong> ${esc(sentence(b.error || 'Unknown error'))}${b.attempts >= 8 ? '' : ' It will be retried automatically.'}</p>
      <div class="ov-hero-actions"><button class="ov-btn ov-btn-primary" type="button" data-act="regen">Try again</button></div>`;
  } else {
    const at = String(d.seed_hour).padStart(2, '0') + ':00';
    body = `
      <h1 class="ov-hero-title is-fallback">${esc(greeting(hour))}</h1>
      <p class="ov-hero-empty">Today’s summary is written at ${esc(at)}. The lists below are live already.</p>
      <div class="ov-hero-actions"><button class="ov-btn" type="button" data-act="regen">Write it now</button></div>`;
  }

  return `
    <section class="ov-hero" aria-label="Today’s briefing">
      <div class="ov-hero-top">
        <span class="ov-hero-date">${esc(fmtDateLong(d.today))}</span>
        <span class="ov-hero-clock" id="ov-clock">${esc(clock(d.now))}</span>
        ${status}
      </div>
      ${body}
    </section>`;
}

// ── Cards ──

function _cardHTML({ icon, name, count, link, note, body }) {
  return `
    <section class="ov-card">
      <div class="ov-card-head">
        <span class="ov-card-icon">${icon}</span>
        <span class="ov-card-name">${esc(name)}</span>
        ${count ? `<span class="ov-card-count">${esc(count)}</span>` : ''}
        ${link || ''}
      </div>
      ${note ? `<div class="ov-card-note">${note}</div>` : ''}
      <div class="ov-card-body">${body}</div>
    </section>`;
}

function _emptyHTML(icon, title, msg, down = false) {
  return `
    <div class="ov-empty${down ? ' is-down' : ''}">
      ${ICONS.big(icon)}
      <div class="ov-empty-title">${esc(title)}</div>
      ${msg ? `<div class="ov-empty-msg">${esc(msg)}</div>` : ''}
    </div>`;
}

function _downHTML(source) {
  const s = _data[source];
  const name = source === 'calendar' ? 'The calendar' : 'The tasks service';
  return _emptyHTML('alert', `${name} is not answering`, `It ${s.error || 'could not be reached'}. It may still be starting up.`, true);
}

function _moreHTML(total, shown, what) {
  return total > shown ? `<div class="ov-more">+ ${total - shown} more ${what}</div>` : '';
}

// One event row. ``mode`` decides the time column: today's list shows
// start/end, grouped lists show just the start.
function _eventHTML(e, nowMs, mode = 'today') {
  const start = new Date(e.start).getTime();
  const end = new Date(e.end).getTime();
  const isPast = mode === 'today' && end <= nowMs;
  const isNow = mode === 'today' && start <= nowMs && nowMs < end && !e.all_day;
  let time;
  if (e.all_day) {
    const days = daysBetween(e.date, e.end_date);
    time = days > 0 && mode === 'today' && e.end_date > _data.today ? `All day<small>until ${esc(dayLabel(e.end_date, _data.today))}</small>` : 'All day';
  } else if (mode === 'today') {
    time = `${esc(clock(e.start))}<small>${esc(clock(e.end))}</small>`;
  } else {
    time = esc(clock(e.start));
  }
  const meta = [e.location, e.calendar].filter(Boolean).map(esc).join(' · ');
  return `
    <div class="ov-ev${isPast ? ' is-past' : ''}${isNow ? ' is-now' : ''}" data-start="${esc(e.start)}" data-end="${esc(e.end)}" data-allday="${e.all_day ? 1 : 0}">
      <span class="ov-ev-time">${time}</span>
      <span class="ov-ev-dot" style="${e.color ? `--c:${esc(e.color)}` : ''}"></span>
      <span class="ov-ev-info">
        <div class="ov-ev-name">${esc(e.summary)}</div>
        ${meta ? `<div class="ov-ev-meta">${meta}</div>` : ''}
      </span>
      ${isNow ? '<span class="ov-now-tag">Now</span>' : ''}
    </div>`;
}

function _todayCard(nowMs) {
  const d = _data;
  const evs = d.events_today || [];
  const link = _linkHTML('calendar', d.links.calendar, 'Open calendar');
  let body;
  if (!d.calendar.ok) body = _downHTML('calendar');
  else if (!evs.length) body = _emptyHTML('calendar', 'Nothing on the calendar today', 'A clear day. Enjoy it, or fill it in the calendar.');
  else body = evs.slice(0, SHOW_EVENTS).map(e => _eventHTML(e, nowMs, 'today')).join('') + _moreHTML(evs.length, SHOW_EVENTS, 'today');
  const remaining = d.calendar.ok ? evs.filter(e => new Date(e.end).getTime() > nowMs).length : 0;
  return _cardHTML({
    icon: ICONS.calendar, name: 'Today',
    count: evs.length ? (remaining < evs.length ? `${remaining} left` : String(evs.length)) : '',
    link, body,
  });
}

function _upcomingCard(nowMs) {
  const d = _data;
  const evs = d.events_upcoming || [];
  const link = _linkHTML('calendar', d.links.calendar, 'Open calendar');
  let body;
  if (!d.calendar.ok) body = _downHTML('calendar');
  else if (!evs.length) body = _emptyHTML('forward', `Nothing planned for the next ${d.upcoming_days} days`, 'The days ahead are open.');
  else {
    const shown = evs.slice(0, SHOW_EVENTS);
    const groups = new Map();
    for (const e of shown) {
      if (!groups.has(e.date)) groups.set(e.date, []);
      groups.get(e.date).push(e);
    }
    body = [...groups.entries()].map(([date, list]) => `
      <div class="ov-day${daysBetween(d.today, date) === 1 ? ' is-tomorrow' : ''}">
        <div class="ov-day-label">${esc(dayLabel(date, d.today))}<small>${esc(fmtDateLong(date).replace(/^\S+\s/, ''))}</small></div>
        ${list.map(e => _eventHTML(e, nowMs, 'upcoming')).join('')}
      </div>`).join('') + _moreHTML(evs.length, SHOW_EVENTS, `in the next ${d.upcoming_days} days`);
  }
  return _cardHTML({ icon: ICONS.forward, name: 'Coming up', count: evs.length ? String(evs.length) : '', link, body });
}

function _taskHTML(t) {
  const chip = t.is_due
    ? (t.days_until < 0 ? `<span class="ov-chip ov-chip-hot">${esc(inDays(t.days_until))}</span>` : '<span class="ov-chip ov-chip-hot">Ready</span>')
    : (t.due_date ? `<span class="ov-chip">${esc(inDays(t.days_until))}</span>` : '<span class="ov-chip ov-chip-soft">Whenever</span>');
  const bits = [];
  if (t.assignee) bits.push(`<span class="ov-who" style="--c:${esc(t.assignee_color || 'currentColor')}"><span class="ov-dot"></span>${esc(t.assignee)}</span>`);
  if (t.repeats) bits.push(`<span>${ICONS.repeat} repeats</span>`);
  return `
    <div class="ov-task${t.is_due ? ' is-due' : ''}">
      <span class="ov-task-box"></span>
      <span class="ov-task-info">
        <div class="ov-task-name">${esc(t.title)}</div>
        ${bits.length ? `<div class="ov-task-meta">${bits.join('<span>·</span>')}</div>` : ''}
      </span>
      ${chip}
    </div>`;
}

function _tasksCard() {
  const d = _data;
  const tasks = d.open_tasks || [];
  const due = tasks.filter(t => t.is_due).length;
  const link = _linkHTML('tasks', d.links.tasks, 'Open tasks');
  let body;
  if (!d.tasks.ok) body = _downHTML('tasks');
  else if (!tasks.length) body = _emptyHTML('tasks', 'Nothing due right now', 'Every chore is on schedule.');
  else body = tasks.slice(0, SHOW_TASKS).map(_taskHTML).join('') + _moreHTML(tasks.length, SHOW_TASKS, 'open');
  return _cardHTML({
    icon: ICONS.tasks, name: 'Open tasks',
    count: tasks.length ? (due ? `${due} due` : String(tasks.length)) : '',
    link, body,
  });
}

function _deadlineEventHTML(e) {
  const n = daysBetween(_data.today, e.date);
  return `
    <div class="ov-ev">
      <span class="ov-ev-dot" style="${e.color ? `--c:${esc(e.color)}` : '--c:var(--gold)'}"></span>
      <span class="ov-ev-info">
        <div class="ov-ev-name">${esc(e.summary)}</div>
        <div class="ov-ev-meta">${esc(fmtDateLong(e.date))}${e.location ? ` · ${esc(e.location)}` : ''}</div>
      </span>
      <span class="ov-chip${n <= 3 ? ' ov-chip-hot' : ' ov-chip-deadline'}">${esc(n === 0 ? 'Today' : inDays(n))}</span>
    </div>`;
}

function _deadlineTaskHTML(t) {
  const n = t.days_until;
  return `
    <div class="ov-task">
      <span class="ov-task-box"></span>
      <span class="ov-task-info">
        <div class="ov-task-name">${esc(t.title)}</div>
        <div class="ov-task-meta">${esc(fmtDateLong(t.due_date))}${t.assignee ? `<span>·</span><span class="ov-who" style="--c:${esc(t.assignee_color || 'currentColor')}"><span class="ov-dot"></span>${esc(t.assignee)}</span>` : ''}</div>
      </span>
      <span class="ov-chip${n <= 3 ? ' ov-chip-hot' : ''}">${esc(inDays(n))}</span>
    </div>`;
}

function _deadlinesCard() {
  const d = _data;
  const items = [
    ...(d.calendar.ok ? (d.deadlines || []).map(e => ({ date: e.date, html: _deadlineEventHTML(e) })) : []),
    ...(d.tasks.ok ? (d.upcoming_tasks || []).map(t => ({ date: t.due_date, html: _deadlineTaskHTML(t) })) : []),
  ].sort((a, b) => a.date < b.date ? -1 : a.date > b.date ? 1 : 0);

  let note = '';
  if (!d.calendar.ok && !d.tasks.ok) note = '';
  else if (!d.calendar.ok) note = `Without the calendar, only task due dates are shown.`;
  else if (!d.tasks.ok) note = `Without the tasks service, only the ${esc(d.deadlines_calendar)} calendar is shown.`;

  let body;
  if (!d.calendar.ok && !d.tasks.ok) body = _emptyHTML('alert', 'Nothing to show', 'Neither the calendar nor the tasks service is answering.', true);
  else if (!items.length) body = _emptyHTML('flag', `No deadlines in the next ${d.deadline_days} days`, `Dated tasks and the ${d.deadlines_calendar} calendar show up here.`);
  else body = items.slice(0, SHOW_DEADLINES).map(i => i.html).join('') + _moreHTML(items.length, SHOW_DEADLINES, 'coming up');
  return _cardHTML({ icon: ICONS.flag, name: 'Deadlines', count: items.length ? String(items.length) : '', note, body });
}

// ── Render ──

function _render() {
  const root = document.getElementById('ov-body');
  if (!_data) {
    root.innerHTML = `
      <div class="ov-error-state">
        <div class="ov-error-title">Could not load the overview</div>
        <div class="ov-error-msg">${esc(_loadError || 'Unknown error.')}</div>
        <button class="ov-btn ov-btn-primary" type="button" data-act="retry">Retry</button>
      </div>`;
    return;
  }
  const nowMs = Date.now();
  root.innerHTML = `
    ${_heroHTML()}
    <div class="ov-main">
      <div class="ov-grid">
        <div class="ov-cal">
          ${_todayCard(nowMs)}
          ${_upcomingCard(nowMs)}
        </div>
        ${_tasksCard()}
        ${_deadlinesCard()}
      </div>
    </div>`;
  _syncRegenButton();
}

// Re-mark past/current events without re-fetching.
function _tickClock() {
  if (!_data) return;
  const nowMs = Date.now();
  document.querySelectorAll('.ov-ev[data-start]').forEach(el => {
    const start = new Date(el.dataset.start).getTime();
    const end = new Date(el.dataset.end).getTime();
    const allDay = el.dataset.allday === '1';
    el.classList.toggle('is-past', end <= nowMs);
    el.classList.toggle('is-now', !allDay && start <= nowMs && nowMs < end);
  });
  const c = document.getElementById('ov-clock');
  if (c) {
    const n = new Date();
    c.textContent = `${String(n.getHours()).padStart(2, '0')}:${String(n.getMinutes()).padStart(2, '0')}`;
  }
  // A new local day: the whole page is about a different date now.
  const local = new Date();
  const ymd = `${local.getFullYear()}-${String(local.getMonth() + 1).padStart(2, '0')}-${String(local.getDate()).padStart(2, '0')}`;
  if (_data.today && ymd !== _data.today) _reload(true);
}

// ── Regenerate ──

function _syncRegenButton() {
  const btn = document.getElementById('ov-regen');
  if (!btn) return;
  const b = _data && _data.briefing;
  const busy = _regenBusy || !!(_data && (_data.generating || (b && b.status === 'pending')));
  btn.innerHTML = ICONS.refresh;
  btn.classList.toggle('is-busy', busy);
  btn.disabled = busy || !_data;
  btn.title = busy ? 'The summary is being written…' : 'Write a new summary';
}

async function _regenerate() {
  if (_regenBusy) return;
  _regenBusy = true;
  _syncRegenButton();
  try {
    const r = await api('/refresh', { method: 'POST', body: '{}' });
    toast(r.started ? 'Writing a new summary…' : 'A summary is already being written.');
  } catch (e) {
    toast(`Could not start: ${e.message}`);
  } finally {
    _regenBusy = false;
  }
  await _reload();
}

// ── Theme ──

function _isLight() { return document.documentElement.classList.contains('light'); }

function _setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  try { localStorage.setItem('overview-theme', light ? 'light' : 'dark'); } catch { /* private mode */ }
  const btn = document.getElementById('ov-theme-toggle');
  if (btn) { btn.innerHTML = light ? ICONS.moon : ICONS.sun; btn.title = light ? 'Switch to dark theme' : 'Switch to light theme'; }
}

// ── Init ──

async function init() {
  let light = false;
  try { light = localStorage.getItem('overview-theme') === 'light'; } catch { /* ignore */ }
  _setTheme(light);
  document.getElementById('ov-theme-toggle')?.addEventListener('click', () => _setTheme(!_isLight()));
  document.getElementById('ov-regen')?.addEventListener('click', _regenerate);
  _syncRegenButton();

  document.getElementById('ov-body').addEventListener('click', (e) => {
    const link = e.target.closest('a[data-open]');
    if (link) { e.preventDefault(); _openService(link.dataset.open, link.getAttribute('href')); return; }
    const act = e.target.closest('[data-act]');
    if (!act) return;
    if (act.dataset.act === 'regen') _regenerate();
    else if (act.dataset.act === 'retry') _reload(true);
  });

  document.addEventListener('visibilitychange', () => { if (!document.hidden) _reload(); });
  setInterval(_tickClock, CLOCK_MS);
  await _reload();
}

init();
