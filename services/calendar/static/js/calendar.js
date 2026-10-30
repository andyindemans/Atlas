/**
 * Calendar module — month / week / year / agenda views with add, edit and
 * remove for events, backed by the FastAPI service under /api/calendar.
 */

import {
  WEEKDAYS, WEEKDAYS_SUN, MONTHS, MON_SHORT,
  CAL_COLORS, CALENDAR_PALETTE, RRULE_OPTIONS, ICONS,
  esc, readableTextColor,
  ds, addDays, tzOffset, localDateOf,
  fmtTime, fmtDateLong, fmtDateShort, nowClock, uses12h, isoWeekNumber,
  toMin, toHHMM, parseTitleTime, fmtAgo, shortUrl,
} from './utils.js';

const API = (window.CAL_BASE || '') + '/api/calendar';

// ── State ──

let _currentDate = new Date();
let _view = localStorage.getItem('cal-view') || 'month';
if (!['month', 'week', 'year', 'agenda'].includes(_view)) _view = 'month';
let _selectedDay = null;
let _events = [];        // events overlapping the current visible range
let _allEvents = {};     // uid -> event pool across fetched ranges
let _fetchedRanges = []; // [[start, end], ...] already loaded from the API
let _calendars = [];
let _calendarsError = null;
let _hiddenCals = new Set(JSON.parse(localStorage.getItem('cal-hidden') || '[]'));
let _weekStartSun = localStorage.getItem('cal-week-start') === 'sun';
let _filtersCollapsed = localStorage.getItem('cal-filters-collapsed') === '1';
let _searchQuery = '';
let _slideDir = 0;       // -1 = prev, +1 = next, 0 = none
let _renderToken = 0;
let _refreshing = false;
let _refreshDone = false;

// Week view geometry.
const WEEK_HOUR_START = 0;
const WEEK_HOUR_END = 24;
const WK_DEFAULT_SCROLL_HOUR = 7;
const WK_MIN_PX = 28, WK_MAX_PX = 120;
let WEEK_HOUR_PX = (() => {
  const v = parseInt(localStorage.getItem('cal-wk-hour-px') || '', 10);
  return Number.isFinite(v) && v >= WK_MIN_PX && v <= WK_MAX_PX ? v : 48;
})();
let _wkScrollY = null;
let _wkScrolledOnce = false;

// ── Toasts ──

let _toastTimer = null;
function toast(msg) {
  let el = document.getElementById('cal-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'cal-toast';
    el.className = 'cal-toast';
    document.body.appendChild(el);
  }
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
}

// ── API ──

async function api(path, opts = {}) {
  const res = await fetch(API + path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok) {
    const detail = data && (typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    throw new Error(detail || `HTTP ${res.status}`);
  }
  return data;
}

async function _fetchCalendars() {
  try {
    const data = await api('/calendars');
    _calendars = data.calendars || [];
    _calendarsError = null;
  } catch (e) {
    console.error('Calendar: failed to load calendars', e);
    _calendars = [];
    _calendarsError = e.message || 'Could not reach the calendar service.';
  }
}

function _rangeIsCached(start, end) {
  return _fetchedRanges.some(([s, e]) => s <= start && e >= end);
}

function _filterPool(start, end) {
  return Object.values(_allEvents).filter(ev => {
    const evStart = localDateOf(ev.dtstart);
    const evEnd = localDateOf(ev.dtend || ev.dtstart);
    return evStart < end && evEnd >= start;
  }).sort((a, b) => a.dtstart < b.dtstart ? -1 : 1);
}

async function _fetchEvents(start, end, force = false) {
  if (!force && _rangeIsCached(start, end)) {
    _events = _filterPool(start, end);
    return;
  }
  try {
    const data = await api(`/events?start=${start}&end=${end}`);
    (data.events || []).forEach(ev => { _allEvents[ev.uid] = ev; });
    _fetchedRanges.push([start, end]);
  } catch (e) {
    console.error('Calendar: failed to fetch events', e);
    toast('Failed to load events');
  }
  _events = _filterPool(start, end);
}

function _invalidateEvents() {
  _allEvents = {};
  _fetchedRanges = [];
}

async function _prefetchAdjacent() {
  if (_view !== 'month' && _view !== 'week') return;
  const step = _view === 'week' ? 7 : 0;
  for (const dir of [-1, 1]) {
    const d = new Date(_currentDate);
    if (step) d.setDate(d.getDate() + dir * step); else d.setMonth(d.getMonth() + dir);
    const [s, e] = _view === 'week' ? _weekRange(d) : _monthRange(d);
    if (!_rangeIsCached(s, e)) {
      try {
        const data = await api(`/events?start=${s}&end=${e}`);
        (data.events || []).forEach(ev => { _allEvents[ev.uid] = ev; });
        _fetchedRanges.push([s, e]);
      } catch { /* background prefetch — ignore */ }
    }
  }
}

async function _refreshSubscriptions() {
  if (!_calendars.some(c => c.read_only)) return null;
  const data = await api('/subscriptions/refresh', { method: 'POST' });
  _invalidateEvents();
  return data;
}

async function _createEvent(payload) {
  const data = await api('/events', { method: 'POST', body: JSON.stringify(payload) });
  _invalidateEvents();
  return data;
}

async function _updateEvent(uid, payload) {
  const data = await api(`/events/${encodeURIComponent(uid)}`, { method: 'PUT', body: JSON.stringify(payload) });
  _invalidateEvents();
  return data;
}

async function _deleteEvent(uid, scope = 'series') {
  const data = await api(`/events/${encodeURIComponent(uid)}?scope=${scope}`, { method: 'DELETE' });
  _invalidateEvents();
  return data;
}

// ── Date helpers ──

function _today() { return ds(new Date()); }

// Month grid range padded by a week so cells from adjacent months are filled.
function _monthRange(d) {
  const y = d.getFullYear(), m = d.getMonth();
  const first = new Date(y, m, 1);
  const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
  const gs = new Date(y, m, 1 - dow);
  const ge = new Date(gs); ge.setDate(gs.getDate() + 42);
  return [ds(gs), ds(ge)];
}

function _weekStart(d) {
  const dow = _weekStartSun ? d.getDay() : (d.getDay() + 6) % 7;
  const ws = new Date(d.getFullYear(), d.getMonth(), d.getDate() - dow);
  return ws;
}

function _weekRange(d) {
  const ws = _weekStart(d);
  const we = new Date(ws); we.setDate(ws.getDate() + 7);
  return [ds(ws), ds(we)];
}

function _eventsForDay(dateStr) {
  return _events.filter(ev => {
    if (!_eventVisible(ev)) return false;
    const s = localDateOf(ev.dtstart);
    let e = localDateOf(ev.dtend || ev.dtstart);
    // Exclusive end: an all-day event ending on the 15th covers the 14th only.
    if (ev.all_day && e > s) e = addDays(e, -1);
    else if (!ev.all_day && fmtTime(ev.dtend) === '00:00' && e > s) e = addDays(e, -1);
    return s <= dateStr && e >= dateStr;
  }).sort((a, b) => {
    if (a.all_day !== b.all_day) return a.all_day ? -1 : 1;
    return a.dtstart < b.dtstart ? -1 : 1;
  });
}

function _eventVisible(ev) { return !_hiddenCals.has(ev.calendar_href); }

function _calByHref(href) { return _calendars.find(c => c.href === href) || null; }

function _writableCalendars() { return _calendars.filter(c => !c.read_only); }

function _isReadOnlyEvent(ev) { return !!_calByHref(ev?.calendar_href)?.read_only; }

function _calColor(ev) {
  if (ev.color) return ev.color;
  const c = _calByHref(ev.calendar_href);
  return (c && c.color) || 'var(--accent)';
}

function _calEventFg(ev) { return readableTextColor(_calColor(ev)); }

function _findEventByUid(uid) {
  return _events.find(e => e.uid === uid) || _allEvents[uid] || null;
}

function _isRecurring(ev) { return !!(ev && (ev.rrule || ev.is_recurrence)); }

function _locHTML(loc) {
  if (!loc) return '';
  const urlRe = /(https?:\/\/[^\s]+)/gi;
  if (urlRe.test(loc)) {
    return esc(loc).replace(urlRe, url => `<a href="${url}" target="_blank" rel="noopener" onclick="event.stopPropagation();">${url}</a>`);
  }
  return esc(loc);
}

// ── Render dispatch ──

function _isStale(t) { return t !== _renderToken; }

function _render() {
  if (!_calendars.length) { _renderEmpty(); return; }
  _renderToken++;
  if (_searchQuery && (_view === 'month' || _view === 'week') && !_selectedDay) _selectedDay = _today();
  if (_view === 'agenda') _renderAgenda();
  else if (_view === 'year') _renderYear();
  else if (_view === 'week') _renderWeek();
  else _renderMonth();
  setTimeout(_prefetchAdjacent, 200);
}

function _renderEmpty() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const hasError = !!_calendarsError;
  body.innerHTML = `
    <div class="cal-empty-state">
      <svg width="48" height="48" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.3">
        <rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>
      </svg>
      <div class="cal-empty-title">${hasError ? 'Calendar unavailable' : 'No calendars yet'}</div>
      <div class="cal-empty-msg">${hasError ? esc(_calendarsError) : 'Create a calendar to start adding events.'}</div>
      <div style="display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:4px;">
        ${hasError
          ? '<button class="cal-btn cal-btn-primary" id="cal-empty-retry">Retry</button>'
          : `<button class="cal-btn cal-btn-primary" id="cal-empty-new">New calendar</button>
             <button class="cal-btn" id="cal-empty-sub">${ICONS.link}Add shared calendar</button>`}
      </div>
    </div>`;
  document.getElementById('cal-empty-retry')?.addEventListener('click', async () => { await _fetchCalendars(); _render(); });
  document.getElementById('cal-empty-new')?.addEventListener('click', () => {
    _showCalSettings();
    setTimeout(() => document.getElementById('cal-settings-add')?.click(), 50);
  });
  document.getElementById('cal-empty-sub')?.addEventListener('click', () => {
    _showCalSettings();
    setTimeout(() => document.getElementById('cal-sub-show')?.click(), 50);
  });
}

// ── Header + filters ──

function _titleText() {
  if (_view === 'agenda') return 'Upcoming';
  if (_view === 'year') return String(_currentDate.getFullYear());
  const base = `${MONTHS[_currentDate.getMonth()]} ${_currentDate.getFullYear()}`;
  return _view === 'week' ? `${base} <span class="cal-week-no">W${isoWeekNumber(_currentDate)}</span>` : base;
}

function _headerHTML() {
  return `<header class="cal-header">
    <div class="cal-toolbar">
      <div class="cal-toolbar-nav">
        <span class="cal-title">${_titleText()}</span>
        <span class="cal-step">
          <button class="cal-nav cal-step-btn" id="cal-prev" title="Previous">${ICONS.chevronLeft}</button>
          <button class="cal-nav cal-step-btn" id="cal-next" title="Next">${ICONS.chevronRight}</button>
        </span>
        <button class="cal-nav cal-today-btn" id="cal-today">Today</button>
      </div>
      <div class="cal-toolbar-right">
        <div class="cal-view-toggle">
          ${['week', 'month', 'year', 'agenda'].map(v =>
            `<button class="cal-view-btn${_view === v ? ' active' : ''}" data-view="${v}">${v[0].toUpperCase() + v.slice(1)}</button>`
          ).join('')}
        </div>
        <button class="cal-nav cal-icon-btn" id="cal-settings" title="Calendar settings">${ICONS.gear}</button>
        <button class="cal-nav cal-icon-btn${_refreshing ? ' cal-syncing' : ''}${_refreshDone ? ' cal-sync-done' : ''}" id="cal-sync" title="Refresh">${_refreshDone ? ICONS.check : ICONS.refresh}</button>
        ${_filtersToggleHTML()}
        <button class="cal-add-btn cal-add-btn-text" id="cal-add" title="New event"><span class="cal-add-plus">+</span><span class="cal-add-label">New</span></button>
      </div>
    </div>
    ${_filtersRowHTML()}
  </header>`;
}

function _filtersData() {
  if (_calendars.length <= 1) return '';
  return _calendars.map(c => {
    const off = _hiddenCals.has(c.href);
    return `<label class="cal-filter-item${off ? ' cal-filter-off' : ''}" data-href="${esc(c.href)}" title="${off ? 'Show' : 'Hide'} ${esc(c.name)}">
      <span class="cal-filter-dot" style="background:${esc(c.color)}"></span>${esc(c.name)}</label>`;
  }).join('');
}

function _filtersToggleHTML() {
  if (!_filtersData()) return '';
  return `<button class="cal-filter-toggle" id="cal-filter-toggle" title="${_filtersCollapsed ? 'Show calendars' : 'Hide calendars'}">${_filtersCollapsed ? '+ calendars' : '− calendars'}</button>`;
}

function _filtersRowHTML() {
  if (_filtersCollapsed) return '';
  const chips = _filtersData();
  return chips ? `<div class="cal-filters">${chips}</div>` : '';
}

// ── Month view ──

async function _renderMonth() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const tk = _renderToken;
  const [rs, re] = _monthRange(_currentDate);
  await _fetchEvents(rs, re);
  if (_isStale(tk)) return;
  const today = _today();
  const y = _currentDate.getFullYear(), m = _currentDate.getMonth();

  const slideClass = _slideDir > 0 ? ' cal-slide-in-right' : _slideDir < 0 ? ' cal-slide-in-left' : '';
  _slideDir = 0;
  let h = _headerHTML() + `<div class="cal-main"><div class="cal-grid${slideClass}">`;
  h += '<div class="cal-week-headers">';
  for (const wd of (_weekStartSun ? WEEKDAYS_SUN : WEEKDAYS)) h += `<div class="cal-weekday">${wd}</div>`;
  h += '</div>';

  const first = new Date(y, m, 1);
  const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
  const gs = new Date(y, m, 1 - dow);

  // Multi-day events render as continuous bars across the week row.
  const multiDay = _events.filter(e => {
    if (!_eventVisible(e)) return false;
    const s = localDateOf(e.dtstart), en = localDateOf(e.dtend);
    if (e.all_day) return addDays(en, -1) > s;
    return en !== s && !(fmtTime(e.dtend) === '00:00' && addDays(en, -1) === s);
  });
  const multiUids = new Set(multiDay.map(e => e.uid));
  const mdEndDay = md => {
    const en = localDateOf(md.dtend);
    if (md.all_day) return addDays(en, -1);
    return fmtTime(md.dtend) === '00:00' ? addDays(en, -1) : en;
  };

  for (let row = 0; row < 6; row++) {
    const rowStartCd = new Date(gs); rowStartCd.setDate(gs.getDate() + row * 7);
    const rowEndCd = new Date(gs); rowEndCd.setDate(gs.getDate() + row * 7 + 6);
    const rowStart = ds(rowStartCd), rowEnd = ds(rowEndCd);
    const barsInRow = multiDay.filter(md => !(mdEndDay(md) < rowStart || localDateOf(md.dtstart) > rowEnd)).length;
    h += `<div class="cal-week-row" style="--bars:${barsInRow}">`;
    for (let col = 0; col < 7; col++) {
      const cd = new Date(gs); cd.setDate(gs.getDate() + row * 7 + col);
      const d = ds(cd);
      const isOther = cd.getMonth() !== m;
      const cls = 'cal-day' + (isOther ? ' cal-other' : '') + (d === today ? ' cal-today' : '') + (d === _selectedDay ? ' cal-selected' : '');
      h += `<div class="${cls}" data-date="${d}" title="Click to select · double-click for a new event"><span class="cal-day-num">${cd.getDate()}</span>`;
      const singles = _eventsForDay(d).filter(e => !multiUids.has(e.uid));
      if (singles.length) {
        // Phones show a dot per event, so more of them fit than text rows.
        const maxInline = window.innerWidth <= 600 ? 4 : window.innerWidth <= 768 ? 2 : 3;
        for (const ev of singles.slice(0, maxInline)) {
          const t = ev.all_day ? '' : fmtTime(ev.dtstart);
          h += `<div class="cal-event-row" data-uid="${esc(ev.uid)}" title="${esc(ev.summary)}">
            <span class="cal-event-row-dot" style="background:${esc(_calColor(ev))}"></span>
            ${t ? `<span class="cal-event-row-time">${t}</span>` : ''}
            <span class="cal-event-row-name">${esc(ev.summary)}</span>
          </div>`;
        }
        if (singles.length > maxInline) h += `<div class="cal-event-more-count">+${singles.length - maxInline}<span class="cal-more-word"> more</span></div>`;
      }
      h += '</div>';
    }
    let barSlot = 0;
    for (const md of multiDay) {
      const mdStart = localDateOf(md.dtstart);
      const mdEnd = mdEndDay(md);
      if (mdEnd < rowStart || mdStart > rowEnd) continue;
      const startCol = mdStart < rowStart ? 0 : Math.round((new Date(mdStart + 'T00:00:00') - rowStartCd) / 86400000);
      const endCol = mdEnd > rowEnd ? 6 : Math.round((new Date(mdEnd + 'T00:00:00') - rowStartCd) / 86400000);
      const span = endCol - startCol + 1;
      let startFrac = 0, endFrac = 1;
      if (!md.all_day) {
        const sDate = new Date(md.dtstart), eDate = new Date(md.dtend);
        if (!isNaN(sDate) && mdStart >= rowStart) {
          const midnight = new Date(sDate); midnight.setHours(0, 0, 0, 0);
          startFrac = Math.max(0, Math.min(1, (sDate - midnight) / 86400000));
        }
        if (!isNaN(eDate) && mdEnd <= rowEnd) {
          const midnight = new Date(eDate); midnight.setHours(0, 0, 0, 0);
          endFrac = Math.max(0, Math.min(1, (eDate - midnight) / 86400000));
          if (endFrac === 0) endFrac = 1;
        }
      }
      h += `<div class="cal-multiday" style="--col:${startCol};--span:${span};--slot:${barSlot};--start-frac:${startFrac.toFixed(4)};--end-frac:${endFrac.toFixed(4)};background:${esc(_calColor(md))};--cal-event-fg:${_calEventFg(md)}" data-uid="${esc(md.uid)}" title="${esc(md.summary)}">${esc(md.summary)}</div>`;
      barSlot++;
    }
    h += '</div>';
  }
  h += '</div>';
  h += _dayDetailHTML(_selectedDay || _today());
  h += '</div>';

  const prevGrid = body.querySelector('.cal-grid');
  const prevScroll = prevGrid ? prevGrid.scrollTop : 0;
  body.innerHTML = h;
  const newGrid = body.querySelector('.cal-grid');
  if (newGrid && prevScroll) newGrid.scrollTop = prevScroll;
  _wireAll(body);
}

// ── Week view ──

function _wkSetZoom(px) {
  const clamped = Math.max(WK_MIN_PX, Math.min(WK_MAX_PX, px));
  if (clamped === WEEK_HOUR_PX) return;
  const wrap = document.querySelector('.cal-wk-wrap');
  let hourAtTop = null;
  if (wrap) hourAtTop = wrap.scrollTop / WEEK_HOUR_PX;
  WEEK_HOUR_PX = clamped;
  localStorage.setItem('cal-wk-hour-px', String(clamped));
  if (hourAtTop != null) _wkScrollY = hourAtTop * WEEK_HOUR_PX;
  _render();
}

function _wkHours() { return WEEK_HOUR_END - WEEK_HOUR_START; }

function _wkFormatHourLabel(h) {
  if (!uses12h()) return `${String(h).padStart(2, '0')}:00`;
  const hh = ((h + 11) % 12) + 1;
  return `${hh} ${h < 12 ? 'AM' : 'PM'}`;
}

function _wkEventTopHeight(ev, dayStr) {
  const s = new Date(ev.dtstart), e = new Date(ev.dtend);
  const dayStart = new Date(dayStr + 'T00:00:00');
  const dayEnd = new Date(dayStart); dayEnd.setDate(dayEnd.getDate() + 1);
  const from = Math.max(s, dayStart), to = Math.min(e, dayEnd);
  const sMin = (from - dayStart) / 60000;
  const eMin = Math.max(sMin + 15, (to - dayStart) / 60000);
  const gridStart = WEEK_HOUR_START * 60;
  const top = (sMin - gridStart) * (WEEK_HOUR_PX / 60);
  const height = Math.max(18, (eMin - sMin) * (WEEK_HOUR_PX / 60) - 2);
  return { top, height };
}

async function _renderWeek() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const tk = _renderToken;
  const prevWrap = body.querySelector('.cal-wk-wrap');
  if (prevWrap && _wkScrollY == null) _wkScrollY = prevWrap.scrollTop;
  const prevScrollX = prevWrap ? prevWrap.scrollLeft : null;
  const [rs, re] = _weekRange(_currentDate);
  await _fetchEvents(rs, re);
  if (_isStale(tk)) return;
  const today = _today();
  const ws = new Date(rs + 'T00:00:00');
  const days = [];
  for (let i = 0; i < 7; i++) {
    const d = new Date(ws); d.setDate(ws.getDate() + i);
    days.push({ d, ds: ds(d), idx: i });
  }

  let railHtml = `<div class="cal-wk-rail">
    <div class="cal-wk-rail-spacer">
      <button class="cal-wk-zoom" id="cal-wk-zoom-out" title="Zoom out" aria-label="Zoom out">−</button>
      <button class="cal-wk-zoom" id="cal-wk-zoom-in" title="Zoom in" aria-label="Zoom in">+</button>
    </div>`;
  for (let hr = WEEK_HOUR_START; hr < WEEK_HOUR_END; hr++) {
    railHtml += `<div class="cal-wk-rail-cell" style="height:${WEEK_HOUR_PX}px;"><span>${_wkFormatHourLabel(hr)}</span></div>`;
  }
  railHtml += '</div>';

  let colsHtml = '<div class="cal-wk-cols">';
  for (const { d, ds: dayStr, idx } of days) {
    const isToday = dayStr === today;
    const dayEvents = _eventsForDay(dayStr);
    const allDayEvents = dayEvents.filter(e => e.all_day);
    const timedEvents = dayEvents.filter(e => !e.all_day);
    const isSun = d.getDay() === 0;
    colsHtml += `<div class="cal-wk-col${isToday ? ' cal-wk-today' : ''}${isSun && !_weekStartSun ? ' cal-wk-sun' : ''}${dayStr === _selectedDay ? ' cal-wk-selected' : ''}" data-date="${dayStr}">`;
    colsHtml += `<div class="cal-wk-col-head" data-date="${dayStr}" title="Select day"><span class="cal-wk-dn">${(_weekStartSun ? WEEKDAYS_SUN : WEEKDAYS)[idx]}</span><span class="cal-wk-dt">${d.getDate()}</span></div>`;
    colsHtml += '<div class="cal-wk-allday">';
    for (const ev of allDayEvents) {
      colsHtml += `<div class="cal-wk-allday-event" data-uid="${esc(ev.uid)}" style="background:${esc(_calColor(ev))};--cal-event-fg:${_calEventFg(ev)};" title="${esc(ev.summary)}">${esc(ev.summary)}</div>`;
    }
    colsHtml += '</div>';
    colsHtml += `<div class="cal-wk-grid" data-date="${dayStr}" style="height:${_wkHours() * WEEK_HOUR_PX}px;">`;
    for (let hr = WEEK_HOUR_START; hr < WEEK_HOUR_END; hr++) {
      colsHtml += `<div class="cal-wk-cell" data-hour="${hr}" style="height:${WEEK_HOUR_PX}px;" title="Click to select · double-click for a new event"></div>`;
    }
    if (isToday) {
      const now = new Date();
      const minSinceStart = (now.getHours() - WEEK_HOUR_START) * 60 + now.getMinutes();
      if (minSinceStart >= 0 && minSinceStart <= _wkHours() * 60) {
        colsHtml += `<div class="cal-wk-now" style="top:${minSinceStart * (WEEK_HOUR_PX / 60)}px;"></div>`;
      }
    }
    for (const ev of timedEvents) {
      const { top, height } = _wkEventTopHeight(ev, dayStr);
      const t = fmtTime(ev.dtstart) + '–' + fmtTime(ev.dtend);
      colsHtml += `<div class="cal-wk-block" data-uid="${esc(ev.uid)}" style="top:${top}px;height:${height}px;border-left-color:${esc(_calColor(ev))};background:color-mix(in srgb, ${esc(_calColor(ev))} 18%, var(--bg));" title="${esc(ev.summary)}">
        <div class="cal-wk-block-name">${esc(ev.summary)}</div>
        <div class="cal-wk-block-time">${t}</div>
      </div>`;
    }
    colsHtml += '</div></div>';
  }
  colsHtml += '</div>';

  let h = _headerHTML();
  h += `<div class="cal-main"><div class="cal-wk-wrap">${railHtml}${colsHtml}</div>`;
  h += _dayDetailHTML(_selectedDay || _today());
  h += '</div>';
  body.innerHTML = h;

  const wrap = body.querySelector('.cal-wk-wrap');
  if (wrap) {
    if (_wkScrollY != null) wrap.scrollTop = _wkScrollY;
    else if (!_wkScrolledOnce) wrap.scrollTop = (WK_DEFAULT_SCROLL_HOUR - WEEK_HOUR_START) * WEEK_HOUR_PX;
    _wkScrolledOnce = true;
    _wkScrollY = null;
    // A narrow screen scrolls the days sideways: stay put on a re-render, and
    // on opening the week start at the selected day (or today).
    if (prevScrollX != null) wrap.scrollLeft = prevScrollX;
    else if (wrap.scrollWidth > wrap.clientWidth) {
      const col = wrap.querySelector('.cal-wk-selected') || wrap.querySelector('.cal-wk-today');
      if (col) wrap.scrollLeft = col.offsetLeft;
    }
  }
  _wireAll(body);

  body.querySelector('#cal-wk-zoom-in')?.addEventListener('click', () => _wkSetZoom(WEEK_HOUR_PX + 12));
  body.querySelector('#cal-wk-zoom-out')?.addEventListener('click', () => _wkSetZoom(WEEK_HOUR_PX - 12));
  body.querySelectorAll('.cal-wk-col-head').forEach(el => el.addEventListener('click', () => _selectDay(el.dataset.date)));
  // Like the month grid: a click selects the day, a double-click opens a new event at that hour.
  body.querySelectorAll('.cal-wk-cell').forEach(cell => {
    cell.addEventListener('click', (e) => {
      if (e.target !== cell) return;
      _selectDay(cell.parentElement.dataset.date);
    });
    cell.addEventListener('dblclick', (e) => {
      if (e.target !== cell) return;
      const dayStr = cell.parentElement.dataset.date;
      const hr = parseInt(cell.dataset.hour, 10);
      _showEventForm(null, { date: dayStr, start: toHHMM(hr * 60), end: toHHMM(hr * 60 + 60), expand: true });
    });
  });
  // Blocks select their day too — details are read in the day panel beside the grid.
  body.querySelectorAll('.cal-wk-block, .cal-wk-allday-event').forEach(el => el.addEventListener('click', (e) => {
    e.stopPropagation();
    _selectDay(el.closest('.cal-wk-col')?.dataset.date);
  }));
}

// ── Year view ──

async function _renderYear() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const tk = _renderToken;
  const y = _currentDate.getFullYear();
  await _fetchEvents(`${y}-01-01`, `${y + 1}-01-01`);
  if (_isStale(tk)) return;
  const today = _today();
  let h = _headerHTML() + '<div class="cal-year">';
  for (let m = 0; m < 12; m++) {
    h += `<div class="cal-year-month" data-month="${m}"><div class="cal-year-month-title">${MON_SHORT[m]}</div><div class="cal-year-grid">`;
    for (const wd of (_weekStartSun ? ['S', 'M', 'T', 'W', 'T', 'F', 'S'] : ['M', 'T', 'W', 'T', 'F', 'S', 'S'])) h += `<div class="cal-year-wd">${wd}</div>`;
    const first = new Date(y, m, 1);
    const dow = _weekStartSun ? first.getDay() : (first.getDay() + 6) % 7;
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    for (let p = 0; p < dow; p++) h += '<div class="cal-year-cell"></div>';
    for (let d = 1; d <= daysInMonth; d++) {
      const dayStr = `${y}-${String(m + 1).padStart(2, '0')}-${String(d).padStart(2, '0')}`;
      const n = _eventsForDay(dayStr).length;
      let cls = 'cal-year-cell cal-year-day';
      if (dayStr === today) cls += ' cal-year-today';
      if (n) cls += ' cal-year-has';
      h += `<div class="${cls}" data-date="${dayStr}" title="${n ? n + ' event' + (n > 1 ? 's' : '') : ''}">${d}</div>`;
    }
    h += '</div></div>';
  }
  h += '</div>';
  body.innerHTML = h;
  _wireAll(body);
  body.querySelectorAll('.cal-year-month').forEach(el => el.addEventListener('click', (e) => {
    if (e.target.closest('.cal-year-day')) return;
    _currentDate = new Date(y, parseInt(el.dataset.month, 10), 1);
    _setView('month');
  }));
  body.querySelectorAll('.cal-year-day').forEach(el => el.addEventListener('click', () => {
    _currentDate = new Date(el.dataset.date + 'T00:00:00');
    _selectedDay = el.dataset.date;
    _setView('month');
  }));
}

// ── Agenda view ──

async function _renderAgenda() {
  const body = document.getElementById('cal-body');
  if (!body) return;
  const tk = _renderToken;
  const s = ds(_currentDate);
  const eDate = new Date(_currentDate); eDate.setMonth(eDate.getMonth() + 3);
  const e = ds(eDate);
  await _fetchEvents(s, e);
  if (_isStale(tk)) return;

  const visible = _events.filter(_eventVisible)
    .filter(ev => localDateOf(ev.dtstart) >= s && localDateOf(ev.dtstart) < e)
    .sort((a, b) => a.dtstart < b.dtstart ? -1 : 1);
  const byDate = new Map();
  for (const ev of visible) {
    const d = localDateOf(ev.dtstart);
    if (!byDate.has(d)) byDate.set(d, []);
    byDate.get(d).push(ev);
  }
  const today = _today();
  if (today >= s && today < e && !byDate.has(today)) byDate.set(today, []);
  const dates = [...byDate.keys()].sort();

  let h = _headerHTML() + '<div class="cal-agenda">';
  if (!dates.length) {
    h += `<div class="cal-empty cal-agenda-nothing"><span>No upcoming events</span> <a href="#" data-cal-create-event="1">Create event</a></div>`;
  } else {
    for (const date of dates) {
      const evs = byDate.get(date);
      const todayBadge = date === today ? ' <span class="cal-agenda-today-badge">Today</span>' : '';
      h += `<div class="cal-agenda-day${date === today ? ' is-today' : ''}"><div class="cal-agenda-date">${fmtDateLong(date)}${todayBadge}</div>`;
      if (!evs.length) h += '<div class="cal-agenda-empty">No events</div>';
      for (const ev of evs) {
        const t = ev.all_day ? 'All day' : fmtTime(ev.dtstart) + ' – ' + fmtTime(ev.dtend);
        h += `<div class="cal-agenda-event" data-uid="${esc(ev.uid)}">
          <div class="cal-event-dot" style="background:${esc(_calColor(ev))}"></div>
          <div class="cal-event-info">
            <div class="cal-event-name">${esc(ev.summary)}${_isRecurring(ev) ? `<span class="cal-recur-mark" title="Repeats">${ICONS.repeat}</span>` : ''}</div>
            <div class="cal-event-time">${t}${ev.location ? ' · ' + _locHTML(ev.location) : ''}</div>
          </div>
          <button class="cal-event-more" data-uid="${esc(ev.uid)}" title="More">${ICONS.more}</button>
        </div>`;
      }
      h += '</div>';
    }
  }
  h += '</div>';
  body.innerHTML = h;
  _wireAll(body);
  body.querySelectorAll('.cal-agenda-event').forEach(el => el.addEventListener('click', (e) => {
    if (e.target.closest('.cal-event-more')) return;
    const ev = _findEventByUid(el.dataset.uid);
    if (ev) _showEventForm(ev);
  }));
  body.querySelector('[data-cal-create-event]')?.addEventListener('click', (e) => { e.preventDefault(); _showEventForm(null); });
}

// ── Day detail panel (month + week, always visible to the right of the grid) ──

function _eventItemHTML(ev, withDate) {
  const t = ev.all_day ? 'All day' : fmtTime(ev.dtstart) + ' – ' + fmtTime(ev.dtend);
  const when = withDate ? `${fmtDateLong(localDateOf(ev.dtstart))} · ${t}` : t;
  return `<div class="cal-event-item" data-uid="${esc(ev.uid)}">
    <div class="cal-event-dot" style="background:${esc(_calColor(ev))}"></div>
    <div class="cal-event-info">
      <div class="cal-event-name">${esc(ev.summary)}${_isRecurring(ev) ? `<span class="cal-recur-mark" title="Repeats">${ICONS.repeat}</span>` : ''}</div>
      <div class="cal-event-time">${when}</div>
      ${ev.location ? `<div class="cal-event-loc">${_locHTML(ev.location)}</div>` : ''}
    </div>
    <button class="cal-event-more" data-uid="${esc(ev.uid)}" title="More">${ICONS.more}</button>
  </div>`;
}

function _dayDetailHTML(dateStr) {
  const isToday = dateStr === _today();
  let h = `<div class="cal-day-detail">
    <div class="cal-search-wrap">
      <span class="cal-search-icon">${ICONS.search}</span>
      <input type="search" class="cal-search-input cal-day-search" id="cal-search" placeholder="Search all loaded events…" value="${esc(_searchQuery)}" />
    </div>
    <div class="cal-detail-header">
      <span>${fmtDateLong(dateStr)}${isToday ? ' <span class="cal-detail-today">(Today)</span>' : ''}</span>
      <button class="cal-add-btn cal-add-btn-text cal-add-btn-sm" id="cal-add-day" title="New event"><span class="cal-add-plus">+</span><span class="cal-add-label">New</span></button>
    </div>`;
  if (_searchQuery) {
    const q = _searchQuery.toLowerCase();
    const results = Object.values(_allEvents).filter(_eventVisible).filter(e =>
      (e.summary || '').toLowerCase().includes(q) ||
      (e.description || '').toLowerCase().includes(q) ||
      (e.location || '').toLowerCase().includes(q)
    ).sort((a, b) => (a.dtstart || '').localeCompare(b.dtstart || ''));
    h += `<div class="cal-day-search-meta">${results.length} result${results.length !== 1 ? 's' : ''}</div>`;
    h += results.length ? results.map(ev => _eventItemHTML(ev, true)).join('') : '<div class="cal-empty">No events match</div>';
    return h + '</div>';
  }
  const evs = _eventsForDay(dateStr);
  h += evs.length ? evs.map(ev => _eventItemHTML(ev, false)).join('') : '<div class="cal-empty">No events</div>';
  return h + '</div>';
}

// Re-render only the results part of the day panel so the search input keeps focus.
function _updateDaySearchResults() {
  const dayDetail = document.querySelector('.cal-day-detail');
  if (!dayDetail) { _render(); return; }
  if (_searchQuery && !_selectedDay) _selectedDay = _today();
  const tmp = document.createElement('div');
  tmp.innerHTML = _dayDetailHTML(_selectedDay || _today());
  const fresh = tmp.querySelector('.cal-day-detail');
  const keep = dayDetail.querySelector('.cal-search-wrap');
  [...dayDetail.children].forEach(c => { if (c !== keep) c.remove(); });
  [...fresh.children].forEach(c => { if (!c.classList.contains('cal-search-wrap')) dayDetail.appendChild(c); });
  _wireEventItems(dayDetail);
  dayDetail.querySelector('#cal-add-day')?.addEventListener('click', () => _showEventForm(null, { date: _selectedDay || _today() }));
}

// ── Wiring ──

function _setView(v) {
  _view = v;
  localStorage.setItem('cal-view', v);
  _syncHash();
  _render();
}

// URL hash mirrors the view + date (`#week/2026-09-03`) so views are bookmarkable.
function _syncHash() {
  const target = `#${_view}/${ds(_currentDate)}`;
  if (location.hash !== target) history.replaceState(null, '', target);
}

function _applyHash() {
  const m = location.hash.match(/^#(month|week|year|agenda)(?:\/(\d{4}-\d{2}-\d{2}))?$/);
  if (!m) return;
  _view = m[1];
  if (m[2]) {
    const d = new Date(m[2] + 'T00:00:00');
    if (!isNaN(d)) _currentDate = d;
  }
}

function _step(dir) {
  const d = new Date(_currentDate);
  if (_view === 'week') d.setDate(d.getDate() + 7 * dir);
  else if (_view === 'year') d.setFullYear(d.getFullYear() + dir);
  else d.setMonth(d.getMonth() + dir, 1);
  _currentDate = d;
  _slideDir = dir;
  _syncHash();
  _render();
}

// Selecting a day re-renders the grid and refreshes the day panel beside it.
// Re-selecting the same day is a no-op so a double-click keeps its target element.
function _selectDay(dateStr) {
  if (!dateStr || _selectedDay === dateStr) return;
  _selectedDay = dateStr;
  _render();
}

function _wireEventItems(root) {
  root.querySelectorAll('.cal-event-item').forEach(it => it.addEventListener('click', (e) => {
    if (e.target.closest('.cal-event-more')) return;
    const ev = _findEventByUid(it.dataset.uid);
    if (ev) _showEventForm(ev);
  }));
  root.querySelectorAll('.cal-event-more').forEach(btn => btn.addEventListener('click', (e) => {
    e.stopPropagation();
    const ev = _findEventByUid(btn.dataset.uid);
    if (ev) _showEventMoreMenu(ev, btn);
  }));
}

function _wireAll(body) {
  body.querySelector('#cal-prev')?.addEventListener('click', () => _step(-1));
  body.querySelector('#cal-next')?.addEventListener('click', () => _step(1));
  body.querySelector('#cal-today')?.addEventListener('click', () => {
    _currentDate = new Date();
    _selectedDay = _today();
    _render();
  });
  body.querySelectorAll('.cal-view-btn').forEach(b => b.addEventListener('click', () => _setView(b.dataset.view)));
  body.querySelector('#cal-settings')?.addEventListener('click', _showCalSettings);
  body.querySelector('#cal-add')?.addEventListener('click', () => _showEventForm(null, { date: _selectedDay || _today() }));
  body.querySelector('#cal-add-day')?.addEventListener('click', () => _showEventForm(null, { date: _selectedDay || _today() }));
  body.querySelector('#cal-filter-toggle')?.addEventListener('click', () => {
    _filtersCollapsed = !_filtersCollapsed;
    localStorage.setItem('cal-filters-collapsed', _filtersCollapsed ? '1' : '0');
    _render();
  });
  body.querySelectorAll('.cal-filter-item[data-href]').forEach(chip => chip.addEventListener('click', () => {
    const href = chip.dataset.href;
    if (_hiddenCals.has(href)) _hiddenCals.delete(href); else _hiddenCals.add(href);
    localStorage.setItem('cal-hidden', JSON.stringify([..._hiddenCals]));
    _render();
  }));
  body.querySelector('#cal-sync')?.addEventListener('click', async () => {
    _refreshing = true;
    document.getElementById('cal-sync')?.classList.add('cal-syncing');
    _invalidateEvents();
    const minSpin = new Promise(r => setTimeout(r, 700));
    // Pull the ICS feeds first so the calendar reload sees their new events.
    let subs = null;
    try {
      subs = await _refreshSubscriptions();
    } catch (e) {
      console.error('Calendar: subscription refresh failed', e);
      subs = { failed: -1 };
    }
    await Promise.all([_fetchCalendars(), minSpin]);
    _refreshing = false;
    _refreshDone = true;
    _render();
    setTimeout(() => { _refreshDone = false; _render(); }, 900);
    if (subs && subs.failed) {
      toast(subs.failed > 0
        ? `Calendar refreshed — ${subs.failed} shared calendar${subs.failed === 1 ? '' : 's'} failed`
        : 'Calendar refreshed — shared calendars unreachable');
    } else if (subs) {
      toast(`Calendar refreshed — ${subs.refreshed} shared calendar${subs.refreshed === 1 ? '' : 's'} synced`);
    } else {
      toast('Calendar refreshed');
    }
  });

  // Month grid: click anywhere in a cell — event rows included — selects the day
  // (details are read in the day panel); double-click on empty space creates an event.
  body.querySelectorAll('.cal-day').forEach(cell => {
    cell.addEventListener('click', () => _selectDay(cell.dataset.date));
    cell.addEventListener('dblclick', (e) => {
      if (e.target.closest('.cal-event-row')) return;
      _showEventForm(null, { date: cell.dataset.date });
    });
  });
  // Multi-day bars float above the cells, so map the click back to the day under it.
  body.querySelectorAll('.cal-multiday').forEach(el => el.addEventListener('click', (e) => {
    e.stopPropagation();
    const cells = [...(el.parentElement?.querySelectorAll('.cal-day') || [])];
    const hit = cells.find(c => {
      const r = c.getBoundingClientRect();
      return e.clientX >= r.left && e.clientX < r.right;
    });
    if (hit) _selectDay(hit.dataset.date);
  }));

  _wireEventItems(body);

  // Search inside the day panel filters the whole loaded pool in place.
  const search = body.querySelector('#cal-search');
  if (search) {
    search.addEventListener('input', () => { _searchQuery = search.value.trim(); _updateDaySearchResults(); });
    search.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') { search.value = ''; _searchQuery = ''; _updateDaySearchResults(); }
    });
    if (_searchQuery) { search.focus(); search.setSelectionRange(search.value.length, search.value.length); }
  }
}

// ── Dropdown menu on an event row ──

function _closeMenus() {
  document.querySelectorAll('.cal-event-dropdown').forEach(d => d.remove());
}

function _showEventMoreMenu(ev, anchor) {
  _closeMenus();
  const dropdown = document.createElement('div');
  dropdown.className = 'cal-event-dropdown';
  const item = (icon, label, onClick, danger) => {
    const it = document.createElement('div');
    it.className = 'dropdown-item-compact' + (danger ? ' dropdown-item-danger' : '');
    it.innerHTML = `<span class="dropdown-icon">${icon}</span><span>${label}</span>`;
    it.addEventListener('click', (e) => { e.stopPropagation(); _closeMenus(); onClick(); });
    return it;
  };
  if (_isReadOnlyEvent(ev)) {
    dropdown.appendChild(item(ICONS.globe, 'Details', () => _showEventForm(ev)));
  } else {
    dropdown.appendChild(item(ICONS.edit, 'Edit', () => _showEventForm(ev)));
    dropdown.appendChild(item(ICONS.trash, 'Delete', () => _confirmAndDeleteEvent(ev), true));
  }
  document.body.appendChild(dropdown);

  const rect = anchor.getBoundingClientRect();
  const r = dropdown.getBoundingClientRect();
  const margin = 8;
  let left = rect.right - r.width;
  if (left + r.width > window.innerWidth - margin) left = window.innerWidth - margin - r.width;
  if (left < margin) left = margin;
  let top = rect.bottom + 4;
  if (top + r.height > window.innerHeight - margin) top = Math.max(margin, rect.top - 4 - r.height);
  dropdown.style.left = `${left}px`;
  dropdown.style.top = `${top}px`;

  const dismiss = (e) => {
    if (e.type === 'keydown' && e.key !== 'Escape') return;
    if (e.type === 'click' && (dropdown.contains(e.target) || e.target === anchor)) return;
    _closeMenus();
    document.removeEventListener('click', dismiss, true);
    document.removeEventListener('keydown', dismiss, true);
  };
  setTimeout(() => {
    document.addEventListener('click', dismiss, true);
    document.addEventListener('keydown', dismiss, true);
  }, 0);
}

// ── Confirm dialog ──

function _confirmDialog({ title, message, buttons }) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'cal-overlay';
    overlay.innerHTML = `<div class="cal-dialog" role="dialog" aria-modal="true">
      <div class="cal-dialog-title">${esc(title)}</div>
      ${message ? `<div class="cal-dialog-msg">${esc(message)}</div>` : ''}
      <div class="cal-dialog-actions">
        ${buttons.map(b => `<button class="cal-btn${b.primary ? ' cal-btn-primary' : ''}${b.danger ? ' cal-btn-danger' : ''}" data-value="${esc(b.value)}">${esc(b.label)}</button>`).join('')}
      </div>
    </div>`;
    const close = (v) => { overlay.remove(); document.removeEventListener('keydown', onKey); resolve(v); };
    const onKey = (e) => { if (e.key === 'Escape') close(null); };
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
    overlay.querySelectorAll('button').forEach(b => b.addEventListener('click', () => close(b.dataset.value)));
    document.addEventListener('keydown', onKey);
    document.body.appendChild(overlay);
    overlay.querySelector('.cal-btn-primary, .cal-btn-danger, button')?.focus();
  });
}

async function _confirmAndDeleteEvent(ev) {
  let scope = 'series';
  if (_isRecurring(ev) && ev.uid.includes('::')) {
    const choice = await _confirmDialog({
      title: `Delete "${ev.summary}"?`,
      message: 'This event repeats. Remove just this occurrence or the whole series?',
      buttons: [
        { label: 'This occurrence', value: 'occurrence' },
        { label: 'Whole series', value: 'series', danger: true },
        { label: 'Cancel', value: '' },
      ],
    });
    if (!choice) return;
    scope = choice;
  } else {
    const choice = await _confirmDialog({
      title: `Delete "${ev.summary}"?`,
      message: 'This cannot be undone.',
      buttons: [
        { label: 'Delete', value: 'series', danger: true },
        { label: 'Cancel', value: '' },
      ],
    });
    if (!choice) return;
  }
  try {
    await _deleteEvent(ev.uid, scope);
    toast(scope === 'occurrence' ? 'Occurrence removed' : 'Event deleted');
    _render();
  } catch (e) {
    toast(`Failed to delete: ${e.message}`);
  }
}

// ── Event form ──

function _clockFace(hhmm) {
  if (!hhmm) return '<span class="cal-hero-clock-hh">—</span><span class="cal-hero-sep"> : </span><span class="cal-hero-clock-mm">—</span>';
  const [h, m] = hhmm.split(':');
  let hh = parseInt(h, 10);
  if (uses12h()) hh = ((hh + 11) % 12) + 1;
  return `<span class="cal-hero-clock-hh">${String(hh).padStart(2, '0')}</span><span class="cal-hero-sep"> : </span><span class="cal-hero-clock-mm">${m}</span>`;
}

function _clockAmpm(hhmm) {
  if (!hhmm || !uses12h()) return '';
  return parseInt(hhmm.split(':')[0], 10) < 12 ? 'AM' : 'PM';
}

/**
 * Open the event form in the calendar body.
 * @param existing  event dict to edit, or null for a new event
 * @param defaults  { date, endDate, start, end, expand } for new events
 */
function _showEventForm(existing, defaults = {}) {
  const body = document.getElementById('cal-body');
  if (!body) return;
  _closeMenus();
  const isEdit = !!existing;
  const dStart = existing ? localDateOf(existing.dtstart) : (defaults.date || _today());
  let dEnd = existing && existing.dtend ? localDateOf(existing.dtend) : (defaults.endDate || dStart);
  // Exclusive end → inclusive for the form's end-date picker.
  if (existing && existing.all_day && dEnd > dStart) dEnd = addDays(dEnd, -1);
  else if (existing && !existing.all_day && fmtTime(existing.dtend) === '00:00' && dEnd > dStart) dEnd = addDays(dEnd, -1);
  const isMultiDay = dStart !== dEnd;
  const st = existing && !existing.all_day ? fmtTime(existing.dtstart) : (defaults.start || '09:00');
  let et = existing && !existing.all_day && existing.dtend ? fmtTime(existing.dtend) : (defaults.end || '10:00');
  if (existing && !existing.all_day && et === '00:00' && dEnd !== localDateOf(existing.dtend)) et = '24:00';
  const allDay = existing ? !!existing.all_day : !!(defaults.endDate && defaults.endDate !== defaults.date);

  const readOnly = isEdit && _isReadOnlyEvent(existing);
  const sourceCal = readOnly ? _calByHref(existing.calendar_href) : null;
  const writable = _writableCalendars();
  const calOpts = writable.map(c =>
    `<option value="${esc(c.href)}" ${existing && existing.calendar_href === c.href ? 'selected' : ''}>${esc(c.name)}</option>`
  ).join('');
  const hasDetails = !!(existing && (existing.location || existing.description || existing.rrule || existing.color || isMultiDay));
  const expanded = (isEdit && hasDetails) || !!defaults.expand || readOnly;
  const editingOccurrence = isEdit && !readOnly && existing.uid.includes('::');

  body.innerHTML = `<div class="cal-form cal-form-bespoke${expanded ? ' is-expanded' : ''}${readOnly ? ' cal-form-readonly' : ''}">
    <div class="cal-form-today">Today is <span>${fmtDateShort(_today())} · ${nowClock()}</span></div>
    <div class="cal-hero">
      <button type="button" class="cal-hero-time" id="cal-hero-time" title="Change time">
        <span class="cal-hero-clock" id="cal-hero-clock">${_clockFace(allDay ? '' : st)}</span>
        <span class="cal-hero-ampm" id="cal-hero-ampm">${_clockAmpm(allDay ? '' : st)}</span>
      </button>
      <button type="button" class="cal-hero-date" id="cal-hero-date" title="Change date">${fmtDateShort(dStart)}</button>
    </div>

    <div class="cal-title-wrap">
      <input type="text" id="cal-f-sum" placeholder=" " value="${esc(existing?.summary || '')}" class="cal-input cal-hero-title" autocomplete="off" maxlength="500" />
      <span class="cal-title-hint" aria-hidden="true">${isEdit ? 'Event title' : 'What’s happening?'}</span>
    </div>
    ${editingOccurrence ? '<div class="cal-form-note">This event repeats — changes apply to the whole series.</div>' : ''}
    ${readOnly ? `<div class="cal-form-note cal-form-note-sub">${ICONS.globe}From “${esc(sourceCal?.name || 'a subscribed calendar')}” — read-only</div>` : ''}

    <div class="cal-form-details" id="cal-form-details" aria-hidden="${expanded ? 'false' : 'true'}">
      <div class="cal-form-row">
        <input type="date" id="cal-f-date" value="${dStart}" class="cal-input" />
        <span class="cal-form-sep">to</span>
        <input type="date" id="cal-f-date-end" value="${dEnd}" class="cal-input" />
        <div class="cal-allday-ctrl">
          <span class="cal-allday-label">All day</span>
          <label class="admin-switch cal-allday-switch"><input type="checkbox" id="cal-f-allday" ${allDay ? 'checked' : ''} /><span class="admin-slider"></span></label>
        </div>
      </div>
      <div class="cal-form-row" id="cal-time-row" style="${allDay ? 'display:none' : ''}">
        <input type="time" id="cal-f-start" value="${st}" class="cal-input cal-input-time" />
        <span class="cal-form-sep">–</span>
        <input type="time" id="cal-f-end" value="${et === '24:00' ? '00:00' : et}" class="cal-input cal-input-time" />
      </div>
      ${readOnly && !existing.location ? '' : `<input type="text" id="cal-f-loc" placeholder="Location" value="${esc(existing?.location || '')}" class="cal-input" />`}
      ${readOnly && !existing.rrule ? '' : `<select id="cal-f-rrule" class="cal-input">
        ${RRULE_OPTIONS.map(o => `<option value="${o.value}" ${(existing?.rrule || '') === o.value ? 'selected' : ''}>${o.label}</option>`).join('')}
        ${readOnly && existing.rrule && !RRULE_OPTIONS.some(o => o.value === existing.rrule)
          ? `<option value="${esc(existing.rrule)}" selected>Repeats (${esc(existing.rrule)})</option>` : ''}
      </select>`}
      ${readOnly && !existing.description ? '' : `<textarea id="cal-f-desc" placeholder="Description" class="cal-input" rows="2">${esc(existing?.description || '')}</textarea>`}
      ${readOnly ? '' : `<div class="cal-form-row cal-form-row-tight">
        <label class="cal-form-label">Color</label>
        <div class="note-color-picker" id="cal-f-colors">
          ${CAL_COLORS.map(c => {
            const cur = existing?.color && CAL_COLORS.some(x => x.hex === existing.color) ? existing.color : '';
            const active = cur === c.hex;
            return `<span class="note-color-dot${active ? ' active' : ''}" data-color="${c.hex}" style="background:${c.hex || 'var(--border)'}" title="${c.name}"></span>`;
          }).join('')}
        </div>
      </div>`}
      ${!readOnly && writable.length > 1 ? `<div class="cal-form-row cal-form-row-tight"><label class="cal-form-label">Calendar</label><select id="cal-f-cal" class="cal-input cal-f-cal-select">${calOpts}</select></div>` : ''}
    </div>

    <div class="cal-form-actions">
      ${isEdit && !readOnly ? `<button id="cal-f-del" class="cal-btn cal-btn-danger">${ICONS.trash}Delete</button>` : ''}
      <button id="cal-f-cancel" class="cal-btn">${readOnly ? ICONS.x + 'Close' : ICONS.x + 'Cancel'}</button>
      ${readOnly ? '' : `<button id="cal-f-save" class="cal-btn cal-btn-primary">${isEdit ? ICONS.check + 'Save' : ICONS.plus + 'Create'}</button>`}
    </div>
  </div>`;

  const formEl = body.querySelector('.cal-form');
  const detailsEl = document.getElementById('cal-form-details');
  const titleInput = document.getElementById('cal-f-sum');
  const dateEl = document.getElementById('cal-f-date');
  const dateEndEl = document.getElementById('cal-f-date-end');
  const startEl = document.getElementById('cal-f-start');
  const endEl = document.getElementById('cal-f-end');
  const allDayEl = document.getElementById('cal-f-allday');
  const calSel = document.getElementById('cal-f-cal');

  const setExpanded = (on) => {
    formEl.classList.toggle('is-expanded', on);
    detailsEl.setAttribute('aria-hidden', on ? 'false' : 'true');
  };
  const syncHero = () => {
    const ad = allDayEl.checked;
    document.getElementById('cal-hero-clock').innerHTML = _clockFace(ad ? '' : startEl.value);
    document.getElementById('cal-hero-ampm').textContent = _clockAmpm(ad ? '' : startEl.value);
    document.getElementById('cal-hero-date').textContent = fmtDateShort(dateEl.value) || 'Pick a date';
  };
  const applyTint = (hex) => {
    if (hex) formEl.style.setProperty('--ev-color', hex); else formEl.style.removeProperty('--ev-color');
  };
  const tintCalSel = () => {
    if (!calSel) return;
    const c = _calendars.find(x => x.href === calSel.value);
    calSel.style.background = `color-mix(in srgb, ${(c && c.color) || 'var(--accent)'} 16%, var(--bg))`;
  };

  if (readOnly) {
    applyTint(existing?.color && CAL_COLORS.some(x => x.hex === existing.color) ? existing.color : '');
    formEl.querySelectorAll('input, textarea, select, .cal-hero-time, .cal-hero-date')
      .forEach(el => { el.disabled = true; el.tabIndex = -1; });
    const close = () => { document.removeEventListener('keydown', onCloseKey); _render(); };
    const onCloseKey = (e) => {
      if (e.key === 'Escape' && document.body.contains(formEl) && !document.querySelector('.cal-overlay')) close();
    };
    document.addEventListener('keydown', onCloseKey);
    document.getElementById('cal-f-cancel').addEventListener('click', close);
    return;
  }

  titleInput.addEventListener('focus', () => setExpanded(true), { once: true });
  titleInput.addEventListener('input', () => setExpanded(true), { once: true });
  titleInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); document.getElementById('cal-f-save').click(); } });
  document.getElementById('cal-hero-time').addEventListener('click', () => {
    setExpanded(true);
    if (allDayEl.checked) { allDayEl.checked = false; allDayEl.dispatchEvent(new Event('change')); }
    setTimeout(() => { startEl.focus(); try { startEl.showPicker?.(); } catch { /* not supported */ } }, 60);
  });
  document.getElementById('cal-hero-date').addEventListener('click', () => {
    setExpanded(true);
    setTimeout(() => { dateEl.focus(); try { dateEl.showPicker?.(); } catch { /* not supported */ } }, 60);
  });
  allDayEl.addEventListener('change', () => {
    document.getElementById('cal-time-row').style.display = allDayEl.checked ? 'none' : '';
    syncHero();
  });
  dateEl.addEventListener('change', () => {
    if (dateEndEl.value < dateEl.value) dateEndEl.value = dateEl.value;
    syncHero();
  });
  dateEndEl.addEventListener('change', () => { if (dateEndEl.value < dateEl.value) dateEndEl.value = dateEl.value; });

  // Shifting the start keeps the duration; typing a time in the title moves the start.
  let prevStartMin = toMin(startEl.value);
  startEl.addEventListener('input', () => {
    const s = toMin(startEl.value), e = toMin(endEl.value);
    if (s != null && prevStartMin != null && e != null && dateEl.value === dateEndEl.value) {
      const dur = e > prevStartMin ? e - prevStartMin : 60;
      endEl.value = toHHMM(s + dur);
    }
    prevStartMin = s;
    syncHero();
  });
  titleInput.addEventListener('input', () => {
    if (allDayEl.checked) return;
    const tt = parseTitleTime(titleInput.value);
    if (!tt) return;
    const newStart = toHHMM(tt.h * 60 + tt.m);
    if (startEl.value === newStart) return;
    startEl.value = newStart;
    startEl.dispatchEvent(new Event('input'));
  });

  document.querySelectorAll('#cal-f-colors .note-color-dot').forEach(dot => dot.addEventListener('click', () => {
    document.querySelectorAll('#cal-f-colors .note-color-dot').forEach(d => d.classList.remove('active'));
    dot.classList.add('active');
    applyTint(dot.dataset.color || '');
  }));
  applyTint(existing?.color && CAL_COLORS.some(x => x.hex === existing.color) ? existing.color : '');
  if (calSel) { calSel.addEventListener('change', tintCalSel); tintCalSel(); }

  const cancel = () => _render();
  document.getElementById('cal-f-cancel').addEventListener('click', cancel);
  const onKey = (e) => { if (e.key === 'Escape' && document.body.contains(formEl) && !document.querySelector('.cal-overlay')) { document.removeEventListener('keydown', onKey); cancel(); } };
  document.addEventListener('keydown', onKey);

  document.getElementById('cal-f-save').addEventListener('click', async () => {
    const summary = titleInput.value.trim();
    if (!summary) { toast('Title required'); titleInput.focus(); return; }
    const dv = dateEl.value;
    const dvEnd = dateEndEl.value || dv;
    if (!dv) { toast('Pick a date'); return; }
    const isAD = allDayEl.checked;
    const activeDot = document.querySelector('#cal-f-colors .note-color-dot.active');
    let dtstart, dtend;
    if (isAD) {
      dtstart = dv;
      dtend = addDays(dvEnd < dv ? dv : dvEnd, 1); // exclusive end
    } else {
      const startVal = startEl.value || '09:00';
      const endVal = endEl.value || '10:00';
      const startDt = new Date(`${dv}T${startVal}:00`);
      let endDt = new Date(`${dvEnd}T${endVal}:00`);
      if (dv === dvEnd && endVal === '00:00') endDt = new Date(`${addDays(dvEnd, 1)}T00:00:00`);
      if (isNaN(startDt) || isNaN(endDt)) { toast('Invalid time'); return; }
      if (endDt <= startDt) { toast('End time must be after start time'); return; }
      dtstart = `${dv}T${startVal}:00${tzOffset(startDt)}`;
      dtend = `${ds(endDt)}T${toHHMM(endDt.getHours() * 60 + endDt.getMinutes())}:00${tzOffset(endDt)}`;
    }
    const payload = {
      summary,
      dtstart,
      dtend,
      all_day: isAD,
      description: document.getElementById('cal-f-desc').value,
      location: document.getElementById('cal-f-loc').value.trim(),
      rrule: document.getElementById('cal-f-rrule').value || '',
      calendar_href: calSel?.value || existing?.calendar_href || writable[0]?.href || null,
      color: activeDot?.dataset.color || '',
    };
    const saveBtn = document.getElementById('cal-f-save');
    saveBtn.disabled = true;
    try {
      if (isEdit) await _updateEvent(existing.uid, payload);
      else await _createEvent(payload);
      document.removeEventListener('keydown', onKey);
      toast(isEdit ? 'Event saved' : 'Event created');
      _selectedDay = dv;
      _currentDate = new Date(dv + 'T00:00:00');
      if (_view === 'year' || _view === 'agenda') _view = 'month';
      _render();
    } catch (e) {
      saveBtn.disabled = false;
      toast(`Failed to save: ${e.message}`);
    }
  });
  document.getElementById('cal-f-del')?.addEventListener('click', () => _confirmAndDeleteEvent(existing));

  if (!isEdit) setTimeout(() => titleInput.focus(), 30);
}

// ── Settings panel ──

async function _showCalSettings() {
  const existing = document.getElementById('cal-settings-panel');
  if (existing) { existing.remove(); return; }

  const overlay = document.createElement('div');
  overlay.id = 'cal-settings-panel';
  overlay.className = 'cal-overlay';

  const localRow = (c) => `
    <div class="cal-settings-row" data-id="${esc(c.href)}">
      <input type="color" value="${esc(c.color || '#5b8abf')}" class="cal-s-color" title="Calendar colour" list="cal-palette" />
      <input type="text" value="${esc(c.name)}" class="cal-s-name" maxlength="120" />
      <button class="cal-s-del" title="Delete calendar">${ICONS.trash}</button>
    </div>`;

  const subStatus = (c) => c.last_sync_error
    ? `<span class="cal-sub-status cal-sub-status-err" title="${esc(c.last_sync_error)}">${ICONS.alert}${esc(c.last_sync_error)}</span>`
    : `<span class="cal-sub-status" title="${esc(c.ics_url)}">Synced ${esc(fmtAgo(c.last_sync_at))} · ${esc(shortUrl(c.ics_url))}</span>`;

  const subRow = (c) => `
    <div class="cal-settings-row cal-sub-row${c.last_sync_error ? ' has-error' : ''}" data-id="${esc(c.href)}">
      <input type="color" value="${esc(c.color || '#5b8abf')}" class="cal-s-color" title="Calendar colour" list="cal-palette" />
      <div class="cal-sub-main">
        <input type="text" value="${esc(c.name)}" class="cal-s-name" maxlength="120" />
        ${subStatus(c)}
      </div>
      <button class="cal-s-refresh" title="Refresh now">${ICONS.refresh}</button>
      <button class="cal-s-del" title="Unsubscribe">${ICONS.trash}</button>
    </div>`;

  const renderLocal = () => _writableCalendars().map(localRow).join('');
  const renderSubs = () => {
    const subs = _calendars.filter(c => c.read_only);
    return subs.length
      ? subs.map(subRow).join('')
      : '<div class="cal-sub-empty">Subscribe to an ICS link to see someone else’s calendar here.</div>';
  };

  overlay.innerHTML = `
    <div class="cal-window cal-settings-window">
      <div class="cal-window-header">
        <h4>Calendar Settings</h4>
        <button class="close-btn" id="cal-settings-close" title="Close" aria-label="Close"></button>
      </div>
      <div class="cal-settings-body">
        <div>
          <div class="cal-settings-label">Your calendars</div>
          <div id="cal-settings-list">${renderLocal()}</div>
          <datalist id="cal-palette">${CALENDAR_PALETTE.map(c => `<option value="${c}">`).join('')}</datalist>
          <button class="cal-btn" id="cal-settings-add" style="margin-top:8px;">${ICONS.plus}New calendar</button>
        </div>
        <div class="cal-settings-section">
          <div class="cal-settings-label">Shared calendars ${ICONS.globe}</div>
          <div id="cal-sub-list">${renderSubs()}</div>
          <div class="cal-sub-add" id="cal-sub-add" hidden>
            <input type="url" id="cal-sub-url" class="cal-input" placeholder="https://…/calendar.ics or webcal://…" autocomplete="off" spellcheck="false" />
            <input type="text" id="cal-sub-name" class="cal-input" placeholder="Name (optional — taken from the feed)" maxlength="120" autocomplete="off" />
            <div class="cal-sub-msg" id="cal-sub-msg" hidden></div>
            <div class="cal-sub-add-actions">
              <button class="cal-btn" id="cal-sub-cancel">${ICONS.x}Cancel</button>
              <button class="cal-btn cal-btn-primary" id="cal-sub-save">${ICONS.plus}Subscribe</button>
            </div>
          </div>
          <button class="cal-btn" id="cal-sub-show" style="margin-top:8px;">${ICONS.link}Add shared calendar</button>
          <div class="cal-settings-hint">Read-only. Paste the “secret” / ICS link from Google Calendar, Outlook, Nextcloud or any public feed.</div>
        </div>
        <div class="cal-settings-section">
          <div class="cal-settings-label">Week starts on</div>
          <div class="cal-view-toggle">
            <button id="cal-wstart-mon" class="cal-view-btn${!_weekStartSun ? ' active' : ''}" type="button">Monday</button>
            <button id="cal-wstart-sun" class="cal-view-btn${_weekStartSun ? ' active' : ''}" type="button">Sunday</button>
          </div>
        </div>
        <div class="cal-settings-section">
          <div class="cal-settings-label">Appearance</div>
          <div class="cal-view-toggle">
            <button id="cal-theme-dark" class="cal-view-btn${!_isLight() ? ' active' : ''}" type="button">Dark</button>
            <button id="cal-theme-light" class="cal-view-btn${_isLight() ? ' active' : ''}" type="button">Light</button>
          </div>
        </div>
      </div>
    </div>`;
  document.body.appendChild(overlay);

  const cleanup = () => { overlay.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = (e) => { if (e.key === 'Escape') cleanup(); };
  document.addEventListener('keydown', onKey);
  overlay.querySelector('#cal-settings-close').addEventListener('click', cleanup);
  overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(); });

  const setWeekStart = (sun) => {
    _weekStartSun = sun;
    localStorage.setItem('cal-week-start', sun ? 'sun' : 'mon');
    overlay.querySelector('#cal-wstart-mon').classList.toggle('active', !sun);
    overlay.querySelector('#cal-wstart-sun').classList.toggle('active', sun);
    _invalidateEvents();
    _render();
  };
  overlay.querySelector('#cal-wstart-mon').addEventListener('click', () => setWeekStart(false));
  overlay.querySelector('#cal-wstart-sun').addEventListener('click', () => setWeekStart(true));
  overlay.querySelector('#cal-theme-dark').addEventListener('click', () => { _setTheme(false); overlay.querySelector('#cal-theme-dark').classList.add('active'); overlay.querySelector('#cal-theme-light').classList.remove('active'); });
  overlay.querySelector('#cal-theme-light').addEventListener('click', () => { _setTheme(true); overlay.querySelector('#cal-theme-light').classList.add('active'); overlay.querySelector('#cal-theme-dark').classList.remove('active'); });

  const refreshLists = () => {
    overlay.querySelector('#cal-settings-list').innerHTML = renderLocal();
    overlay.querySelector('#cal-sub-list').innerHTML = renderSubs();
    wireRows();
  };

  function wireRows() {
    overlay.querySelectorAll('.cal-settings-row').forEach(row => {
      const id = row.dataset.id;
      const nameEl = row.querySelector('.cal-s-name');
      const colorEl = row.querySelector('.cal-s-color');
      const save = async (payload) => {
        try {
          await api(`/calendars/${encodeURIComponent(id)}`, { method: 'PUT', body: JSON.stringify(payload) });
          await _fetchCalendars();
          _invalidateEvents();
          _render();
        } catch (e) { toast(`Failed to update calendar: ${e.message}`); }
      };
      nameEl.addEventListener('change', () => {
        const name = nameEl.value.trim();
        if (!name) { nameEl.value = _calByHref(id)?.name || ''; return; }
        save({ name });
      });
      nameEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') nameEl.blur(); });
      colorEl.addEventListener('change', () => save({ color: colorEl.value }));

      row.querySelector('.cal-s-refresh')?.addEventListener('click', async (e) => {
        const btn = e.currentTarget;
        btn.classList.add('cal-syncing');
        btn.disabled = true;
        try {
          const data = await api(`/calendars/${encodeURIComponent(id)}/refresh`, { method: 'POST' });
          await _fetchCalendars();
          _invalidateEvents();
          refreshLists();
          _render();
          toast(data.unchanged
            ? 'Already up to date'
            : `${_calByHref(id)?.name || 'Calendar'} synced — ${data.count} event${data.count === 1 ? '' : 's'}`);
        } catch (err) {
          btn.classList.remove('cal-syncing');
          btn.disabled = false;
          await _fetchCalendars();   // the failure is recorded on the calendar
          refreshLists();
          toast(`Refresh failed: ${err.message}`);
        }
      });

      row.querySelector('.cal-s-del').addEventListener('click', async () => {
        const cal = _calByHref(id);   // re-read: a rename may have landed since wiring
        const isSub = !!cal?.read_only;
        const ok = await _confirmDialog({
          title: isSub ? `Unsubscribe from "${cal?.name || ''}"?` : `Delete calendar "${cal?.name || ''}"?`,
          message: isSub
            ? 'Its events disappear from your calendar. The shared calendar itself is not affected.'
            : 'Every event in this calendar will be deleted too.',
          buttons: [{ label: isSub ? 'Unsubscribe' : 'Delete', value: 'yes', danger: true }, { label: 'Cancel', value: '' }],
        });
        if (!ok) return;
        try {
          await api(`/calendars/${encodeURIComponent(id)}`, { method: 'DELETE' });
          _hiddenCals.delete(id);
          localStorage.setItem('cal-hidden', JSON.stringify([..._hiddenCals]));
          await _fetchCalendars();
          _invalidateEvents();
          refreshLists();
          _render();
          toast(isSub ? 'Unsubscribed' : 'Calendar deleted');
        } catch (e) { toast(`Failed to delete calendar: ${e.message}`); }
      });
    });
  }
  wireRows();

  overlay.querySelector('#cal-settings-add').addEventListener('click', async () => {
    const used = new Set(_calendars.map(c => c.color));
    const color = CALENDAR_PALETTE.find(c => !used.has(c)) || CALENDAR_PALETTE[_calendars.length % CALENDAR_PALETTE.length];
    try {
      await api('/calendars', { method: 'POST', body: JSON.stringify({ name: 'New calendar', color }) });
      await _fetchCalendars();
      refreshLists();
      const rows = overlay.querySelectorAll('#cal-settings-list .cal-s-name');
      const last = rows[rows.length - 1];
      if (last) { last.focus(); last.select(); }
      _render();
    } catch (e) { toast(`Failed to create calendar: ${e.message}`); }
  });

  // ── Subscribe to a shared ICS feed ──
  const addBox = overlay.querySelector('#cal-sub-add');
  const showBtn = overlay.querySelector('#cal-sub-show');
  const urlEl = overlay.querySelector('#cal-sub-url');
  const subNameEl = overlay.querySelector('#cal-sub-name');
  const msgEl = overlay.querySelector('#cal-sub-msg');
  const saveBtn = overlay.querySelector('#cal-sub-save');

  const setMsg = (text, kind) => {
    msgEl.hidden = !text;
    msgEl.textContent = text || '';
    msgEl.className = `cal-sub-msg${kind ? ` cal-sub-msg-${kind}` : ''}`;
  };
  const openAdd = (open) => {
    addBox.hidden = !open;
    showBtn.hidden = open;
    if (open) { setMsg(''); urlEl.focus(); }
    else { urlEl.value = ''; subNameEl.value = ''; }
  };
  showBtn.addEventListener('click', () => openAdd(true));
  overlay.querySelector('#cal-sub-cancel').addEventListener('click', () => openAdd(false));

  const subscribe = async () => {
    const url = urlEl.value.trim();
    if (!url) { setMsg('Paste the calendar’s ICS link first.', 'err'); urlEl.focus(); return; }
    // The server fetches the feed before answering, so this can take a moment.
    setMsg('Fetching calendar…', 'busy');
    saveBtn.disabled = true;
    try {
      const body = { url };
      const name = subNameEl.value.trim();
      if (name) body.name = name;
      const data = await api('/subscriptions', { method: 'POST', body: JSON.stringify(body) });
      await _fetchCalendars();
      _invalidateEvents();
      openAdd(false);
      refreshLists();
      _render();
      toast(`Subscribed to ${data.calendar?.name || 'calendar'} — ${data.count} event${data.count === 1 ? '' : 's'}`);
    } catch (e) {
      setMsg(e.message || 'Could not add that calendar.', 'err');
    } finally {
      saveBtn.disabled = false;
    }
  };
  saveBtn.addEventListener('click', subscribe);
  [urlEl, subNameEl].forEach(el => el.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); subscribe(); }
  }));
}

// ── Theme ──

function _isLight() { return document.documentElement.classList.contains('light'); }

function _setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  localStorage.setItem('cal-theme', light ? 'light' : 'dark');
  const btn = document.getElementById('cal-theme-toggle');
  if (btn) { btn.innerHTML = light ? ICONS.moon : ICONS.sun; btn.title = light ? 'Switch to dark theme' : 'Switch to light theme'; }
}

// ── Keyboard shortcuts ──

function _onGlobalKey(e) {
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if (['input', 'textarea', 'select'].includes(tag)) return;
  if (document.querySelector('.cal-overlay, .cal-form')) return;
  if (e.key === 'ArrowLeft') { _step(-1); e.preventDefault(); }
  else if (e.key === 'ArrowRight') { _step(1); e.preventDefault(); }
  else if (e.key === 't' || e.key === 'T') { _currentDate = new Date(); _selectedDay = _today(); _render(); }
  else if (e.key === 'n' || e.key === 'N') { _showEventForm(null, { date: _selectedDay || _today() }); }
  else if (e.key === 'w' || e.key === 'W') _setView('week');
  else if (e.key === 'm' || e.key === 'M') _setView('month');
  else if (e.key === 'y' || e.key === 'Y') _setView('year');
  else if (e.key === 'a' || e.key === 'A') _setView('agenda');
  else if (e.key === 'Escape' && _selectedDay) { _selectedDay = null; _searchQuery = ''; _render(); }
}

// ── Init ──

async function init() {
  _setTheme(localStorage.getItem('cal-theme') === 'light');
  document.getElementById('cal-theme-toggle')?.addEventListener('click', () => _setTheme(!_isLight()));
  document.addEventListener('keydown', _onGlobalKey);
  _applyHash();
  window.addEventListener('hashchange', () => { _applyHash(); _render(); });
  await _fetchCalendars();
  _syncHash();
  _render();
}

init();
