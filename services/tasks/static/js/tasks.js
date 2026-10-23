/**
 * Tasks module — chores that repeat from when they were last done, daily
 * routines, a who-does-what split and a one-task "what now?" card, backed by
 * the FastAPI service under /api/tasks.
 */

import {
  PERSON_PALETTE, SLOTS, UNITS, ICONS, SLOT_ICONS,
  esc, fmtDateLong, fmtDue, fmtDueInline, fmtAgo, fmtInterval,
} from './utils.js';

const API = (window.TASKS_BASE || '') + '/api/tasks';
const SOON_DAYS = 7;
const DONE_RECENT_DAYS = 30; // finished one-offs shown before "Show older"
const REFRESH_MS = 5 * 60 * 1000;

// ── State ──

let _data = null;        // { today, slot, people, tasks, routines }
let _loadError = null;
let _view = localStorage.getItem('tasks-view') || 'chores';
if (!['chores', 'routines', 'split'].includes(_view)) _view = 'chores';
let _person = localStorage.getItem('tasks-person') || '';
let _me = localStorage.getItem('tasks-me') || '';
let _doneOpen = false; // "Done" section expanded
let _doneAll = false;  // "Done" section showing everything, not just the last month

// ── Toasts ──

let _toastTimer = null;
function toast(msg, action) {
  let el = document.getElementById('tk-toast');
  if (!el) {
    el = document.createElement('div');
    el.id = 'tk-toast';
    el.className = 'tk-toast';
    document.body.appendChild(el);
  }
  el.innerHTML = `<span>${esc(msg)}</span>${action ? `<button class="tk-toast-action" type="button">${esc(action.label)}</button>` : ''}`;
  if (action) {
    el.querySelector('.tk-toast-action').addEventListener('click', () => {
      el.classList.remove('show');
      action.onClick();
    });
  }
  el.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => el.classList.remove('show'), action ? 6000 : 2600);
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

const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}) });
const put = (path, body) => api(path, { method: 'PUT', body: JSON.stringify(body || {}) });
const del = (path) => api(path, { method: 'DELETE' });

async function _load() {
  try {
    _data = await api('/overview');
    _loadError = null;
    if (_person && !_data.people.some(p => p.id === _person)) _setPerson('');
    if (_me && !_data.people.some(p => p.id === _me)) _setMe('');
  } catch (e) {
    console.error('Tasks: failed to load', e);
    _loadError = e.message || 'Could not reach the tasks service.';
  }
}

async function _reload() {
  await _load();
  _render();
}

// ── Lookups ──

function _personById(id) { return _data?.people.find(p => p.id === id) || null; }

// Whether an item shows up for the focused person: theirs, or anyone's.
function _forFocus(assigneeId) { return !_person || !assigneeId || assigneeId === _person; }

function _setPerson(id) {
  _person = id;
  localStorage.setItem('tasks-person', id);
}

function _setMe(id) {
  _me = id;
  localStorage.setItem('tasks-me', id);
}

// Who "what now?" picks for: the current user, else whoever the list is filtered to.
function _pickFor() { return _me || _person; }

function _whoHTML(assigneeId, { compact = false } = {}) {
  const p = _personById(assigneeId);
  if (!p) return compact ? '' : '<span class="tk-who tk-who-anyone">Anyone</span>';
  return `<span class="tk-who" style="--c:${esc(p.color)}"><span class="tk-dot"></span>${esc(p.name)}</span>`;
}

function _taskMeta(t) {
  const bits = [];
  if (t.repeats) bits.push(`${ICONS.repeat}<span>${esc(fmtInterval(t.interval_value, t.interval_unit))} after done</span>`);
  if (t.last_done_at) {
    const by = _personById(t.last_done_by);
    bits.push(`<span>last done ${esc(fmtAgo(t.last_done_at))}${by ? ` by ${esc(by.name)}` : ''}</span>`);
  } else if (t.repeats) {
    bits.push('<span>not done yet</span>');
  }
  if (!t.repeats && t.notes) bits.push(`<span class="tk-item-notes">${esc(t.notes.split('\n')[0])}</span>`);
  return bits.join('<span class="tk-sep">·</span>');
}

function _dueClass(t) {
  if (!t.due_date) return 'tk-due-whenever';
  if (t.is_due) return 'tk-due-ready';
  return t.days_until <= SOON_DAYS ? 'tk-due-soon' : 'tk-due-later';
}

function _bucketTasks(tasks) {
  const b = { now: [], soon: [], later: [], whenever: [] };
  for (const t of tasks) {
    if (!t.due_date) b.whenever.push(t);
    else if (t.is_due) b.now.push(t);
    else if (t.days_until <= SOON_DAYS) b.soon.push(t);
    else b.later.push(t);
  }
  const byDue = (a, z) => (a.due_date < z.due_date ? -1 : a.due_date > z.due_date ? 1 : 0);
  b.now.sort(byDue); b.soon.sort(byDue); b.later.sort(byDue);
  return b;
}

// ── Render ──

function _render() {
  const body = document.getElementById('tk-body');
  if (!body) return;
  if (!_data) { _renderError(body); return; }

  const empty = !_data.tasks.length && !_data.routines.length;
  let main;
  if (empty) main = _emptyStateHTML();
  else if (_view === 'routines') main = _routinesHTML();
  else if (_view === 'split') main = _splitHTML();
  else main = _choresHTML();

  body.innerHTML = _headerHTML() + `<div class="tk-main tk-view-${_view}">${main}</div>`;
  _wire(body);
}

function _renderError(body) {
  body.innerHTML = `
    <div class="tk-empty-state">
      <span style="opacity:0.3">${ICONS.task}</span>
      <div class="tk-empty-title">Tasks unavailable</div>
      <div class="tk-empty-msg">${esc(_loadError || 'Could not reach the tasks service.')}</div>
      <button class="tk-btn tk-btn-primary" id="tk-retry">Retry</button>
    </div>`;
  document.getElementById('tk-retry')?.addEventListener('click', _reload);
}

function _headerHTML() {
  const views = [['chores', 'Chores'], ['routines', 'Routines'], ['split', 'Who does what']];
  return `<header class="tk-header">
    <div class="tk-toolbar">
      <div class="tk-toolbar-nav">
        <span class="tk-title">${esc(fmtDateLong(_data.today))}</span>
        ${_data.people.length ? _meSelectHTML() : ''}
      </div>
      <div class="tk-toolbar-right">
        <div class="tk-view-toggle">
          ${views.map(([v, label]) => `<button class="tk-view-btn${_view === v ? ' active' : ''}" data-view="${v}">${label}</button>`).join('')}
        </div>
        <button class="tk-nav tk-icon-btn" id="tk-settings" title="Settings">${ICONS.gear}</button>
        <button class="tk-add-btn" id="tk-add" title="New chore or routine"><span class="tk-add-plus">+</span><span class="tk-add-label">New</span></button>
        <button class="tk-now-btn" id="tk-now" title="Show one thing to do now (W)">${ICONS.spark}<span>What now?</span></button>
      </div>
    </div>
    ${_view !== 'split' && _data.people.length ? _peopleChipsHTML() : ''}
  </header>`;
}

function _meSelectHTML() {
  const me = _personById(_me);
  return `<label class="tk-me${me ? '' : ' tk-me-unset'}" title="Who is using Tasks right now. Chores you tick off are credited to you, and “What now?” picks for you."${me ? ` style="--c:${esc(me.color)}"` : ''}>
    <span class="tk-me-label">I am</span>
    ${me ? '<span class="tk-dot"></span>' : ''}
    <select class="tk-me-select" id="tk-me" aria-label="Who is using Tasks">
      <option value=""${_me ? '' : ' selected'}>Anyone</option>
      ${_data.people.map(p => `<option value="${esc(p.id)}"${p.id === _me ? ' selected' : ''}>${esc(p.name)}</option>`).join('')}
    </select>
  </label>`;
}

function _peopleChipsHTML() {
  const chip = (id, name, color) => `<button class="tk-filter-item${_person === id ? ' active' : ''}" data-person="${esc(id)}"${color ? ` style="--c:${esc(color)}"` : ''}>
      ${color ? '<span class="tk-dot"></span>' : ICONS.users}${esc(name)}</button>`;
  return `<div class="tk-filters">
    ${chip('', 'Everyone', '')}
    ${_data.people.map(p => chip(p.id, p.name, p.color)).join('')}
  </div>`;
}

function _emptyStateHTML() {
  return `<div class="tk-empty-state">
    <span style="opacity:0.3">${ICONS.task}</span>
    <div class="tk-empty-title">Nothing here yet</div>
    <div class="tk-empty-msg">Add a chore that repeats from when it was last done, or a morning or evening checklist. Add the people in your home to split who does what.</div>
    <div class="tk-empty-actions">
      <button class="tk-btn tk-btn-primary" id="tk-empty-chore">${ICONS.plus}New chore</button>
      <button class="tk-btn" id="tk-empty-routine">${ICONS.list}New routine</button>
      ${_data.people.length ? '' : `<button class="tk-btn" id="tk-empty-people">${ICONS.users}Add people</button>`}
    </div>
  </div>`;
}

// ── Chores view ──

function _taskRowHTML(t, { compact = false } = {}) {
  return `<div class="tk-item${compact ? ' tk-item-compact' : ''}" data-task="${esc(t.id)}">
    <button class="tk-check" data-done="${esc(t.id)}" title="Mark done" aria-label="Mark “${esc(t.title)}” done">${ICONS.check}</button>
    <div class="tk-item-info">
      <div class="tk-item-name">${esc(t.title)}</div>
      ${compact ? '' : `<div class="tk-item-meta">${_taskMeta(t)}</div>`}
    </div>
    <span class="tk-due ${_dueClass(t)}">${esc(fmtDue(t))}${t.due_time ? ` · ${esc(t.due_time)}` : ''}</span>
    ${compact ? '' : _whoHTML(t.assignee_id)}
    ${compact ? '' : `<button class="tk-item-more" data-more="${esc(t.id)}" title="More">${ICONS.more}</button>`}
  </div>`;
}

function _sectionHTML(title, tasks, hint) {
  if (!tasks.length) return '';
  return `<section class="tk-section">
    <div class="tk-section-title">${esc(title)}<span class="tk-section-count">${tasks.length}</span>${hint ? `<span class="tk-section-hint">${esc(hint)}</span>` : ''}</div>
    ${tasks.map(t => _taskRowHTML(t)).join('')}
  </section>`;
}

function _choresHTML() {
  const tasks = _data.tasks.filter(t => _forFocus(t.assignee_id));
  if (!tasks.length) {
    // Finished chores stay reachable even when nothing is left to do, so
    // ticking off the last one never makes it vanish.
    const done = _doneSectionHTML();
    return `<div class="tk-empty-state tk-empty-inline">
      <div class="tk-empty-title">No chores${_person ? ` for ${esc(_personById(_person)?.name || '')}` : ''}</div>
      <button class="tk-btn" id="tk-empty-chore">${ICONS.plus}New chore</button>
    </div>${done ? `<div class="tk-list">${done}</div>` : ''}`;
  }
  const b = _bucketTasks(tasks);
  return `<div class="tk-list">
    ${b.now.length ? '' : '<div class="tk-all-clear">Nothing is waiting right now.</div>'}
    ${_sectionHTML('Ready now', b.now)}
    ${_sectionHTML('Coming up', b.soon, 'next 7 days')}
    ${_sectionHTML('Later', b.later)}
    ${_sectionHTML('Whenever', b.whenever, 'no date')}
    ${_doneSectionHTML()}
  </div>`;
}

// Finished one-offs, so a "done" is never a vanish. The last month is shown;
// everything older is one click away and can still be restored.
function _doneSectionHTML() {
  const all = _data.done_tasks.filter(t => _forFocus(t.assignee_id));
  if (!all.length) return '';
  const cutoff = Date.now() - DONE_RECENT_DAYS * 86400000;
  const recent = all.filter(t => new Date(t.completed_at).getTime() >= cutoff);
  const older = all.length - recent.length;
  const done = _doneAll ? all : recent;
  const row = (t) => {
    const by = _personById(t.last_done_by);
    return `<div class="tk-item tk-item-finished" data-finished="${esc(t.id)}">
      <span class="tk-check tk-check-static" aria-hidden="true">${ICONS.check}</span>
      <div class="tk-item-info">
        <div class="tk-item-name">${esc(t.title)}</div>
        <div class="tk-item-meta"><span>done ${esc(fmtAgo(t.completed_at))}${by ? ` by ${esc(by.name)}` : ''}</span></div>
      </div>
      ${t.completion_id ? `<button class="tk-btn tk-btn-ghost tk-restore" data-restore="${esc(t.completion_id)}" title="Put it back on the list">Restore</button>` : ''}
    </div>`;
  };
  const hint = _doneAll ? 'all time' : `last ${DONE_RECENT_DAYS} days`;
  const more = older && !_doneAll
    ? `<button class="tk-btn tk-btn-ghost tk-done-more" id="tk-done-more" type="button">Show ${older} older</button>`
    : _doneAll && older ? '<button class="tk-btn tk-btn-ghost tk-done-more" id="tk-done-more" type="button">Show recent only</button>' : '';
  return `<details class="tk-section tk-done-section"${_doneOpen ? ' open' : ''}>
    <summary class="tk-section-title">Done<span class="tk-section-count">${done.length}</span><span class="tk-section-hint">${hint}</span></summary>
    ${done.map(row).join('')}
    ${done.length ? '' : '<div class="tk-empty">Nothing finished in the last month.</div>'}
    ${more}
  </details>`;
}

// ── Routines view ──

function _routineCardHTML(r) {
  const nextIdx = r.steps.findIndex(s => !s.checked);
  const complete = r.total > 0 && r.done === r.total;
  const pct = r.total ? Math.round((r.done / r.total) * 100) : 0;
  const isNow = _data.slot && r.slot === _data.slot;
  return `<section class="tk-routine${isNow ? ' is-now' : ''}${complete ? ' is-complete' : ''}" data-routine="${esc(r.id)}">
    <header class="tk-routine-head">
      <span class="tk-routine-icon">${SLOT_ICONS[r.slot] || ICONS.clock}</span>
      <span class="tk-routine-name">${esc(r.name)}</span>
      ${isNow ? '<span class="tk-now-badge">Now</span>' : ''}
      ${_whoHTML(r.assignee_id, { compact: true })}
      <span class="tk-routine-count">${r.done}/${r.total}</span>
      <button class="tk-item-more" data-routine-more="${esc(r.id)}" title="More">${ICONS.more}</button>
    </header>
    <div class="tk-progress"><span style="width:${pct}%"></span></div>
    ${r.total ? `<ol class="tk-steps">
      ${r.steps.map((s, i) => `<li>
        <button class="tk-step${s.checked ? ' is-checked' : ''}${i === nextIdx ? ' is-next' : ''}" data-step="${esc(s.id)}" data-checked="${s.checked ? '1' : ''}">
          <span class="tk-step-box">${ICONS.check}</span>
          <span class="tk-step-title">${esc(s.title)}</span>
          ${i === nextIdx ? '<span class="tk-next-tag">Next</span>' : ''}
        </button>
      </li>`).join('')}
    </ol>` : '<div class="tk-empty">No steps yet — edit this routine to add some.</div>'}
    ${complete ? '<div class="tk-routine-done">All done for today</div>' : ''}
  </section>`;
}

function _routinesHTML() {
  const rs = _data.routines.filter(r => _forFocus(r.assignee_id));
  if (!rs.length) {
    return `<div class="tk-empty-state tk-empty-inline">
      <div class="tk-empty-title">No routines${_person ? ` for ${esc(_personById(_person)?.name || '')}` : ''}</div>
      <div class="tk-empty-msg">A routine is a checklist you tick off step by step. It starts fresh every day.</div>
      <button class="tk-btn" id="tk-empty-routine">${ICONS.list}New routine</button>
    </div>`;
  }
  return `<div class="tk-routines">${rs.map(_routineCardHTML).join('')}</div>`;
}

// ── Split view ──

function _splitColumnHTML(person) {
  const id = person ? person.id : '';
  const mine = (a) => (a || '') === id;
  const tasks = _data.tasks.filter(t => mine(t.assignee_id));
  const routines = _data.routines.filter(r => mine(r.assignee_id));
  const b = _bucketTasks(tasks);
  const routineRow = (r) => `<div class="tk-col-routine" data-goto-routines="1">
      <span class="tk-routine-icon">${SLOT_ICONS[r.slot] || ICONS.clock}</span>
      <span class="tk-item-name">${esc(r.name)}</span>
      <span class="tk-routine-count">${r.done}/${r.total}</span>
    </div>`;
  const group = (label, list) => list.length
    ? `<div class="tk-col-label">${label}</div>${list.map(t => _taskRowHTML(t, { compact: true })).join('')}` : '';
  const nothing = !tasks.length && !routines.length;
  return `<div class="tk-col"${person ? ` style="--c:${esc(person.color)}"` : ''}>
    <div class="tk-col-head">
      ${person ? '<span class="tk-dot"></span>' : ICONS.users}
      <span class="tk-col-name">${esc(person ? person.name : 'Anyone')}</span>
      ${person ? `<span class="tk-col-stat" title="Chores and routine steps done in the last 7 days">${person.done_week} done this week</span>` : ''}
    </div>
    ${routines.length ? `<div class="tk-col-label">Routines</div>${routines.map(routineRow).join('')}` : ''}
    ${group('Ready now', b.now)}
    ${group('Coming up', b.soon)}
    ${group('Later', [...b.later, ...b.whenever])}
    ${nothing ? '<div class="tk-empty">Nothing assigned.</div>' : ''}
  </div>`;
}

function _splitHTML() {
  if (!_data.people.length) {
    return `<div class="tk-empty-state tk-empty-inline">
      <div class="tk-empty-title">Who lives here?</div>
      <div class="tk-empty-msg">Add the people in your home, then assign chores and routines so everyone can see who is doing what.</div>
      <button class="tk-btn tk-btn-primary" id="tk-empty-people">${ICONS.users}Add people</button>
    </div>`;
  }
  const hasAnyone = _data.tasks.some(t => !t.assignee_id) || _data.routines.some(r => !r.assignee_id);
  return `<div class="tk-split">
    ${_data.people.map(p => _splitColumnHTML(p)).join('')}
    ${hasAnyone ? _splitColumnHTML(null) : ''}
  </div>`;
}

// ── Wiring ──

function _wire(body) {
  body.querySelectorAll('.tk-view-btn[data-view]').forEach(b => b.addEventListener('click', () => _setView(b.dataset.view)));
  body.querySelectorAll('.tk-filter-item[data-person]').forEach(b => b.addEventListener('click', () => {
    _setPerson(b.dataset.person);
    _render();
  }));
  body.querySelector('#tk-me')?.addEventListener('change', (e) => {
    _setMe(e.target.value);
    _render();
    const me = _personById(_me);
    if (me) toast(`You are ${me.name}. What you tick off is credited to you.`);
  });
  body.querySelector('.tk-done-section')?.addEventListener('toggle', (e) => { _doneOpen = e.target.open; });
  body.querySelector('#tk-done-more')?.addEventListener('click', () => { _doneAll = !_doneAll; _render(); });
  body.querySelectorAll('[data-restore]').forEach(b => b.addEventListener('click', (e) => {
    e.stopPropagation();
    _undoCompletion(b.dataset.restore, 'Back on the list');
  }));
  body.querySelector('#tk-settings')?.addEventListener('click', _showSettings);
  body.querySelector('#tk-now')?.addEventListener('click', _showWhatNow);
  const addBtn = body.querySelector('#tk-add');
  addBtn?.addEventListener('click', () => _showMenu(addBtn, [
    { icon: ICONS.repeat, label: 'New chore', onClick: () => _showTaskForm(null) },
    { icon: ICONS.list, label: 'New routine', onClick: () => _showRoutineForm(null) },
  ]));

  body.querySelector('#tk-empty-chore')?.addEventListener('click', () => _showTaskForm(null));
  body.querySelector('#tk-empty-routine')?.addEventListener('click', () => _showRoutineForm(null));
  body.querySelector('#tk-empty-people')?.addEventListener('click', _showSettings);

  body.querySelectorAll('[data-done]').forEach(b => b.addEventListener('click', (e) => {
    e.stopPropagation();
    _completeTask(b.dataset.done, b.closest('.tk-item'));
  }));
  body.querySelectorAll('.tk-item[data-task]').forEach(row => row.addEventListener('click', () => {
    const t = _data.tasks.find(x => x.id === row.dataset.task);
    if (t) _showTaskForm(t);
  }));
  body.querySelectorAll('[data-more]').forEach(b => b.addEventListener('click', (e) => {
    e.stopPropagation();
    const t = _data.tasks.find(x => x.id === b.dataset.more);
    if (!t) return;
    _showMenu(b, [
      { icon: ICONS.edit, label: 'Edit', onClick: () => _showTaskForm(t) },
      { icon: ICONS.trash, label: 'Delete', danger: true, onClick: () => _confirmDeleteTask(t) },
    ]);
  }));

  body.querySelectorAll('.tk-routine').forEach(card => {
    const r = _data.routines.find(x => x.id === card.dataset.routine);
    if (!r) return;
    card.querySelectorAll('[data-step]').forEach(b => b.addEventListener('click', () => {
      _toggleStep(r.id, b.dataset.step, !b.dataset.checked);
    }));
    card.querySelector('[data-routine-more]')?.addEventListener('click', (e) => {
      e.stopPropagation();
      _showMenu(e.currentTarget, [
        { icon: ICONS.edit, label: 'Edit', onClick: () => _showRoutineForm(r) },
        { icon: ICONS.trash, label: 'Delete', danger: true, onClick: () => _confirmDeleteRoutine(r) },
      ]);
    });
  });
  body.querySelectorAll('[data-goto-routines]').forEach(el => el.addEventListener('click', () => _setView('routines')));
}

function _setView(v) {
  _view = v;
  localStorage.setItem('tasks-view', v);
  _render();
}

// ── Actions ──

async function _completeTask(id, row) {
  const t = _data.tasks.find(x => x.id === id);
  row?.classList.add('is-done');
  try {
    const res = await post(`/items/${encodeURIComponent(id)}/done`, { by: _me || null });
    await new Promise(r => setTimeout(r, 280)); // let the tick land before the row moves
    await _reload();
    const next = res.task.repeats ? ` — next ${fmtDueInline(res.task)}` : '';
    const credit = _personById(res.task.last_done_by);
    toast(`Done: ${t ? t.title : 'task'}${next}${credit ? ` · ${credit.name}` : ''}`, {
      label: 'Undo',
      onClick: () => _undoCompletion(res.completion_id),
    });
  } catch (e) {
    row?.classList.remove('is-done');
    toast(`Could not mark done: ${e.message}`);
  }
}

async function _undoCompletion(completionId, msg = 'Undone') {
  try {
    await del(`/completions/${encodeURIComponent(completionId)}`);
    await _reload();
    toast(msg);
  } catch (e) {
    toast(`Could not undo: ${e.message}`);
  }
}

// Change who a chore or routine belongs to; '' means anyone.
async function _assign(kind, id, personId) {
  const path = kind === 'step' ? `/routines/${encodeURIComponent(id)}` : `/items/${encodeURIComponent(id)}`;
  return put(path, { assignee_id: personId || null });
}

async function _toggleStep(routineId, stepId, checked) {
  try {
    const res = await post(`/routines/${encodeURIComponent(routineId)}/steps/${encodeURIComponent(stepId)}/check`, { checked, by: _me || null });
    const i = _data.routines.findIndex(r => r.id === routineId);
    if (i >= 0) _data.routines[i] = res.routine;
    _render();
    if (checked && res.routine.total && res.routine.done === res.routine.total) toast(`${res.routine.name}: all done for today`);
  } catch (e) {
    toast(`Could not update: ${e.message}`);
  }
}

async function _confirmDeleteTask(t) {
  const ok = await _confirmDialog({
    title: `Delete "${t.title}"?`,
    message: 'Its history goes with it. This cannot be undone.',
    buttons: [{ label: 'Delete', value: 'yes', danger: true }, { label: 'Cancel', value: '' }],
  });
  if (!ok) return false;
  try {
    await del(`/items/${encodeURIComponent(t.id)}`);
    toast('Chore deleted');
    await _reload();
    return true;
  } catch (e) {
    toast(`Failed to delete: ${e.message}`);
    return false;
  }
}

async function _confirmDeleteRoutine(r) {
  const ok = await _confirmDialog({
    title: `Delete "${r.name}"?`,
    message: 'This cannot be undone.',
    buttons: [{ label: 'Delete', value: 'yes', danger: true }, { label: 'Cancel', value: '' }],
  });
  if (!ok) return false;
  try {
    await del(`/routines/${encodeURIComponent(r.id)}`);
    toast('Routine deleted');
    await _reload();
    return true;
  } catch (e) {
    toast(`Failed to delete: ${e.message}`);
    return false;
  }
}

// ── Dropdown menu ──

function _closeMenus() {
  document.querySelectorAll('.tk-dropdown').forEach(d => d.remove());
}

function _showMenu(anchor, items) {
  _closeMenus();
  const dropdown = document.createElement('div');
  dropdown.className = 'tk-dropdown';
  for (const { icon, label, onClick, danger, active } of items) {
    const it = document.createElement('div');
    it.className = 'dropdown-item-compact' + (danger ? ' dropdown-item-danger' : '') + (active ? ' dropdown-item-active' : '');
    it.innerHTML = `<span class="dropdown-icon">${icon}</span><span>${esc(label)}</span>`;
    it.addEventListener('click', (e) => { e.stopPropagation(); _closeMenus(); onClick(); });
    dropdown.appendChild(it);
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
    if (e.type === 'click' && (dropdown.contains(e.target) || anchor.contains(e.target))) return;
    _closeMenus();
    document.removeEventListener('click', dismiss, true);
    document.removeEventListener('keydown', dismiss, true);
  };
  setTimeout(() => {
    document.addEventListener('click', dismiss, true);
    document.addEventListener('keydown', dismiss, true);
  }, 0);
}

// ── Overlays ──

function _confirmDialog({ title, message, buttons }) {
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'tk-overlay';
    overlay.innerHTML = `<div class="tk-dialog" role="dialog" aria-modal="true">
      <div class="tk-dialog-title">${esc(title)}</div>
      ${message ? `<div class="tk-dialog-msg">${esc(message)}</div>` : ''}
      <div class="tk-dialog-actions">
        ${buttons.map(b => `<button class="tk-btn${b.primary ? ' tk-btn-primary' : ''}${b.danger ? ' tk-btn-danger' : ''}" data-value="${esc(b.value)}">${esc(b.label)}</button>`).join('')}
      </div>
    </div>`;
    const close = (v) => { overlay.remove(); document.removeEventListener('keydown', onKey, true); resolve(v); };
    const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(null); } };
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(null); });
    overlay.querySelectorAll('button').forEach(b => b.addEventListener('click', () => close(b.dataset.value)));
    document.addEventListener('keydown', onKey, true);
    document.body.appendChild(overlay);
    overlay.querySelector('.tk-btn-primary, .tk-btn-danger, button')?.focus();
  });
}

// A windowed overlay (settings, forms). Returns { overlay, close }.
function _openWindow({ id, title, bodyHTML, wide = false, onClose }) {
  document.getElementById(id)?.remove();
  const overlay = document.createElement('div');
  overlay.id = id;
  overlay.className = 'tk-overlay';
  overlay.innerHTML = `
    <div class="tk-window tk-panel-window${wide ? ' tk-panel-wide' : ''}" role="dialog" aria-modal="true">
      <div class="tk-window-header">
        <h4>${esc(title)}</h4>
        <button class="close-btn" data-close title="Close" aria-label="Close"></button>
      </div>
      <div class="tk-panel-body">${bodyHTML}</div>
    </div>`;
  const onKey = (e) => {
    if (e.key !== 'Escape' || !document.body.contains(overlay)) return;
    if (document.querySelector('.tk-dialog')) return; // a confirm on top handles its own Escape
    close();
  };
  const close = () => {
    overlay.remove();
    document.removeEventListener('keydown', onKey);
    onClose?.();
  };
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  overlay.querySelector('[data-close]').addEventListener('click', close);
  document.addEventListener('keydown', onKey);
  document.body.appendChild(overlay);
  return { overlay, close };
}

function _peopleOptions(selected) {
  return `<option value="">Anyone</option>` + _data.people.map(p =>
    `<option value="${esc(p.id)}"${p.id === selected ? ' selected' : ''}>${esc(p.name)}</option>`).join('');
}

// ── Chore form ──

function _showTaskForm(existing) {
  const t = existing || {
    title: '', notes: '', assignee_id: _person || _me, repeats: true,
    interval_value: 1, interval_unit: 'week', due_date: _data.today,
  };
  let repeats = !!t.repeats;
  const { overlay, close } = _openWindow({
    id: 'tk-task-form',
    title: existing ? 'Edit chore' : 'New chore',
    bodyHTML: `
      <form class="tk-form" id="tk-task-f" autocomplete="off">
        <input class="tk-input tk-hero-title" name="title" maxlength="300" placeholder="What needs doing?" value="${esc(t.title)}" required />
        <div class="tk-form-row">
          <span class="tk-form-label">Who</span>
          <select class="tk-input" name="assignee">${_peopleOptions(t.assignee_id)}</select>
        </div>
        <div class="tk-form-row">
          <span class="tk-form-label">Repeats</span>
          <div class="tk-view-toggle" id="tk-f-repeat">
            <button type="button" class="tk-view-btn${repeats ? '' : ' active'}" data-repeat="">Once</button>
            <button type="button" class="tk-view-btn${repeats ? ' active' : ''}" data-repeat="1">After it’s done</button>
          </div>
        </div>
        <div class="tk-form-row" id="tk-f-interval"${repeats ? '' : ' hidden'}>
          <span class="tk-form-label">Every</span>
          <input class="tk-input tk-input-num" type="number" name="interval_value" min="1" max="999" value="${esc(t.interval_value || 1)}" />
          <select class="tk-input tk-input-unit" name="interval_unit">
            ${UNITS.map(u => `<option value="${u.value}"${(t.interval_unit || 'week') === u.value ? ' selected' : ''}>${u.many}</option>`).join('')}
          </select>
        </div>
        <div class="tk-form-hint" id="tk-f-repeat-hint"${repeats ? '' : ' hidden'}>The clock restarts when you tick it off, so a late chore never piles up.</div>
        <div class="tk-form-row">
          <span class="tk-form-label" id="tk-f-due-label">${repeats ? 'Next time' : 'Due'}</span>
          <input class="tk-input tk-input-date" type="date" name="due_date" value="${esc(t.due_date || '')}" />
          <input class="tk-input tk-input-time" type="time" name="due_time" value="${esc(t.due_time || '')}" title="Time of day (optional)" aria-label="Time of day (optional)" />
          <button type="button" class="tk-btn tk-btn-ghost" id="tk-f-due-clear"${repeats ? ' hidden' : ''}>Whenever</button>
        </div>
        <textarea class="tk-input" name="notes" rows="3" maxlength="5000" placeholder="Notes (optional)">${esc(t.notes || '')}</textarea>
        <div class="tk-form-actions">
          ${existing ? `<button type="button" class="tk-btn tk-btn-danger" id="tk-f-del">${ICONS.trash}Delete</button>` : ''}
          <span class="tk-spacer"></span>
          <button type="button" class="tk-btn" data-cancel>Cancel</button>
          <button type="submit" class="tk-btn tk-btn-primary">Save</button>
        </div>
      </form>`,
  });

  const form = overlay.querySelector('#tk-task-f');
  form.title.focus();
  overlay.querySelector('[data-cancel]').addEventListener('click', close);
  overlay.querySelectorAll('[data-repeat]').forEach(b => b.addEventListener('click', () => {
    repeats = !!b.dataset.repeat;
    overlay.querySelectorAll('[data-repeat]').forEach(x => x.classList.toggle('active', x === b));
    overlay.querySelector('#tk-f-interval').hidden = !repeats;
    overlay.querySelector('#tk-f-repeat-hint').hidden = !repeats;
    overlay.querySelector('#tk-f-due-clear').hidden = repeats;
    overlay.querySelector('#tk-f-due-label').textContent = repeats ? 'Next time' : 'Due';
    if (repeats && !form.due_date.value) form.due_date.value = _data.today;
  }));
  overlay.querySelector('#tk-f-due-clear').addEventListener('click', () => { form.due_date.value = ''; form.due_time.value = ''; });
  overlay.querySelector('#tk-f-del')?.addEventListener('click', async () => {
    if (await _confirmDeleteTask(existing)) close();
  });

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const title = form.title.value.trim();
    if (!title) { form.title.focus(); return; }
    const n = parseInt(form.interval_value.value, 10);
    if (repeats && !(n >= 1 && n <= 999)) { form.interval_value.focus(); return; }
    const payload = {
      title,
      notes: form.notes.value,
      assignee_id: form.assignee.value || null,
      interval_value: repeats ? n : null,
      interval_unit: repeats ? form.interval_unit.value : null,
      due_date: form.due_date.value || null,
      due_time: (form.due_date.value && form.due_time.value) || null,
    };
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      if (existing) await put(`/items/${encodeURIComponent(existing.id)}`, payload);
      else await post('/items', payload);
      close();
      toast(existing ? 'Chore saved' : 'Chore added');
      await _reload();
    } catch (err) {
      submit.disabled = false;
      toast(`Could not save: ${err.message}`);
    }
  });
}

// ── Routine form ──

// One editable step. `inner` returns just the row's contents, for a row
// created after the form is on screen.
function _stepRowHTML(step, inner = false) {
  const body = `
    <span class="tk-step-grip" aria-hidden="true">
      <button type="button" data-act="up" title="Move up" aria-label="Move up">▲</button>
      <button type="button" data-act="down" title="Move down" aria-label="Move down">▼</button>
    </span>
    <input class="tk-input" type="text" maxlength="300" placeholder="Step" value="${esc(step?.title || '')}" />
    <button type="button" class="tk-s-del" data-act="remove" title="Remove step" aria-label="Remove step">${ICONS.trash}</button>`;
  return inner ? body : `<li class="tk-step-row" data-id="${esc(step?.id || '')}">${body}</li>`;
}

function _showRoutineForm(existing) {
  const defaultSlot = _data.slot === 'evening' ? 'evening' : 'morning';
  const r = existing || { name: '', slot: defaultSlot, assignee_id: _person || _me, steps: [] };
  let slot = r.slot;
  const { overlay, close } = _openWindow({
    id: 'tk-routine-form',
    title: existing ? 'Edit routine' : 'New routine',
    bodyHTML: `
      <form class="tk-form" id="tk-routine-f" autocomplete="off">
        <input class="tk-input tk-hero-title" name="name" maxlength="120" placeholder="Name, e.g. Morning" value="${esc(r.name)}" required />
        <div class="tk-form-row">
          <span class="tk-form-label">When</span>
          <div class="tk-view-toggle">
            ${SLOTS.map(s => `<button type="button" class="tk-view-btn${slot === s.value ? ' active' : ''}" data-slot="${s.value}">${s.label}</button>`).join('')}
          </div>
        </div>
        <div class="tk-form-row">
          <span class="tk-form-label">Who</span>
          <select class="tk-input" name="assignee">${_peopleOptions(r.assignee_id)}</select>
        </div>
        <div class="tk-form-label">Steps, in order</div>
        <ol class="tk-step-editor" id="tk-f-steps">${r.steps.map(s => _stepRowHTML(s)).join('')}</ol>
        <div class="tk-form-row">
          <button type="button" class="tk-btn tk-btn-ghost" id="tk-f-add-step">${ICONS.plus}Add step</button>
        </div>
        <div class="tk-form-hint">Ticks reset every day. “What now?” walks through morning steps before noon and evening steps after 5 pm.</div>
        <div class="tk-form-actions">
          ${existing ? `<button type="button" class="tk-btn tk-btn-danger" id="tk-f-del">${ICONS.trash}Delete</button>` : ''}
          <span class="tk-spacer"></span>
          <button type="button" class="tk-btn" data-cancel>Cancel</button>
          <button type="submit" class="tk-btn tk-btn-primary">Save</button>
        </div>
      </form>`,
  });

  const form = overlay.querySelector('#tk-routine-f');
  const list = overlay.querySelector('#tk-f-steps');
  form.name.focus();
  overlay.querySelector('[data-cancel]').addEventListener('click', close);
  overlay.querySelectorAll('[data-slot]').forEach(b => b.addEventListener('click', () => {
    slot = b.dataset.slot;
    overlay.querySelectorAll('[data-slot]').forEach(x => x.classList.toggle('active', x === b));
  }));
  overlay.querySelector('#tk-f-del')?.addEventListener('click', async () => {
    if (await _confirmDeleteRoutine(existing)) close();
  });

  // Step rows. Each keeps the id of the step it came from, so a retitled step
  // stays the same step on the server and keeps today's tick.
  const rows = () => [...list.querySelectorAll('.tk-step-row')];
  const addRow = (after) => {
    const li = document.createElement('li');
    li.className = 'tk-step-row';
    li.innerHTML = _stepRowHTML(null, true);
    (after || list).insertAdjacentElement(after ? 'afterend' : 'beforeend', li);
    li.querySelector('input').focus();
    return li;
  };
  list.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.target.tagName !== 'INPUT') return;
    e.preventDefault();
    addRow(e.target.closest('.tk-step-row'));
  });
  list.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-act]');
    if (!btn) return;
    const li = btn.closest('.tk-step-row');
    if (btn.dataset.act === 'remove') li.remove();
    else if (btn.dataset.act === 'up') li.previousElementSibling?.insertAdjacentElement('beforebegin', li);
    else if (btn.dataset.act === 'down') li.nextElementSibling?.insertAdjacentElement('afterend', li);
  });
  overlay.querySelector('#tk-f-add-step').addEventListener('click', () => addRow());
  if (!r.steps.length) { addRow(); form.name.focus(); }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = form.name.value.trim();
    if (!name) { form.name.focus(); return; }
    const steps = rows()
      .map(li => ({ id: li.dataset.id || null, title: li.querySelector('input').value.trim() }))
      .filter(s => s.title);
    const payload = { name, slot, assignee_id: form.assignee.value || null, steps };
    const submit = form.querySelector('[type="submit"]');
    submit.disabled = true;
    try {
      if (existing) await put(`/routines/${encodeURIComponent(existing.id)}`, payload);
      else await post('/routines', payload);
      close();
      toast(existing ? 'Routine saved' : 'Routine added');
      if (!existing && _view !== 'routines') _view = 'routines';
      await _reload();
    } catch (err) {
      submit.disabled = false;
      toast(`Could not save: ${err.message}`);
    }
  });
}

// ── What now? ──

function _showWhatNow() {
  const skipped = [];
  let current = null;
  let busy = false; // one action at a time: a second Enter must not double-complete
  const pickFor = _pickFor();
  const forName = _personById(pickFor)?.name;
  const { overlay, close } = _openWindow({
    id: 'tk-now-panel',
    title: 'What now?',
    bodyHTML: '<div class="tk-now-card" id="tk-now-card"><div class="spinner"></div></div>',
    onClose: () => { document.removeEventListener('keydown', onKey); _reload(); },
  });
  overlay.querySelector('.tk-window').classList.add('tk-now-window');
  const card = overlay.querySelector('#tk-now-card');

  // The item on the card, as (kind, id of the thing whose assignee can change, assignee).
  const subject = (n) => n.kind === 'step'
    ? { kind: 'step', id: n.routine.id, who: n.routine.assignee_id, label: 'routine' }
    : { kind: 'task', id: n.task.id, who: n.task.assignee_id, label: 'chore' };

  const draw = () => {
    const n = current;
    if (n.kind === 'none') {
      const up = n.upcoming;
      card.innerHTML = `
        <div class="tk-now-kicker">${forName ? `For ${esc(forName)}` : 'For everyone'}</div>
        <div class="tk-now-title tk-now-clear">Nothing needs doing right now.</div>
        <div class="tk-now-context">${skipped.length
          ? `You passed on ${skipped.length} thing${skipped.length === 1 ? '' : 's'}. They’ll be here next time.`
          : up ? `Next up: ${esc(up.title)}, ${esc(fmtDueInline(up))}.` : 'Enjoy the quiet.'}</div>
        <div class="tk-now-actions">
          ${skipped.length ? '<button class="tk-btn" id="tk-now-restart">Show them again</button>' : ''}
          <button class="tk-btn tk-btn-primary tk-now-primary" id="tk-now-close">Close</button>
        </div>`;
      card.querySelector('#tk-now-close').addEventListener('click', close);
      card.querySelector('#tk-now-restart')?.addEventListener('click', () => { skipped.length = 0; fetchNext(); });
      card.querySelector('#tk-now-close').focus();
      return;
    }
    let context, title, notes = '';
    if (n.kind === 'step') {
      context = `${SLOT_ICONS[n.routine.slot] || ''}<span>${esc(n.routine.name)} · step ${n.step.index + 1} of ${n.routine.total}</span>`;
      title = n.step.title;
    } else {
      const t = n.task;
      context = t.repeats
        ? `${ICONS.repeat}<span>${esc(fmtInterval(t.interval_value, t.interval_unit))}${t.last_done_at ? ` · last done ${esc(fmtAgo(t.last_done_at))}` : ''}</span>`
        : `<span>${t.due_date ? 'One-off' : 'Whenever you get to it'}</span>`;
      title = t.title;
      notes = t.notes || '';
    }
    const s = subject(n);
    const me = _personById(_me);
    const mine = me && s.who === me.id;
    const canTake = me && !mine;
    card.innerHTML = `
      <div class="tk-now-kicker">Just this one${forName ? ` · for ${esc(forName)}` : ''}</div>
      <div class="tk-now-context">${context}</div>
      <div class="tk-now-title">${esc(title)}</div>
      ${notes ? `<div class="tk-now-notes">${esc(notes)}</div>` : ''}
      <div class="tk-now-who">
        ${_whoHTML(s.who)}
        <button class="tk-btn tk-btn-ghost tk-now-assign" id="tk-now-assign" title="Change who this ${s.label} belongs to">${ICONS.edit}${canTake ? 'Assign to me' : 'Assign to…'}</button>
      </div>
      <div class="tk-now-actions">
        <button class="tk-btn" id="tk-now-skip">Not now</button>
        <button class="tk-btn tk-btn-primary tk-now-primary" id="tk-now-done">${ICONS.check}Done${me ? ` · ${esc(me.name)}` : ''}</button>
      </div>
      <div class="tk-now-hint">Enter: done · N: not now${canTake ? ' · M: mine' : ''}</div>`;
    card.querySelector('#tk-now-done').addEventListener('click', done);
    card.querySelector('#tk-now-skip').addEventListener('click', skip);
    card.querySelector('#tk-now-assign').addEventListener('click', (e) => {
      e.stopPropagation();
      if (canTake) { assign(me.id); return; }
      assignMenu(e.currentTarget);
    });
    card.querySelector('#tk-now-done').focus();
  };

  const fetchNext = async () => {
    try {
      const qs = new URLSearchParams({ person: pickFor, skip: skipped.join(',') });
      current = await api(`/next?${qs}`);
      draw();
    } catch (e) {
      card.innerHTML = `<div class="tk-now-title tk-now-clear">Could not load</div><div class="tk-now-context">${esc(e.message)}</div>`;
    } finally {
      card.classList.remove('is-leaving'); // never leave the card invisible
    }
  };

  const leave = () => new Promise(r => { card.classList.add('is-leaving'); setTimeout(r, 220); });

  // Wrap an action so a second trigger while it runs is ignored.
  const once = (fn) => async () => {
    if (busy || !current || current.kind === 'none') return;
    busy = true;
    card.querySelectorAll('button').forEach(b => { b.disabled = true; });
    try { await fn(current); } finally { busy = false; }
  };

  const done = once(async (n) => {
    try {
      if (n.kind === 'step') {
        await post(`/routines/${encodeURIComponent(n.routine.id)}/steps/${encodeURIComponent(n.step.id)}/check`, { checked: true, by: _me || null });
      } else {
        await post(`/items/${encodeURIComponent(n.task.id)}/done`, { by: _me || null });
      }
      card.classList.add('is-done');
      await leave();
      card.classList.remove('is-done');
      await fetchNext();
    } catch (e) {
      toast(`Could not mark done: ${e.message}`);
      draw();
    }
  });

  const skip = once(async (n) => {
    skipped.push(n.kind === 'step' ? `step:${n.step.id}` : `task:${n.task.id}`);
    await leave();
    await fetchNext();
  });

  // Re-home the item on the card; '' means anyone. Keeps the card in place.
  const assign = async (personId) => {
    if (busy || !current || current.kind === 'none') return;
    const s = subject(current);
    if ((s.who || '') === (personId || '')) return;
    busy = true;
    try {
      const res = await _assign(s.kind, s.id, personId);
      if (current.kind === 'step') current.routine = res.routine;
      else current.task = res.task;
      const p = _personById(personId);
      const Label = s.label[0].toUpperCase() + s.label.slice(1);
      toast(p ? `${Label} is now ${p.name}’s` : `${Label} is now anyone’s`);
      // Handed to someone else while picking for a person: it left their list, so move on.
      if (pickFor && personId && personId !== pickFor) {
        await leave();
        await fetchNext();
      } else {
        draw();
      }
    } catch (e) {
      toast(`Could not assign: ${e.message}`);
    } finally {
      busy = false;
    }
  };

  const assignMenu = (anchor) => {
    const s = subject(current);
    const items = _data.people.map(p => ({
      icon: `<span class="tk-dot" style="--c:${esc(p.color)}"></span>`,
      label: p.id === _me ? `${p.name} (me)` : p.name,
      active: p.id === s.who,
      onClick: () => assign(p.id),
    }));
    items.push({ icon: ICONS.users, label: 'Anyone', active: !s.who, onClick: () => assign('') });
    _showMenu(anchor, items);
  };

  const onKey = (e) => {
    if (!document.body.contains(overlay) || !current || current.kind === 'none') return;
    if (document.querySelector('.tk-dropdown')) return; // the assign menu is open
    if (e.target.closest?.('button') && e.key === 'Enter') return; // the focused button handles it
    if (e.key === 'Enter') { e.preventDefault(); done(); }
    else if (e.key === 'n' || e.key === 'N') { e.preventDefault(); skip(); }
    else if ((e.key === 'm' || e.key === 'M') && _me) { e.preventDefault(); assign(_me); }
  };
  document.addEventListener('keydown', onKey);
  fetchNext();
}

// ── Settings ──

function _showSettings() {
  const row = (p) => `
    <div class="tk-settings-row" data-id="${esc(p.id)}">
      <input type="color" value="${esc(p.color)}" class="tk-s-color" title="Colour" list="tk-palette" />
      <input type="text" value="${esc(p.name)}" class="tk-s-name" maxlength="60" />
      <button class="tk-s-del" title="Remove">${ICONS.trash}</button>
    </div>`;
  const renderList = () => _data.people.length
    ? _data.people.map(row).join('')
    : '<div class="tk-empty">No one yet. Add the people who share the chores.</div>';

  const { overlay } = _openWindow({
    id: 'tk-settings-panel',
    title: 'Tasks Settings',
    onClose: _render,
    bodyHTML: `
      <div class="tk-settings-body">
        <div>
          <div class="tk-settings-label">People</div>
          <div id="tk-people-list">${renderList()}</div>
          <datalist id="tk-palette">${PERSON_PALETTE.map(c => `<option value="${c}">`).join('')}</datalist>
          <form class="tk-form-row" id="tk-people-add" style="margin-top:8px;">
            <input class="tk-input" name="name" maxlength="60" placeholder="Name" />
            <button class="tk-btn" type="submit">${ICONS.plus}Add</button>
          </form>
          <div class="tk-settings-hint">Removing someone keeps their chores and routines; they become anyone’s.</div>
        </div>
        <div class="tk-settings-section">
          <div class="tk-settings-label">Theme</div>
          <div class="tk-view-toggle">
            <button id="tk-theme-dark" class="tk-view-btn${!_isLight() ? ' active' : ''}" type="button">Dark</button>
            <button id="tk-theme-light" class="tk-view-btn${_isLight() ? ' active' : ''}" type="button">Light</button>
          </div>
        </div>
      </div>`,
  });

  const list = overlay.querySelector('#tk-people-list');
  const wireRows = () => {
    list.querySelectorAll('.tk-settings-row').forEach(el => {
      const id = el.dataset.id;
      const save = async (payload) => {
        try {
          await put(`/people/${encodeURIComponent(id)}`, payload);
          await _load();
        } catch (e) { toast(`Could not save: ${e.message}`); }
      };
      el.querySelector('.tk-s-color').addEventListener('change', (e) => save({ color: e.target.value }));
      el.querySelector('.tk-s-name').addEventListener('change', (e) => {
        const name = e.target.value.trim();
        if (name) save({ name });
      });
      el.querySelector('.tk-s-del').addEventListener('click', async () => {
        const p = _personById(id);
        const ok = await _confirmDialog({
          title: `Remove ${p ? p.name : 'this person'}?`,
          message: 'Their chores and routines stay, assigned to anyone.',
          buttons: [{ label: 'Remove', value: 'yes', danger: true }, { label: 'Cancel', value: '' }],
        });
        if (!ok) return;
        try {
          await del(`/people/${encodeURIComponent(id)}`);
          await _load();
          list.innerHTML = renderList();
          wireRows();
        } catch (e) { toast(`Could not remove: ${e.message}`); }
      });
    });
  };
  wireRows();

  const addForm = overlay.querySelector('#tk-people-add');
  addForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const name = addForm.name.value.trim();
    if (!name) { addForm.name.focus(); return; }
    const used = new Set(_data.people.map(p => p.color));
    const color = PERSON_PALETTE.find(c => !used.has(c)) || PERSON_PALETTE[_data.people.length % PERSON_PALETTE.length];
    try {
      await post('/people', { name, color });
      await _load();
      list.innerHTML = renderList();
      wireRows();
      addForm.name.value = '';
      addForm.name.focus();
    } catch (err) { toast(`Could not add: ${err.message}`); }
  });
  if (!_data.people.length) addForm.name.focus();

  const dark = overlay.querySelector('#tk-theme-dark');
  const light = overlay.querySelector('#tk-theme-light');
  dark.addEventListener('click', () => { _setTheme(false); dark.classList.add('active'); light.classList.remove('active'); });
  light.addEventListener('click', () => { _setTheme(true); light.classList.add('active'); dark.classList.remove('active'); });
}

// ── Theme ──

function _isLight() { return document.documentElement.classList.contains('light'); }

function _setTheme(light) {
  document.documentElement.classList.toggle('light', light);
  localStorage.setItem('tasks-theme', light ? 'light' : 'dark');
  const btn = document.getElementById('tk-theme-toggle');
  if (btn) { btn.innerHTML = light ? ICONS.moon : ICONS.sun; btn.title = light ? 'Switch to dark theme' : 'Switch to light theme'; }
}

// ── Keyboard shortcuts ──

function _onGlobalKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const tag = (document.activeElement?.tagName || '').toLowerCase();
  if (['input', 'textarea', 'select'].includes(tag)) return;
  if (document.querySelector('.tk-overlay') || !_data) return;
  if (e.key === 'w' || e.key === 'W') { e.preventDefault(); _showWhatNow(); }
  else if (e.key === 'c' || e.key === 'C') _setView('chores');
  else if (e.key === 'r' || e.key === 'R') _setView('routines');
  else if (e.key === 's' || e.key === 'S') _setView('split');
}

// ── Init ──

async function init() {
  _setTheme(localStorage.getItem('tasks-theme') === 'light');
  document.getElementById('tk-theme-toggle')?.addEventListener('click', () => _setTheme(!_isLight()));
  document.addEventListener('keydown', _onGlobalKey);
  // Other people tick things off too, and routines roll over at midnight:
  // refresh when the tab comes back and every few minutes while it is open.
  const refreshIfIdle = () => { if (!document.hidden && !document.querySelector('.tk-overlay')) _reload(); };
  document.addEventListener('visibilitychange', refreshIfIdle);
  setInterval(refreshIfIdle, REFRESH_MS);
  await _reload();
}

init();
