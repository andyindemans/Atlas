/**
 * Planner module — the week on one page: calendar events and tasks laid out
 * per day and hour, the meal for each day underneath, and below the board
 * every task of the week split into what is done and what is still to do.
 * A click on a free slot adds an event or a task there. Backed by the
 * FastAPI service under /api/planner, which reads (and writes to) the
 * calendar and tasks services and keeps the meals itself.
 */

import {
  ICONS, WEEKDAYS_LONG, WEEKDAYS_SHORT, MON_SHORT, CAL_COLORS, RRULE_OPTIONS, UNITS,
  esc, readableTextColor, dateOf, ds, addDays, clock, hhmm, toMin,
  fmtDayShort, fmtRange, isoWeekNumber, fmtInterval,
} from './utils.js';

const API = (window.PLANNER_BASE || '') + '/api/planner';
const REFRESH_MS = 5 * 60 * 1000;
const CLOCK_MS = 60 * 1000;

const DEFAULT_SCROLL_HOUR = 7;
const ZOOM_MIN = 24, ZOOM_MAX = 96, ZOOM_STEP = 8;
const TASK_SLOT_MIN = 30;
const EV_MIN_PX = 24, TASK_MIN_PX = 24, EV_FULL_PX = 40;
const OVERLAP_MAX_LVL = 4;
const ALLDAY_MIN_PX = 31, ALLDAY_MAX_PX = 112;
const ADD_SNAP_MIN = 30, EVENT_DEFAULT_MIN = 60;

// ── State ──

let _data = null;
let _loadError = null;
let _start = null;             // first day shown, YYYY-MM-DD
let _loadedOn = null;          // the browser's date when the data was fetched
let _refreshTimer = null;
let _editingMeal = null;       // day whose meal is being typed
let _renderDeferred = false;   // data arrived while a meal was typed or an entry added
let _positioned = false;       // initial scroll of the board done
let _composer = null;          // the open "add an event or task" popup
const _busy = new Set();       // item keys with a request in flight

let _addKind = (() => {        // event or task: what was added last
  try { return localStorage.getItem('planner-add-kind') === 'task' ? 'task' : 'event'; } catch { return 'event'; }
})();

let _hourPx = (() => {
  try {
    const v = parseInt(localStorage.getItem('planner-hour-px') || '', 10);
    return Number.isFinite(v) && v >= ZOOM_MIN && v <= ZOOM_MAX ? v : 40;
  } catch { return 40; }
})();

const _weekStartsSunday = (() => {
  try { return localStorage.getItem('cal-week-start') === 'sun'; } catch { return false; }
})();

// ── Toast ──

let _toastTimer = null;
function toast(msg) {
  let el = document.getElementById('pl-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'pl-toast';
    el.className = 'pl-toast';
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

function _weekStartOf(ymd) {
  const d = dateOf(ymd);
  d.setDate(d.getDate() - (_weekStartsSunday ? d.getDay() : (d.getDay() + 6) % 7));
  return ds(d);
}

function _todayLocal() { return ds(new Date()); }

// Returns false when the answer is for a week the user has already left.
async function _load() {
  const start = _start;
  try {
    const data = await api(`/week?start=${start}`);
    if (start !== _start) return false;
    _data = data;
    _loadError = null;
    _loadedOn = _todayLocal();
  } catch (e) {
    if (start !== _start) return false;
    console.error('Planner: failed to load', e);
    _loadError = e.message || 'Could not reach the planner service.';
    if (_data && _data.start !== start) _data = null;
    else if (_data) toast(`Could not refresh: ${_loadError}`);
  }
  return true;
}

function _holdRender() { return !!(_editingMeal || _composer); }

async function _reload() {
  _setRefreshing(true);
  const current = await _load();
  _setRefreshing(false);
  if (!current) return;
  if (_holdRender()) _renderDeferred = true;
  else _render();
  _scheduleRefresh();
}

function _scheduleRefresh() {
  clearTimeout(_refreshTimer);
  _refreshTimer = setTimeout(() => { if (!document.hidden) _reload(); else _scheduleRefresh(); }, REFRESH_MS);
}

function _go(weeks) {
  _start = weeks === 0 ? _weekStartOf(_data?.today || _todayLocal()) : addDays(_start, 7 * weeks);
  document.querySelector('.pl-main')?.classList.add('is-loading');
  _reload();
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

// ── Small helpers ──

function _color(c) {
  return typeof c === 'string' && /^(#[0-9a-f]{3,8}|rgba?\([\d\s.,%]+\))$/i.test(c.trim()) ? c.trim() : '';
}

function _dayLabel(ymd) {
  const t = _data.today;
  if (ymd === t) return 'Today';
  if (ymd === addDays(t, 1)) return 'Tomorrow';
  if (ymd === addDays(t, -1)) return 'Yesterday';
  if (_data.days.includes(ymd)) return WEEKDAYS_LONG[dateOf(ymd).getDay()];
  return fmtDayShort(ymd);
}

// The same, mid-sentence: "done today", "done Monday", "was due Sat 10 Oct".
function _dayPhrase(ymd) {
  const label = _dayLabel(ymd);
  return ['Today', 'Tomorrow', 'Yesterday'].includes(label) ? label.toLowerCase() : label;
}

function _weekday(ymd) { return WEEKDAYS_SHORT[dateOf(ymd).getDay()]; }

// The person ticking things off, as chosen in the tasks service ("I am").
function _me() {
  let id = '';
  try { id = localStorage.getItem('tasks-me') || ''; } catch { /* ignore */ }
  return _data.people.some(p => p.id === id) ? id : '';
}

function _evTime(ev) {
  if (ev.all_day) {
    const last = addDays(ev.end.slice(0, 10), -1);
    return last > ev.start.slice(0, 10) ? `All day, until ${fmtDayShort(last)}` : 'All day';
  }
  const sameDay = ev.start.slice(0, 10) === ev.end.slice(0, 10);
  return sameDay
    ? `${clock(ev.start)}–${clock(ev.end)}`
    : `${_weekday(ev.start.slice(0, 10))} ${clock(ev.start)} – ${_weekday(ev.end.slice(0, 10))} ${clock(ev.end)}`;
}

function _evTooltip(ev) {
  return [ev.summary, _evTime(ev), ev.location, ev.calendar].filter(Boolean).join('\n');
}

function _taskTooltip(it) {
  const lines = [it.title];
  if (it.status === 'done') {
    lines.push(`Done ${_dayPhrase(it.done_date)}${it.done_by ? ` by ${it.done_by}` : ''}`);
    if (it.late) lines.push(`Was due ${fmtDayShort(it.due_date)}`);
  } else if (it.status === 'expected') {
    lines.push(`Expected, if it is done on time until then (repeats ${fmtInterval(it.interval_value, it.interval_unit)} after done)`);
  } else {
    lines.push(`Due ${fmtDayShort(it.due_date)}${it.time ? ` at ${it.time}` : ''}${it.late ? ' (late)' : ''}`);
  }
  if (it.assignee) lines.push(it.assignee);
  return lines.join('\n');
}

function _taskClasses(it) {
  return [`is-${it.status}`, it.late && it.status === 'open' ? 'is-late' : ''].filter(Boolean).join(' ');
}

function _checkHTML(it) {
  if (it.status === 'expected') return `<span class="pl-tk-mark" aria-hidden="true">${ICONS.repeat}</span>`;
  const done = it.status === 'done';
  const usable = !done || it.undoable;
  const label = done ? (it.undoable ? `Undo “${it.title}”` : `“${it.title}” is done`) : `Mark “${it.title}” done`;
  return `<button class="pl-check${done ? ' is-on' : ''}${_busy.has(it.key) ? ' is-busy' : ''}" type="button" data-key="${esc(it.key)}"${usable && !_busy.has(it.key) ? '' : ' disabled'} title="${esc(label)}" aria-label="${esc(label)}">${ICONS.check}</button>`;
}

function _taskStyle(it) {
  const c = _color(it.assignee_color);
  return it.assignee && c ? `--c:${c};` : '';
}

// ── Header ──

function _headerHTML() {
  const d = _data;
  const isThisWeek = d.days.includes(d.today);
  const weekNo = isoWeekNumber(dateOf(d.days[_weekStartsSunday ? 1 : 0]));
  const notes = [];
  if (!d.calendar.ok) notes.push(`The calendar ${d.calendar.error || 'could not be reached'}, so events are missing. It may still be starting up.`);
  if (!d.tasks.ok) notes.push(`The tasks service ${d.tasks.error || 'could not be reached'}, so tasks are missing. It may still be starting up.`);
  return `
    <header class="pl-header">
      <div class="pl-toolbar">
        <div class="pl-toolbar-nav">
          <span class="pl-title">${esc(fmtRange(d.days[0], d.days[6]))}<span class="pl-week-no">W${weekNo}</span></span>
          <span class="pl-step">
            <button class="pl-nav pl-step-btn" type="button" data-act="prev" title="Previous week (←)" aria-label="Previous week">${ICONS.chevronLeft}</button>
            <button class="pl-nav pl-step-btn" type="button" data-act="next" title="Next week (→)" aria-label="Next week">${ICONS.chevronRight}</button>
          </span>
          <button class="pl-nav pl-today-btn" type="button" data-act="this-week"${isThisWeek ? ' disabled' : ''} title="Back to this week (T)">This week</button>
        </div>
        <div class="pl-toolbar-right">
          <span class="pl-legend" aria-hidden="true"><span><i class="pl-legend-ev"></i>Events</span><span><i class="pl-legend-tk"></i>Tasks</span></span>
          <a class="pl-link" href="${esc(d.links.calendar)}" data-open="calendar">Calendar →</a>
          <a class="pl-link" href="${esc(d.links.tasks)}" data-open="tasks">Tasks →</a>
        </div>
      </div>
      ${notes.length ? `<div class="pl-notes">${notes.map(n => `<div class="pl-note">${ICONS.alert}<span>${esc(n)}</span></div>`).join('')}</div>` : ''}
    </header>`;
}

// ── Week board ──

function _layout(list) {
  const pxPerMin = _hourPx / 60;
  const items = list.map(x => {
    const top = x.from * pxPerMin;
    const height = Math.max(x.kind === 'tk' ? TASK_MIN_PX : EV_MIN_PX, (x.to - x.from) * pxPerMin - 2);
    return { ...x, top, height, bottom: top + height };
  }).sort((a, b) => a.top - b.top || b.height - a.height);

  items.forEach((it, i) => {
    const under = items.slice(0, i).filter(o => o.bottom > it.top);
    it.lvl = Math.min(OVERLAP_MAX_LVL, under.reduce((m, o) => Math.max(m, o.lvl + 1), 0));
  });
  return items;
}

function _byDay() {
  const d = _data;
  const days = Object.fromEntries(d.days.map(day => [day, { allday: [], timed: [] }]));
  for (const ev of d.events) {
    for (const seg of ev.segments) {
      const slot = days[seg.date];
      if (!slot) continue;
      if (ev.all_day) slot.allday.push({ kind: 'ev', ev });
      else slot.timed.push({ kind: 'ev', ev, from: seg.from, to: seg.to });
    }
  }
  // Tasks carried over from before this week have no day here; the list below shows them.
  for (const it of d.items) {
    const slot = days[it.date];
    if (!slot) continue;
    const m = toMin(it.time);
    if (m == null) slot.allday.push({ kind: 'tk', it });
    else slot.timed.push({ kind: 'tk', it, from: m, to: Math.min(24 * 60, m + TASK_SLOT_MIN) });
  }
  return days;
}

function _allDayEventHTML(ev) {
  const c = _color(ev.color);
  return `<div class="pl-ad-ev" style="${c ? `--c:${c};--ink:${readableTextColor(c)}` : ''}" title="${esc(_evTooltip(ev))}">${esc(ev.summary)}</div>`;
}

// A task with its tick circle; `pos` places it in the hour grid.
function _taskChipHTML(it, pos = '') {
  const time = it.time ? `<span class="pl-tk-time">${esc(it.time)}</span> ` : '';
  return `<div class="pl-tk ${_taskClasses(it)}" style="${pos}${_taskStyle(it)}" title="${esc(_taskTooltip(it))}">
      ${_checkHTML(it)}<span class="pl-tk-text">${time}<span class="pl-tk-name">${esc(it.title)}</span></span>
    </div>`;
}

function _blockHTML(p, nowMs) {
  const pos = `top:${p.top}px;min-height:${p.height}px;--lvl:${p.lvl};`;
  if (p.kind === 'tk') return _taskChipHTML(p.it, pos);
  const ev = p.ev;
  const c = _color(ev.color);
  const past = new Date(ev.end).getTime() <= nowMs;
  const short = p.height < EV_FULL_PX;
  const body = short
    ? `<span class="pl-ev-time">${hhmm(p.from)}</span> <span class="pl-ev-name">${esc(ev.summary)}</span>`
    : `<div class="pl-ev-name">${esc(ev.summary)}</div><div class="pl-ev-time">${esc(_evTime(ev))}</div>`;
  return `<div class="pl-ev${short ? ' is-short' : ''}${past ? ' is-past' : ''}" data-end="${esc(ev.end)}" style="${pos}${c ? `--c:${c};` : ''}" title="${esc(_evTooltip(ev))}">${body}</div>`;
}

function _mealHTML(day) {
  const meal = _data.meals[day] || '';
  const label = meal ? `${meal} — click to change` : `Choose the meal for ${WEEKDAYS_LONG[dateOf(day).getDay()]}`;
  return `
    <div class="pl-day-meal" data-day="${day}">
      <button class="pl-meal${meal ? '' : ' is-empty'}" type="button" data-act="meal" data-day="${day}" title="${esc(label)}" aria-label="${esc(label)}">
        <span class="pl-meal-icon">${ICONS.meal}</span>
        <span class="pl-meal-name">${meal ? esc(meal) : 'Add a meal'}</span>
      </button>
    </div>`;
}

function _nowTop() {
  const n = new Date();
  return (n.getHours() * 60 + n.getMinutes()) * (_hourPx / 60);
}

// "1/3": the day's tasks done, of those due that day.
function _dayStatHTML(day) {
  const counted = _data.items.filter(it => it.date === day && it.status !== 'expected');
  const done = counted.filter(it => it.status === 'done').length;
  return counted.length ? `<span class="pl-day-stat${done === counted.length ? ' is-done' : ''}" title="${done} of ${counted.length} task${counted.length === 1 ? '' : 's'} done">${done}/${counted.length}</span>` : '';
}

function _dayHTML(day, slot, nowMs) {
  const d = _data;
  const date = dateOf(day);
  const isToday = day === d.today;
  const withMonth = date.getDate() === 1 || day === d.days[0];
  const cls = ['pl-day', isToday && 'is-today', day < d.today && 'is-past', (date.getDay() % 6 === 0) && 'is-weekend'].filter(Boolean).join(' ');
  const hint = _addHint();

  return `
    <div class="${cls}" data-day="${day}">
      <div class="pl-day-card">
        <div class="pl-day-head" title="${esc(`${WEEKDAYS_LONG[date.getDay()]} ${date.getDate()} ${MON_SHORT[date.getMonth()]}`)}">
          <div class="pl-day-name">
            <span class="pl-day-dn">${WEEKDAYS_SHORT[date.getDay()]}</span>
            <span class="pl-day-dt"><span>${date.getDate()}</span>${withMonth ? `<small>${MON_SHORT[date.getMonth()]}</small>` : ''}</span>
          </div>
          <div class="pl-day-stats">
            ${_dayStatHTML(day)}
          </div>
        </div>
        <div class="pl-day-allday"${hint}>
          ${slot.allday.map(x => x.kind === 'ev' ? _allDayEventHTML(x.ev) : _taskChipHTML(x.it)).join('')}
        </div>
        <div class="pl-day-grid"${hint}>
          ${_layout(slot.timed).map(p => _blockHTML(p, nowMs)).join('')}
          ${isToday ? `<div class="pl-now" style="top:${_nowTop()}px"></div>` : ''}
        </div>
      </div>
      ${_mealHTML(day)}
    </div>`;
}

function _weekHTML() {
  const d = _data;
  const nowMs = Date.now();
  const days = _byDay();

  let rail = `
    <div class="pl-wk-rail">
      <div class="pl-wk-corner">
        <div class="pl-wk-zoom-row">
          <button class="pl-wk-zoom" type="button" data-act="zoom-out" title="Zoom out" aria-label="Zoom out"${_hourPx <= ZOOM_MIN ? ' disabled' : ''}>−</button>
          <button class="pl-wk-zoom" type="button" data-act="zoom-in" title="Zoom in" aria-label="Zoom in"${_hourPx >= ZOOM_MAX ? ' disabled' : ''}>+</button>
        </div>
        <div class="pl-wk-allday-label">all day</div>
      </div>`;
  for (let h = 0; h < 24; h++) rail += `<div class="pl-wk-hour">${hhmm(h * 60)}</div>`;
  rail += `<div class="pl-wk-rail-meal">${ICONS.meal}<span>meal</span></div></div>`;

  return `
    <section class="pl-week" style="--hour-px:${_hourPx}px" aria-label="Week">
      <div class="pl-wk-scroll">
        <div class="pl-wk-inner">
          ${rail}
          <div class="pl-wk-cols">${d.days.map(day => _dayHTML(day, days[day], nowMs)).join('')}</div>
        </div>
      </div>
    </section>`;
}

// ── Day list (phones) ──
// Seven hour columns do not fit a phone, so there the week is one column of
// days: all-day things first, then the rest in time order, the meal last.

const _compact = window.matchMedia('(max-width: 600px), (max-height: 500px) and (pointer: coarse)');

function _listEventHTML(ev, nowMs) {
  const c = _color(ev.color);
  const past = new Date(ev.end).getTime() <= nowMs;
  const when = [_evTime(ev), ev.location].filter(Boolean).join(' · ');
  return `<div class="pl-ev${past ? ' is-past' : ''}" data-end="${esc(ev.end)}" style="${c ? `--c:${c};` : ''}" title="${esc(_evTooltip(ev))}">
      <div class="pl-ev-name">${esc(ev.summary)}</div><div class="pl-ev-time">${esc(when)}</div>
    </div>`;
}

function _listDayHTML(day, slot, nowMs) {
  const d = _data;
  const date = dateOf(day);
  const isToday = day === d.today;
  const cls = ['pl-ld', isToday && 'is-today', day < d.today && 'is-past'].filter(Boolean).join(' ');
  const label = _dayLabel(day);
  const weekday = WEEKDAYS_LONG.includes(label) ? '' : `${WEEKDAYS_SHORT[date.getDay()]} `; // "Today" still says which day
  const entries = [...slot.allday, ...[...slot.timed].sort((a, b) => a.from - b.from)];
  const entryHTML = (x) => {
    if (x.kind === 'tk') return _taskChipHTML(x.it);
    return x.ev.all_day ? _allDayEventHTML(x.ev) : _listEventHTML(x.ev, nowMs);
  };
  return `
    <section class="${cls}" data-day="${day}" aria-label="${esc(`${WEEKDAYS_LONG[date.getDay()]} ${date.getDate()} ${MON_SHORT[date.getMonth()]}`)}">
      <header class="pl-ld-head">
        <span class="pl-ld-dn">${esc(label)}</span>
        <span class="pl-ld-dt">${weekday}${date.getDate()} ${MON_SHORT[date.getMonth()]}</span>
        ${_dayStatHTML(day)}
        ${_addButtonHTML(day)}
      </header>
      <div class="pl-ld-entries">
        ${entries.length ? entries.map(entryHTML).join('') : '<div class="pl-ld-empty">Nothing planned</div>'}
      </div>
      ${_mealHTML(day)}
    </section>`;
}

function _listHTML() {
  const nowMs = Date.now();
  const days = _byDay();
  return `<div class="pl-list" aria-label="Week">${_data.days.map(day => _listDayHTML(day, days[day], nowMs)).join('')}</div>`;
}

// First view on a phone: today at the top, when it is in the week shown.
function _positionList() {
  _positioned = true;
  const today = document.querySelector('.pl-ld.is-today');
  if (today && today.previousElementSibling) window.scrollTo(0, today.getBoundingClientRect().top + window.scrollY - 8);
}

// ── Week tasks (below the board) ──

function _emptyHTML(icon, title, msg, down = false) {
  return `
    <div class="pl-empty${down ? ' is-down' : ''}">
      ${ICONS.big(icon)}
      <div class="pl-empty-title">${esc(title)}</div>
      ${msg ? `<div class="pl-empty-msg">${esc(msg)}</div>` : ''}
    </div>`;
}

function _whoHTML(name, color) {
  if (!name) return '';
  const c = _color(color) || 'currentColor';
  return `<span class="pl-who" style="--c:${c}"><span class="pl-dot"></span>${esc(name)}</span>`;
}

function _rowHTML(it, later = []) {
  const meta = [];
  let chip = '';
  if (it.status === 'done') {
    meta.push(`<span>Done ${esc(_dayPhrase(it.done_date))}${it.done_by ? ` by ${esc(it.done_by)}` : ''}</span>`);
    if (it.late) meta.push(`<span>was due ${esc(_dayPhrase(it.due_date))}</span>`);
    if (it.assignee && it.assignee !== it.done_by) meta.push(_whoHTML(it.assignee, it.assignee_color));
  } else {
    if (it.status === 'open') meta.push(`<span>${esc(_dayLabel(it.date))}${it.time ? ` · ${esc(it.time)}` : ''}</span>`);
    else meta.push(`<span>Expected ${esc(later.map(x => _weekday(x.date)).join(', '))}</span>`);
    if (it.assignee) meta.push(_whoHTML(it.assignee, it.assignee_color));
    if (it.repeats) meta.push(`<span>${ICONS.repeat} ${esc(fmtInterval(it.interval_value, it.interval_unit))}</span>`);
    if (it.status === 'open' && later.length) meta.push(`<span>then ${esc(later.map(x => _weekday(x.date)).join(', '))}</span>`);
    if (it.status === 'open' && it.late) chip = '<span class="pl-chip pl-chip-hot">Late</span>';
    else if (it.status === 'open' && it.date === _data.today) chip = '<span class="pl-chip pl-chip-hot">Today</span>';
    else if (it.status === 'expected') chip = '<span class="pl-chip pl-chip-soft">Expected</span>';
  }
  const mark = it.status === 'expected' ? `<span class="pl-row-mark" aria-hidden="true">${ICONS.repeat}</span>` : _checkHTML(it);
  return `
    <div class="pl-row is-${it.status}" title="${esc(_taskTooltip(it))}">
      ${mark}
      <span class="pl-row-info">
        <div class="pl-row-name">${esc(it.title)}</div>
        <div class="pl-row-meta">${meta.join('<span>·</span>')}</div>
      </span>
      ${chip}
    </div>`;
}

function _tasksCardHTML() {
  const d = _data;
  const link = `<a class="pl-link" href="${esc(d.links.tasks)}" data-open="tasks">Open tasks →</a>`;
  const head = `
    <div class="pl-card-head">
      <span class="pl-card-icon">${ICONS.tasks}</span>
      <span class="pl-card-name">Tasks this week</span>
      ${link}
    </div>`;

  if (!d.tasks.ok) {
    return `<section class="pl-card">${head}${_emptyHTML('alert', 'The tasks service is not answering', `It ${d.tasks.error || 'could not be reached'}. It may still be starting up.`, true)}</section>`;
  }

  const done = d.items.filter(i => i.status === 'done');
  const open = d.items.filter(i => i.status === 'open');
  const expected = d.items.filter(i => i.status === 'expected');
  const total = done.length + open.length + expected.length;
  if (!total) {
    return `<section class="pl-card">${head}${_emptyHTML('tasks', 'No tasks this week', 'Tasks with a due date in this week show up here and on the board above.')}</section>`;
  }

  const laterOf = new Map();
  for (const x of expected) {
    if (!laterOf.has(x.task_id)) laterOf.set(x.task_id, []);
    laterOf.get(x.task_id).push(x);
  }
  const todo = open.map(it => {
    const later = laterOf.get(it.task_id) || [];
    laterOf.delete(it.task_id);
    return { sort: `${it.carried ? 0 : 1}${it.date}${it.time}`, html: _rowHTML(it, later) };
  });
  for (const later of laterOf.values()) {
    todo.push({ sort: `1${later[0].date}${later[0].time}`, html: _rowHTML(later[0], later) });
  }
  todo.sort((a, b) => (a.sort < b.sort ? -1 : a.sort > b.sort ? 1 : 0));
  const doneRows = [...done].sort((a, b) => (a.date + a.time < b.date + b.time ? -1 : 1));

  const left = open.length + expected.length;
  const pct = Math.round((done.length / total) * 100);
  return `
    <section class="pl-card" aria-label="Tasks this week">
      ${head}
      <div class="pl-progress">
        <div class="pl-progress-bar" role="progressbar" aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done.length}"><span style="width:${pct}%"></span></div>
        <span class="pl-progress-text">${done.length} of ${total} done${left ? ` · ${left} to go` : ''}</span>
      </div>
      <div class="pl-ov-cols">
        <div class="pl-ov-col">
          <div class="pl-ov-title">To do<span class="pl-ov-count">${left}</span></div>
          ${todo.length ? todo.map(r => r.html).join('') : '<div class="pl-ov-empty">All done for this week.</div>'}
        </div>
        <div class="pl-ov-col">
          <div class="pl-ov-title">Done<span class="pl-ov-count">${done.length}</span></div>
          ${doneRows.length ? doneRows.map(it => _rowHTML(it)).join('') : '<div class="pl-ov-empty">Nothing ticked off yet.</div>'}
        </div>
      </div>
    </section>`;
}

// ── Render ──

function _datalistHTML() {
  return `<datalist id="pl-meal-list">${(_data.meal_suggestions || []).map(m => `<option value="${esc(m)}"></option>`).join('')}</datalist>`;
}

function _render() {
  const root = document.getElementById('pl-body');
  if (!_data) {
    root.innerHTML = `
      <div class="pl-error-state">
        <div class="pl-error-title">Could not load the planner</div>
        <div class="pl-error-msg">${esc(_loadError || 'Unknown error.')}</div>
        <button class="pl-btn pl-btn-primary" type="button" data-act="retry">Retry</button>
      </div>`;
    return;
  }
  const compact = _compact.matches;
  const oldScroll = root.querySelector('.pl-wk-scroll');
  const oldMain = root.querySelector('.pl-main');
  const keep = oldScroll && { top: oldScroll.scrollTop, left: oldScroll.scrollLeft, main: oldMain.scrollTop };

  root.innerHTML = `
    ${_headerHTML()}
    <div class="pl-main">
      ${compact ? _listHTML() : _weekHTML()}
      ${_tasksCardHTML()}
    </div>
    ${_datalistHTML()}`;

  // The list scrolls with the page, which keeps its place by itself.
  if (compact) {
    if (!_positioned) _positionList();
    return;
  }
  _fitAllDay();
  const scroller = root.querySelector('.pl-wk-scroll');
  if (keep) {
    scroller.scrollTop = keep.top;
    scroller.scrollLeft = keep.left;
    root.querySelector('.pl-main').scrollTop = keep.main;
  }
  if (!_positioned) _positionBoard(scroller);
}

// Every day's all-day strip gets the height of the fullest one (titles wrap,
// so it is measured), so the hour lines stay level with the rail. Past the cap
// a strip scrolls.
function _fitAllDay() {
  const week = document.querySelector('.pl-week');
  if (!week) return;
  week.style.setProperty('--allday-h', 'auto');
  const tallest = Math.max(0, ...[...week.querySelectorAll('.pl-day-allday')].map(el => el.offsetHeight));
  week.style.setProperty('--allday-h', `${Math.min(ALLDAY_MAX_PX, Math.max(ALLDAY_MIN_PX, tallest))}px`);
}

// First view: from 07:00, or around now when it is later than the board shows;
// on a narrow screen also sideways to today.
function _positionBoard(scroller) {
  _positioned = true;
  const cs = getComputedStyle(scroller.closest('.pl-week'));
  const covered = parseFloat(cs.getPropertyValue('--head-h')) + parseFloat(cs.getPropertyValue('--allday-h')) + parseFloat(cs.getPropertyValue('--meal-h')) + 8;
  const visible = Math.max(1, (scroller.clientHeight - covered) / _hourPx);
  let hour = DEFAULT_SCROLL_HOUR;
  const today = scroller.querySelector('.pl-day.is-today');
  if (today) {
    const n = new Date();
    const now = n.getHours() + n.getMinutes() / 60;
    if (now > hour + visible - 1) hour = Math.max(0, now - visible / 2);
    if (scroller.scrollWidth > scroller.clientWidth) {
      const rail = scroller.querySelector('.pl-wk-rail').offsetWidth;
      scroller.scrollLeft = Math.max(0, today.offsetLeft - rail - 6);
    }
  }
  scroller.scrollTop = hour * _hourPx;
}

// Keep the "now" line and past events current without re-fetching. After
// midnight everything is re-fetched; a board that showed the current week
// moves on with it when a new week starts.
function _tick() {
  if (!_data) return;
  if (_todayLocal() !== _loadedOn) {
    if (_start === _weekStartOf(_loadedOn)) _start = _weekStartOf(_todayLocal());
    _reload();
    return;
  }
  const now = Date.now();
  document.querySelectorAll('.pl-now').forEach(el => { el.style.top = `${_nowTop()}px`; });
  document.querySelectorAll('.pl-ev[data-end]').forEach(el => el.classList.toggle('is-past', new Date(el.dataset.end).getTime() <= now));
}

function _zoom(step) {
  const next = Math.max(ZOOM_MIN, Math.min(ZOOM_MAX, _hourPx + step));
  if (next === _hourPx) return;
  const scroller = document.querySelector('.pl-wk-scroll');
  const hourAtTop = scroller ? scroller.scrollTop / _hourPx : DEFAULT_SCROLL_HOUR;
  _hourPx = next;
  try { localStorage.setItem('planner-hour-px', String(next)); } catch { /* private mode */ }
  _render();
  const s = document.querySelector('.pl-wk-scroll');
  if (s) s.scrollTop = hourAtTop * _hourPx;
}

// ── Meals ──

function _editMeal(day) {
  const wrap = document.querySelector(`.pl-day-meal[data-day="${day}"]`);
  if (!wrap || _editingMeal === day) return;
  const current = _data.meals[day] || '';
  wrap.innerHTML = `
    <div class="pl-meal-edit">
      <span class="pl-meal-icon">${ICONS.meal}</span>
      <input class="pl-meal-input" type="text" list="pl-meal-list" maxlength="200" autocomplete="off"
        placeholder="What’s for dinner?" value="${esc(current)}" aria-label="Meal for ${esc(WEEKDAYS_LONG[dateOf(day).getDay()])}" />
    </div>`;
  _editingMeal = day;
  const input = wrap.querySelector('input');
  input.focus();
  input.select();

  let finished = false;
  const finish = (save) => {
    if (finished) return;
    finished = true;
    if (_editingMeal === day) _editingMeal = null;
    const value = input.value.split(/\s+/).filter(Boolean).join(' ');
    if (save && value !== current) _saveMeal(day, value, current);
    if (_renderDeferred && !_holdRender()) { _renderDeferred = false; _render(); }
    else _redrawMeal(day);
  };
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  input.addEventListener('blur', () => finish(true));
}

function _redrawMeal(day) {
  const wrap = document.querySelector(`.pl-day-meal[data-day="${day}"]`);
  if (wrap) wrap.outerHTML = _mealHTML(day);
}

async function _saveMeal(day, value, previous) {
  if (value) _data.meals[day] = value; else delete _data.meals[day];
  try {
    const r = await api(`/meals/${day}`, { method: 'PUT', body: JSON.stringify({ meal: value }) });
    if (Array.isArray(r.suggestions)) {
      _data.meal_suggestions = r.suggestions;
      const list = document.getElementById('pl-meal-list');
      if (list) list.outerHTML = _datalistHTML();
    }
  } catch (e) {
    if (_data.start <= day && day < _data.end) {
      if (previous) _data.meals[day] = previous; else delete _data.meals[day];
      if (_editingMeal !== day) _redrawMeal(day);
    }
    toast(`Could not save the meal: ${e.message}`);
  }
}

// ── Ticking tasks off ──

async function _toggle(key) {
  const it = _data.items.find(i => i.key === key);
  if (!it || _busy.has(key) || it.status === 'expected') return;
  if (it.status === 'done' && !it.undoable) return;
  _busy.add(key);
  document.querySelectorAll(`.pl-check[data-key="${CSS.escape(key)}"]`).forEach(b => { b.classList.add('is-busy'); b.disabled = true; });
  try {
    if (it.status === 'done') {
      await api(`/completions/${encodeURIComponent(it.completion_id)}`, { method: 'DELETE' });
      toast(`“${it.title}” is open again`);
    } else {
      const by = _me();
      const r = await api(`/tasks/${encodeURIComponent(it.task_id)}/done`, { method: 'POST', body: JSON.stringify(by ? { by } : {}) });
      const next = r && r.task && r.task.repeats && r.task.due_date ? ` Next time: ${fmtDayShort(r.task.due_date)}.` : '';
      toast(`Done: ${it.title}.${next}`);
    }
  } catch (e) {
    toast(`Could not update “${it.title}”: ${e.message}`);
  } finally {
    _busy.delete(key);
  }
  await _reload();
}

// ── Adding an event or a task ──

const _ADD_NOUN = { event: 'an event', task: 'a task' };

function _addKinds() {
  return _data ? [!_data.calendar.disabled && 'event', !_data.tasks.disabled && 'task'].filter(Boolean) : [];
}

function _addHint() {
  const kinds = _addKinds();
  return kinds.length ? ` title="Click to add ${kinds.map(k => _ADD_NOUN[k]).join(' or ')}"` : '';
}

function _addButtonHTML(day) {
  const kinds = _addKinds();
  if (!kinds.length) return '';
  const label = `Add ${kinds.map(k => _ADD_NOUN[k]).join(' or ')} on ${WEEKDAYS_LONG[dateOf(day).getDay()]}`;
  return `<button class="pl-ld-add" type="button" data-act="add" data-day="${day}" title="${esc(label)}" aria-label="${esc(label)}">${ICONS.plus}</button>`;
}

function _slotAt(e) {
  if (!_addKinds().length || e.target.closest('.pl-ev, .pl-tk, .pl-ad-ev, button, a, input')) return null;
  const area = e.target.closest('.pl-day-grid, .pl-day-allday');
  const day = area?.closest('.pl-day')?.dataset.day;
  if (!day) return null;
  if (area.classList.contains('pl-day-allday')) return { day, allDay: true };
  const min = (e.clientY - area.getBoundingClientRect().top) * 60 / _hourPx;
  const from = Math.floor(min / ADD_SNAP_MIN) * ADD_SNAP_MIN;
  return { day, from: Math.max(0, Math.min(24 * 60 - ADD_SNAP_MIN, from)) };
}

function _timeValue(min) { return hhmm(min % (24 * 60)); }

function _outsideWeek(day) { return _data.days.includes(day) ? '' : ` (${fmtDayShort(day)})`; }

function _composerHTML(kinds, v) {
  const d = _data;
  const cals = d.calendars || [];
  const me = _me();
  const tab = (k, icon, label) => kinds.includes(k)
    ? `<button type="button" class="pl-seg-btn" data-kind="${k}" aria-pressed="false">${icon}${label}</button>` : '';
  const down = (src, what) => src.ok ? '' : `<div class="pl-pop-note">${ICONS.alert}<span>The ${what} ${esc(src.error || 'could not be reached')}, so adding may fail.</span></div>`;
  return `
    <div class="pl-pop" role="dialog" aria-modal="true" aria-label="Add to the planner">
      <div class="pl-pop-head">
        <div class="pl-seg">${tab('event', ICONS.calendar, 'Event')}${tab('task', ICONS.tasks, 'Task')}</div>
        <button type="button" class="pl-nav pl-icon-btn" data-pop="close" title="Close (Esc)" aria-label="Close">${ICONS.x}</button>
      </div>
      <form class="pl-pop-form" novalidate autocomplete="off">
        <input class="pl-input pl-pop-title" type="text" name="what" aria-label="Title" />
        <div class="pl-pop-pane" data-pane="event">
          <div class="pl-pop-row">
            <input class="pl-input" type="date" name="ev_date" value="${v.day}" aria-label="Start date" />
            <span class="pl-pop-sep">to</span>
            <input class="pl-input" type="date" name="ev_date_end" value="${v.day}" aria-label="End date" />
          </div>
          <div class="pl-pop-row">
            <label class="pl-switch"><input type="checkbox" name="ev_allday"${v.allDay ? ' checked' : ''} /><span class="pl-switch-track"></span>All day</label>
          </div>
          <div class="pl-pop-row" data-row="ev-time"${v.allDay ? ' hidden' : ''}>
            <input class="pl-input" type="time" name="ev_start" value="${v.start}" aria-label="Start time" />
            <span class="pl-pop-sep">–</span>
            <input class="pl-input" type="time" name="ev_end" value="${v.end}" aria-label="End time" />
          </div>
          <input class="pl-input" type="text" name="ev_loc" placeholder="Location" aria-label="Location" />
          <select class="pl-input" name="ev_rrule" aria-label="Repeat">
            ${RRULE_OPTIONS.map(o => `<option value="${o.value}">${o.label}</option>`).join('')}
          </select>
          <textarea class="pl-input" name="ev_desc" rows="2" placeholder="Description" aria-label="Description"></textarea>
          <div class="pl-pop-row">
            <span class="pl-pop-label">Color</span>
            <div class="pl-colors">
              ${CAL_COLORS.map(c => `<button type="button" class="pl-color${c.hex ? '' : ' is-on'}" data-color="${c.hex}" style="--dot:${c.hex || 'var(--border)'}" title="${c.name}" aria-label="${c.name}"></button>`).join('')}
            </div>
          </div>
          ${cals.length > 1 ? `
          <div class="pl-pop-row">
            <span class="pl-pop-label">Calendar</span>
            <select class="pl-input" name="ev_cal" aria-label="Calendar">${cals.map(c => `<option value="${esc(c.href)}">${esc(c.name)}</option>`).join('')}</select>
          </div>` : ''}
          ${down(d.calendar, 'calendar')}
        </div>
        <div class="pl-pop-pane" data-pane="task">
          <div class="pl-pop-row">
            <span class="pl-pop-label">Who</span>
            <select class="pl-input" name="tk_who" aria-label="Who">
              <option value="">Anyone</option>
              ${d.people.map(p => `<option value="${esc(p.id)}"${p.id === me ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}
            </select>
          </div>
          <div class="pl-pop-row">
            <span class="pl-pop-label">Repeats</span>
            <div class="pl-seg">
              <button type="button" class="pl-seg-btn is-on" data-repeat="" aria-pressed="true">Once</button>
              <button type="button" class="pl-seg-btn" data-repeat="1" aria-pressed="false">After it’s done</button>
            </div>
          </div>
          <div class="pl-pop-row" data-row="tk-every" hidden>
            <span class="pl-pop-label">Every</span>
            <input class="pl-input pl-input-num" type="number" name="tk_n" min="1" max="999" value="1" aria-label="Every how many" />
            <select class="pl-input" name="tk_unit" aria-label="Unit">
              ${UNITS.map(u => `<option value="${u.value}"${u.value === 'week' ? ' selected' : ''}>${u.many}</option>`).join('')}
            </select>
          </div>
          <div class="pl-pop-hint" data-row="tk-hint" hidden>The clock restarts when you tick it off, so a late chore never piles up.</div>
          <div class="pl-pop-row">
            <span class="pl-pop-label" data-due-label>Due</span>
            <input class="pl-input" type="date" name="tk_date" value="${v.day}" aria-label="Due date" />
            <input class="pl-input" type="time" name="tk_time" value="${v.taskTime}" title="Time of day (optional)" aria-label="Time of day (optional)" />
            <button type="button" class="pl-btn pl-btn-ghost" data-pop="whenever">Whenever</button>
          </div>
          <textarea class="pl-input" name="tk_notes" rows="2" maxlength="5000" placeholder="Notes (optional)" aria-label="Notes"></textarea>
          ${down(d.tasks, 'tasks service')}
        </div>
        <div class="pl-pop-actions">
          <button type="button" class="pl-btn" data-pop="close">Cancel</button>
          <button type="submit" class="pl-btn pl-btn-primary">${ICONS.plus}Add</button>
        </div>
      </form>
    </div>`;
}

function _openComposer(slot, anchor = null) {
  const kinds = _addKinds();
  if (!kinds.length) return;
  _closeComposer();
  let from = slot.from;
  if (from == null) {
    const h = new Date().getHours();
    from = slot.day === _todayLocal() && h < 23 ? (h + 1) * 60 : 9 * 60;
  }
  const overlay = document.createElement('div');
  overlay.className = 'pl-pop-overlay';
  overlay.innerHTML = _composerHTML(kinds, {
    day: slot.day,
    allDay: !!slot.allDay,
    start: _timeValue(from),
    end: _timeValue(Math.min(24 * 60, from + EVENT_DEFAULT_MIN)),
    taskTime: slot.from != null ? hhmm(slot.from) : '',
  });
  document.body.appendChild(overlay);
  const form = overlay.querySelector('form');
  const c = _composer = {
    kind: '', day: slot.day, color: '', repeats: false, saving: false, overlay, form, anchor,
    prevStart: from, timePicked: slot.from != null,
  };
  _setKind(kinds.includes(_addKind) ? _addKind : kinds[0]);

  let downOutside = false;
  overlay.addEventListener('pointerdown', (e) => { downOutside = e.target === overlay; });
  overlay.addEventListener('click', (e) => {
    if (e.target === overlay) { if (downOutside) _cancelComposer(); return; }
    const b = e.target.closest('button');
    if (!b || b.type === 'submit') return;
    if (b.dataset.pop === 'close') { _cancelComposer(); return; }
    if (b.dataset.kind) _setKind(b.dataset.kind);
    else if (b.dataset.repeat != null) _setRepeats(!!b.dataset.repeat);
    else if (b.dataset.color != null) {
      c.color = b.dataset.color;
      overlay.querySelectorAll('.pl-color').forEach(x => x.classList.toggle('is-on', x === b));
    } else if (b.dataset.pop === 'whenever') {
      form.tk_date.value = '';
      form.tk_time.value = '';
    }
    _placeComposer();
    _drawGhost();
  });
  form.addEventListener('input', (e) => _composerInput(e.target));
  form.addEventListener('change', (e) => _composerInput(e.target));
  form.addEventListener('submit', (e) => { e.preventDefault(); _submitComposer(); });
  c.onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _cancelComposer(); } };
  document.addEventListener('keydown', c.onKey, true);

  _placeComposer();
  _drawGhost();
  form.what.focus({ preventScroll: true });
}

function _closeComposer() {
  const c = _composer;
  if (!c) return;
  _composer = null;
  c.overlay.remove();
  document.removeEventListener('keydown', c.onKey, true);
}

function _cancelComposer() {
  if (!_composer) return;
  _closeComposer();
  if (_renderDeferred && !_holdRender()) { _renderDeferred = false; _render(); }
  else _drawGhost();
}

function _setKind(kind) {
  const c = _composer;
  if (!c || kind === c.kind) return;
  const f = c.form;
  if (c.kind === 'event') {
    if (f.ev_date.value) f.tk_date.value = f.ev_date.value;
    if (f.ev_allday.checked) f.tk_time.value = '';
    else if (c.timePicked) f.tk_time.value = f.ev_start.value;
  } else if (c.kind === 'task') {
    if (f.tk_date.value) {
      f.ev_date.value = f.tk_date.value;
      if (f.ev_date_end.value < f.ev_date.value) f.ev_date_end.value = f.ev_date.value;
    }
    const t = toMin(f.tk_time.value);
    if (t != null) {
      const s = toMin(f.ev_start.value), e = toMin(f.ev_end.value);
      const dur = s != null && e != null && (e || 24 * 60) > s ? (e || 24 * 60) - s : EVENT_DEFAULT_MIN;
      f.ev_allday.checked = false;
      f.ev_start.value = f.tk_time.value;
      f.ev_end.value = _timeValue(Math.min(24 * 60, t + dur));
      c.prevStart = t;
      _syncAllDay();
    }
  }
  c.kind = kind;
  c.overlay.querySelectorAll('[data-kind]').forEach(b => {
    b.classList.toggle('is-on', b.dataset.kind === kind);
    b.setAttribute('aria-pressed', String(b.dataset.kind === kind));
  });
  c.overlay.querySelectorAll('[data-pane]').forEach(p => { p.hidden = p.dataset.pane !== kind; });
  f.what.maxLength = kind === 'event' ? 500 : 300;
  f.what.placeholder = kind === 'event' ? 'Add a title' : 'What needs doing?';
}

function _setRepeats(on) {
  const c = _composer;
  const o = c.overlay;
  c.repeats = on;
  o.querySelectorAll('[data-repeat]').forEach(b => {
    b.classList.toggle('is-on', !!b.dataset.repeat === on);
    b.setAttribute('aria-pressed', String(!!b.dataset.repeat === on));
  });
  o.querySelector('[data-row="tk-every"]').hidden = !on;
  o.querySelector('[data-row="tk-hint"]').hidden = !on;
  o.querySelector('[data-pop="whenever"]').hidden = on;
  o.querySelector('[data-due-label]').textContent = on ? 'Next time' : 'Due';
  if (on && !c.form.tk_date.value) c.form.tk_date.value = c.day;
}

function _syncAllDay() {
  const c = _composer;
  c.overlay.querySelector('[data-row="ev-time"]').hidden = c.form.ev_allday.checked;
}

function _composerInput(el) {
  const c = _composer;
  if (!c) return;
  const f = c.form;
  if (el.name === 'ev_start' || el.name === 'ev_end' || el.name === 'tk_time') c.timePicked = true;
  if (el.name === 'ev_allday') {
    _syncAllDay();
    _placeComposer();
  } else if (el.name === 'ev_date' || el.name === 'ev_date_end') {
    if (f.ev_date_end.value < f.ev_date.value) f.ev_date_end.value = f.ev_date.value;
  } else if (el.name === 'ev_start') {
    // Moving the start keeps the length, as in the calendar's own form.
    const s = toMin(f.ev_start.value), e = toMin(f.ev_end.value);
    if (s != null && c.prevStart != null && e != null && f.ev_date.value === f.ev_date_end.value) {
      const end = e || 24 * 60;
      const dur = end > c.prevStart ? end - c.prevStart : EVENT_DEFAULT_MIN;
      f.ev_end.value = _timeValue(Math.min(24 * 60, s + dur));
    }
    c.prevStart = s;
  }
  _drawGhost();
}

function _placeComposer() {
  const c = _composer;
  if (!c) return;
  const pop = c.overlay.querySelector('.pl-pop');
  if (_compact.matches) { pop.style.left = pop.style.top = ''; return; }
  const gap = 8, vw = window.innerWidth, vh = window.innerHeight;
  const w = pop.offsetWidth, h = pop.offsetHeight;
  let left = (vw - w) / 2, top = (vh - h) / 2;
  if (c.anchor?.col?.isConnected) {
    const col = c.anchor.col.getBoundingClientRect();
    left = col.right + gap + w <= vw - gap ? col.right + gap : col.left - gap - w;
    if (left < gap) left = (vw - w) / 2;
    top = c.anchor.y - 48;
  }
  pop.style.left = `${Math.max(gap, Math.min(vw - w - gap, left))}px`;
  pop.style.top = `${Math.max(gap, Math.min(vh - h - gap, top))}px`;
}

function _drawGhost() {
  document.querySelectorAll('.pl-ghost').forEach(el => el.remove());
  const c = _composer;
  if (!c || _compact.matches || !document.querySelector('.pl-week')) return;
  const f = c.form;
  const title = f.what.value.trim();
  const pieces = [];
  let color;
  if (c.kind === 'event') {
    const d1 = f.ev_date.value;
    const d2 = f.ev_date_end.value > d1 ? f.ev_date_end.value : d1;
    const s = toMin(f.ev_start.value);
    let e = toMin(f.ev_end.value);
    if (e === 0 && d1 === d2) e = 24 * 60;
    for (const day of _data.days) {
      if (!d1 || day < d1 || day > d2) continue;
      if (f.ev_allday.checked) pieces.push({ day });
      else if (s != null && e != null) {
        const from = day === d1 ? s : 0, to = day === d2 ? e : 24 * 60;
        if (to > from) pieces.push({ day, from, to, time: day === d1 ? `${f.ev_start.value}–${f.ev_end.value}` : '' });
      }
    }
    const cals = _data.calendars || [];
    color = _color(c.color) || _color((cals.find(x => x.href === f.ev_cal?.value) || cals[0])?.color);
  } else {
    const day = f.tk_date.value, t = toMin(f.tk_time.value);
    if (_data.days.includes(day)) pieces.push(t == null ? { day } : { day, from: t, to: Math.min(24 * 60, t + TASK_SLOT_MIN), time: f.tk_time.value });
    color = _color(_data.people.find(p => p.id === f.tk_who.value)?.color);
  }
  const pxPerMin = _hourPx / 60;
  for (const p of pieces) {
    const col = document.querySelector(`.pl-day[data-day="${p.day}"]`);
    if (!col) continue;
    const el = document.createElement('div');
    el.className = `pl-ghost${title ? '' : ' is-untitled'}`;
    if (color) el.style.setProperty('--c', color);
    el.innerHTML = `${p.time ? `<span class="pl-ghost-time">${esc(p.time)}</span> ` : ''}<span class="pl-ghost-name">${esc(title || '(No title)')}</span>`;
    if (p.from == null) {
      const strip = col.querySelector('.pl-day-allday');
      strip.prepend(el);
      strip.scrollTop = 0;
    } else {
      el.style.top = `${p.from * pxPerMin}px`;
      el.style.minHeight = `${Math.max(EV_MIN_PX, (p.to - p.from) * pxPerMin - 2)}px`;
      col.querySelector('.pl-day-grid').appendChild(el);
    }
  }
}

function _eventRequest(f, summary) {
  const d1 = f.ev_date.value;
  if (!d1) return { error: 'Pick a date', focus: f.ev_date };
  const d2 = f.ev_date_end.value > d1 ? f.ev_date_end.value : d1;
  const allDay = f.ev_allday.checked;
  let dtstart = d1, dtend = addDays(d2, 1); // all day: the day after the last
  if (!allDay) {
    const s = f.ev_start.value || '09:00', e = f.ev_end.value || '10:00';
    const endDay = d1 === d2 && e === '00:00' ? addDays(d2, 1) : d2;
    if (`${endDay}T${e}` <= `${d1}T${s}`) return { error: 'The end must be after the start', focus: f.ev_end };
    dtstart = `${d1}T${s}`;
    dtend = `${endDay}T${e}`;
  }
  return {
    path: '/events',
    body: {
      summary, dtstart, dtend, all_day: allDay,
      location: f.ev_loc.value.trim(),
      description: f.ev_desc.value,
      rrule: f.ev_rrule.value,
      color: _composer.color,
      calendar_href: f.ev_cal?.value || (_data.calendars || [])[0]?.href || null,
    },
    done: `Event added: ${summary}${_outsideWeek(d1)}`,
  };
}

function _taskRequest(f, title) {
  const repeats = _composer.repeats;
  const n = parseInt(f.tk_n.value, 10);
  if (repeats && !(n >= 1 && n <= 999)) return { error: 'Repeat every 1 to 999', focus: f.tk_n };
  const due = f.tk_date.value;
  return {
    path: '/tasks',
    body: {
      title,
      notes: f.tk_notes.value,
      assignee_id: f.tk_who.value || null,
      interval_value: repeats ? n : null,
      interval_unit: repeats ? f.tk_unit.value : null,
      due_date: due || null,
      due_time: (due && f.tk_time.value) || null,
    },
    // A repeating one without a date is due today (the tasks service sets it).
    done: due || repeats ? `Task added: ${title}${due ? _outsideWeek(due) : ''}` : `Task added: ${title}. With no due date it is only listed in Tasks.`,
  };
}

async function _submitComposer() {
  const c = _composer;
  if (!c || c.saving) return;
  const f = c.form;
  const title = f.what.value.trim();
  if (!title) { toast('Add a title first'); f.what.focus(); return; }
  const req = c.kind === 'event' ? _eventRequest(f, title) : _taskRequest(f, title);
  if (req.error) { toast(req.error); req.focus.focus(); return; }
  const btn = f.querySelector('[type="submit"]');
  c.saving = true;
  btn.disabled = true;
  try {
    await api(req.path, { method: 'POST', body: JSON.stringify(req.body) });
  } catch (e) {
    c.saving = false;
    btn.disabled = false;
    toast(`Could not add “${title}”: ${e.message}`);
    return;
  }
  _addKind = c.kind;
  try { localStorage.setItem('planner-add-kind', c.kind); } catch { /* private mode */ }
  if (_composer === c) _closeComposer();
  _renderDeferred = false;
  toast(req.done);
  await _reload();
}

// ── Fullscreen ──

function _home() {
  try { return window.parent !== window && window.parent.AtlasHome ? window.parent.AtlasHome : null; } catch { return null; }
}

function _syncFullscreen(on) {
  const btn = document.getElementById('pl-fullscreen');
  if (!btn) return;
  const label = on ? 'Show the sidebar' : 'Hide the sidebar';
  btn.innerHTML = on ? ICONS.shrink : ICONS.expand;
  btn.title = label;
  btn.setAttribute('aria-label', label);
  btn.setAttribute('aria-pressed', on ? 'true' : 'false');
  btn.hidden = false;
}

// ── Theme ──

function _setRefreshing(on) {
  const btn = document.getElementById('pl-refresh');
  if (!btn) return;
  btn.classList.toggle('is-busy', on);
  btn.disabled = on;
}

function _isLight() { return document.documentElement.classList.contains('light'); }

function _setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  try { localStorage.setItem('planner-theme', light ? 'light' : 'dark'); } catch { /* private mode */ }
  const btn = document.getElementById('pl-theme-toggle');
  if (btn) { btn.innerHTML = light ? ICONS.moon : ICONS.sun; btn.title = light ? 'Switch to dark theme' : 'Switch to light theme'; }
}

// ── Init ──

async function init() {
  let light = false;
  try { light = localStorage.getItem('planner-theme') === 'light'; } catch { /* ignore */ }
  _setTheme(light);
  document.getElementById('pl-theme-toggle')?.addEventListener('click', () => _setTheme(!_isLight()));
  const refresh = document.getElementById('pl-refresh');
  if (refresh) { refresh.innerHTML = ICONS.refresh; refresh.addEventListener('click', () => _reload()); }
  const home = _home();
  if (home) {
    _syncFullscreen(home.isFullscreen(window));
    document.getElementById('pl-fullscreen')?.addEventListener('click', () => {
      _syncFullscreen(home.setFullscreen(window, !home.isFullscreen(window)));
    });
  }

  document.getElementById('pl-body').addEventListener('click', (e) => {
    const link = e.target.closest('a[data-open]');
    if (link) { e.preventDefault(); _openService(link.dataset.open, link.getAttribute('href')); return; }
    const check = e.target.closest('.pl-check[data-key]');
    if (check) { if (!check.disabled) _toggle(check.dataset.key); return; }
    const slot = _slotAt(e);
    if (slot) { _openComposer(slot, { col: e.target.closest('.pl-day'), y: e.clientY }); return; }
    const act = e.target.closest('[data-act]');
    if (!act || act.disabled) return;
    switch (act.dataset.act) {
      case 'prev': _go(-1); break;
      case 'next': _go(1); break;
      case 'this-week': _go(0); break;
      case 'zoom-in': _zoom(ZOOM_STEP); break;
      case 'zoom-out': _zoom(-ZOOM_STEP); break;
      case 'meal': _editMeal(act.dataset.day); break;
      case 'add': _openComposer({ day: act.dataset.day }); break;
      case 'retry': _reload(); break;
    }
  });

  document.addEventListener('keydown', (e) => {
    if (!_data || _composer || e.ctrlKey || e.metaKey || e.altKey || e.target.closest('input, textarea, select')) return;
    if (e.key === 'ArrowLeft') _go(-1);
    else if (e.key === 'ArrowRight') _go(1);
    else if (e.key === 't' || e.key === 'T') _go(0);
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden && !_holdRender()) _reload(); });
  let resizeFrame = 0;
  window.addEventListener('resize', () => {
    cancelAnimationFrame(resizeFrame);
    resizeFrame = requestAnimationFrame(() => { _fitAllDay(); _placeComposer(); });
  });
  // Turning a phone (or resizing) can switch between the board and the list.
  _compact.addEventListener('change', () => {
    _positioned = false;
    if (_holdRender()) _renderDeferred = true;
    else if (_data) _render();
  });
  setInterval(_tick, CLOCK_MS);

  _start = _weekStartOf(_todayLocal());
  await _reload();
}

init();
