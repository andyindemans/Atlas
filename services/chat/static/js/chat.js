/**
 * Atlas Chat -- sessions in the sidebar, the open conversation in the middle,
 * a composer with the model picker at the bottom. Replies stream in over
 * Server-Sent Events from POST /api/chat/stream (see app/routers/chat.py for
 * the event vocabulary).
 */
import { esc, mdToHtml } from './markdown.js';

const BASE = window.CHAT_BASE || '';
const API = `${BASE}/api`;
const STATUS_POLL_MS = 30000;
const LS_MODEL = 'chat-model';
const LS_OPTIONS = 'chat-options';
const LS_SIDEBAR = 'chat-sidebar-collapsed';

const $ = (id) => document.getElementById(id);
const shell = document.querySelector('.shell');
const sessionList = $('session-list');
const messagesEl = $('messages');
const messageList = $('message-list');
const welcome = $('welcome');
const chatTitle = $('chat-title');
const form = $('composer-form');
const input = $('composer-input');
const sendBtn = $('send-btn');
const modelBtn = $('model-picker-btn');
const modelLabel = $('model-picker-label');
const modelMenu = $('model-menu');
const modelList = $('model-list');
const settingsPanel = $('settings-panel');
const pickerDot = $('model-picker-dot');
const banner = $('banner');
const bannerText = $('banner-text');
const scrollBtn = $('scroll-bottom');

const ICONS = {
  pencil: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/></svg>',
  trash: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>',
  copy: '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>',
  chev: '<svg class="chev" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 6 15 12 9 18"/></svg>',
};

// ── State ──
let sessions = [];          // sidebar entries, newest activity first
let current = null;         // session object currently open, or null for a fresh chat
let models = [];
let defaultModel = '';
let selectedModel = '';
let menuTab = 'models';     // which segment of the model popup is showing
let optionDefaults = null;  // server-side generation defaults, from /api/config
let optionLimits = {};      // { field: {min, max} }, the same range the server clamps to
let keepAliveChoices = [];
let optionOverrides = {};   // only the fields the user changed away from the defaults
let stream = null;          // { controller, sessionId, node } while a reply streams
let stickToBottom = true;
let ollamaOk = null;

// ── Helpers ──
async function api(path, opts = {}) {
  const res = await fetch(`${API}${path}`, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
    body: opts.body && typeof opts.body !== 'string' ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch (e) { /* not json */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.status === 204 ? null : res.json();
}

function timeAgo(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const s = Math.max(0, Math.round((Date.now() - d.getTime()) / 1000));
  if (s < 45) return 'just now';
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 24) return h === 1 ? '1 hour ago' : `${h} hours ago`;
  const days = Math.round(h / 24);
  if (days === 1) return 'yesterday';
  if (days < 7) return `${days} days ago`;
  return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
}

function fmtBytes(n) {
  if (!n) return '';
  const gb = n / 1e9;
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${Math.round(n / 1e6)} MB`;
}

function isPlaceholder(name) {
  return !name || name === 'Chat' || name.startsWith('Chat: ');
}

function highlightIn(root) {
  if (!window.hljs) return;
  root.querySelectorAll('pre code:not(.hljs)').forEach(el => {
    try { window.hljs.highlightElement(el); } catch (e) { /* unknown language */ }
  });
}

function autosize() {
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 240)}px`;
}

function setSendMode(mode) {
  sendBtn.dataset.mode = mode;
  sendBtn.title = mode === 'stop' ? 'Stop generating (Esc)' : 'Send (Enter)';
  sendBtn.setAttribute('aria-label', sendBtn.title);
  sendBtn.disabled = mode === 'send' && !input.value.trim();
}

function updateSendButton() {
  setSendMode(stream ? 'stop' : 'send');
}

// ── Scrolling ──
function atBottom() {
  return messagesEl.scrollHeight - messagesEl.scrollTop - messagesEl.clientHeight < 40;
}
function scrollToBottom(force) {
  if (force || stickToBottom) messagesEl.scrollTop = messagesEl.scrollHeight;
}
messagesEl.addEventListener('scroll', () => {
  stickToBottom = atBottom();
  scrollBtn.hidden = stickToBottom || messageList.childElementCount === 0;
});
scrollBtn.addEventListener('click', () => { stickToBottom = true; scrollToBottom(true); });

// ── Ollama status / models ──
async function loadModels(showBanner = true) {
  try {
    const data = await api('/models');
    models = data.models || [];
    defaultModel = data.default || '';
    ollamaOk = true;
    if (!selectedModel) {
      const saved = localStorage.getItem(LS_MODEL);
      selectedModel = (saved && models.some(m => m.name === saved)) ? saved
        : (models.some(m => m.name === defaultModel) ? defaultModel : (models[0] ? models[0].name : defaultModel));
    }
    banner.hidden = true;
  } catch (e) {
    ollamaOk = false;
    if (showBanner) {
      bannerText.textContent = e.message || 'Ollama is unreachable.';
      banner.hidden = false;
    }
  }
  renderOllamaStatus();
  renderModelLabel();
  renderModelMenu();
}

function renderOllamaStatus() {
  const dot = $('ollama-dot'), title = $('ollama-title'), sub = $('ollama-sub');
  if (ollamaOk === null) return;
  if (ollamaOk) {
    dot.className = 'status-dot';
    title.textContent = 'Ollama connected';
    sub.textContent = models.length ? `${models.length} model${models.length === 1 ? '' : 's'} available` : 'No models pulled yet';
  } else {
    dot.className = 'status-dot status-dot-down';
    title.textContent = 'Ollama unreachable';
    sub.textContent = 'Check the ollama container';
  }
}

function currentModel() {
  return (current && current.model) || selectedModel || defaultModel;
}

function renderModelLabel() {
  modelLabel.textContent = currentModel() || 'No model';
}

function renderModelMenu() {
  if (!models.length) {
    modelList.innerHTML = `<div class="model-empty">${ollamaOk === false
      ? 'Ollama is not reachable, so no models can be listed.'
      : 'No models are pulled yet. Add one to OLLAMA_PRELOAD_MODELS or run <code>ollama pull</code>.'}</div>`;
    return;
  }
  const active = currentModel();
  modelList.innerHTML = models.map(m => `
    <button class="model-option${m.name === active ? ' active' : ''}" type="button" role="option" data-model="${esc(m.name)}" aria-selected="${m.name === active}">
      <span>${esc(m.name)}</span>
      <span class="meta">${esc([m.parameter_size, m.quantization, fmtBytes(m.size)].filter(Boolean).join(' · '))}</span>
    </button>`).join('');
}

function showMenuTab(tab) {
  menuTab = tab;
  modelMenu.querySelectorAll('.menu-tab').forEach(b => {
    const on = b.dataset.tab === tab;
    b.classList.toggle('active', on);
    b.setAttribute('aria-selected', String(on));
  });
  modelList.hidden = tab !== 'models';
  settingsPanel.hidden = tab !== 'settings';
}

function openModelMenu(open) {
  modelMenu.hidden = !open;
  modelBtn.setAttribute('aria-expanded', String(open));
  if (!open) return;
  renderModelMenu();
  renderSettings();
  showMenuTab(menuTab);
  const first = menuTab === 'models'
    ? (modelList.querySelector('.model-option.active') || modelList.querySelector('.model-option'))
    : settingsPanel.querySelector('select, input');
  if (first) first.focus();
}

modelBtn.addEventListener('click', () => openModelMenu(modelMenu.hidden));
modelMenu.addEventListener('click', async (e) => {
  const tab = e.target.closest('.menu-tab');
  if (tab) { showMenuTab(tab.dataset.tab); return; }
  const opt = e.target.closest('.model-option');
  if (!opt) return;
  await chooseModel(opt.dataset.model);
  openModelMenu(false);
  input.focus();
});
document.addEventListener('click', (e) => {
  if (!modelMenu.hidden && !e.target.closest('.model-picker')) openModelMenu(false);
});

async function chooseModel(name) {
  selectedModel = name;
  try { localStorage.setItem(LS_MODEL, name); } catch (e) { /* storage blocked */ }
  if (current && current.model !== name) {
    try {
      current = await api(`/sessions/${current.id}`, { method: 'PATCH', body: { model: name } });
      const idx = sessions.findIndex(s => s.id === current.id);
      if (idx >= 0) sessions[idx] = current;
    } catch (e) { /* keep local choice */ }
  }
  renderModelLabel();
}

// ── Generation settings ──
// The server owns the defaults and the accepted ranges (GET /api/config); only
// the fields the user actually changed are kept here and sent with each
// message, so an edit to the .env still reaches everything left untouched.
const CTX_PRESETS = [0, 2048, 4096, 8192, 16384, 32768, 65536, 131072];
const KEEP_ALIVE_LABELS = {
  '0': 'Unload immediately',
  '5m': 'Keep loaded 5 minutes',
  '30m': 'Keep loaded 30 minutes',
  '1h': 'Keep loaded 1 hour',
  '-1': 'Keep loaded indefinitely',
};

async function loadConfig() {
  try {
    const data = await api('/config');
    optionDefaults = data.defaults || null;
    optionLimits = data.limits || {};
    keepAliveChoices = data.keep_alive_choices || [];
  } catch (e) {
    optionDefaults = null;  // settings stay unavailable until the service answers
  }
  try {
    const saved = JSON.parse(localStorage.getItem(LS_OPTIONS) || '{}');
    if (saved && typeof saved === 'object') optionOverrides = saved;
  } catch (e) { /* unreadable or blocked storage */ }
  pruneOverrides();
  renderSettings();
  renderPickerDot();
}

function effectiveOptions() {
  return { ...(optionDefaults || {}), ...optionOverrides };
}

/** Drop overrides that match the default or name a field the server dropped. */
function pruneOverrides() {
  if (!optionDefaults) return;
  for (const key of Object.keys(optionOverrides)) {
    if (!(key in optionDefaults) || optionOverrides[key] === optionDefaults[key]) delete optionOverrides[key];
  }
  persistOverrides();
}

function persistOverrides() {
  try {
    if (Object.keys(optionOverrides).length) localStorage.setItem(LS_OPTIONS, JSON.stringify(optionOverrides));
    else localStorage.removeItem(LS_OPTIONS);
  } catch (e) { /* storage blocked */ }
}

function setOption(name, value) {
  if (!optionDefaults) return;
  if (value === null || value === optionDefaults[name]) delete optionOverrides[name];
  else optionOverrides[name] = value;
  persistOverrides();
  renderSettings();
  renderPickerDot();
}

function clampOption(name, value) {
  const lim = optionLimits[name];
  if (!lim || !Number.isFinite(value)) return null;
  return Math.min(Math.max(value, lim.min), lim.max);
}

function renderPickerDot() {
  const changed = Object.keys(optionOverrides).length;
  pickerDot.hidden = !changed;
  modelBtn.title = changed ? `Choose a model · ${changed} custom setting${changed === 1 ? '' : 's'}` : 'Choose a model';
}

function fieldRow(name, label, hint, control) {
  const custom = name in optionOverrides;
  return `
    <div class="setting${custom ? ' custom' : ''}">
      <label class="setting-head" for="opt-${name}">
        <span class="setting-label">${label}</span>
        ${custom ? '<span class="setting-tag">custom</span>' : ''}
      </label>
      ${control}
      <div class="setting-hint">${hint}</div>
    </div>`;
}

function numberInput(name, value, step = 1) {
  const lim = optionLimits[name] || {};
  return `<input class="setting-input" id="opt-${name}" type="number" data-opt="${name}" value="${value}"
    min="${lim.min ?? ''}" max="${lim.max ?? ''}" step="${step}" />`;
}

function renderSettings() {
  // The panel is rebuilt wholesale on every change, so put the caret back where
  // it was -- otherwise committing a number input drops focus out of the menu.
  const focused = settingsPanel.contains(document.activeElement) ? document.activeElement.id : null;
  if (!optionDefaults) {
    settingsPanel.innerHTML = '<div class="model-empty">Settings are unavailable: the chat service did not answer.</div>';
    return;
  }
  const o = effectiveOptions();

  const ctxValues = [...new Set([...CTX_PRESETS, optionDefaults.num_ctx, o.num_ctx])]
    .filter(v => Number.isFinite(v) && v >= 0).sort((a, b) => a - b);
  const ctx = `<select class="setting-input" id="opt-num_ctx" data-opt="num_ctx">${ctxValues.map(v => `
    <option value="${v}"${v === o.num_ctx ? ' selected' : ''}>${v === 0 ? 'Ollama default' : `${v.toLocaleString()} tokens`}${v === optionDefaults.num_ctx ? ' (default)' : ''}</option>`).join('')}</select>`;

  // '' is the server's own keep_alive setting -- always offered, first, as the
  // way back to whatever OLLAMA_KEEP_ALIVE says.
  const keepValues = [...new Set(['', ...keepAliveChoices, optionDefaults.keep_alive])];
  const keepLabel = (v) => (v === '' ? 'Server default' : (KEEP_ALIVE_LABELS[v] || v));
  const keep = `<select class="setting-input" id="opt-keep_alive" data-opt="keep_alive">${keepValues.map(v => `
    <option value="${esc(v)}"${v === o.keep_alive ? ' selected' : ''}>${esc(keepLabel(v))}${v && v === optionDefaults.keep_alive ? ' (default)' : ''}</option>`).join('')}</select>`;

  const tempLim = optionLimits.temperature || { min: 0, max: 2 };
  const temp = `
    <div class="setting-range">
      <input class="setting-slider" id="opt-temperature" type="range" data-opt="temperature"
        min="${tempLim.min}" max="${tempLim.max}" step="0.05" value="${o.temperature}" />
      <output class="setting-value" id="opt-temperature-out">${Number(o.temperature).toFixed(2)}</output>
    </div>`;

  settingsPanel.innerHTML = `
    ${fieldRow('num_ctx', 'Context size', 'History the model is given. Bigger windows need more memory; older turns are dropped to fit.', ctx)}
    ${fieldRow('num_gpu', 'GPU layers', '-1 lets Ollama split the model itself, 0 runs it on the CPU only, higher offloads that many layers.', numberInput('num_gpu', o.num_gpu))}
    ${fieldRow('keep_alive', 'Model in memory', 'How long the model stays loaded after a reply. Shorter frees VRAM sooner, longer avoids reloads.', keep)}
    ${fieldRow('temperature', 'Temperature', 'Lower is focused and repetitive, higher is more varied.', temp)}
    ${fieldRow('num_predict', 'Reply limit', 'Hardest cap on the length of one reply, in tokens. 0 means no limit.', numberInput('num_predict', o.num_predict, 64))}
    <div class="settings-foot">
      <span>Applies to the next message.</span>
      <button class="btn btn-small" type="button" id="opt-reset"${Object.keys(optionOverrides).length ? '' : ' disabled'}>Reset to defaults</button>
    </div>`;
  const restore = focused && $(focused);
  if (restore && !restore.disabled) restore.focus();
}

settingsPanel.addEventListener('input', (e) => {
  // Live readout while dragging; the value is only stored on change.
  if (e.target.id === 'opt-temperature') $('opt-temperature-out').textContent = Number(e.target.value).toFixed(2);
});

settingsPanel.addEventListener('change', (e) => {
  const name = e.target.dataset.opt;
  if (!name) return;
  if (name === 'keep_alive') { setOption(name, e.target.value); return; }
  const clamped = clampOption(name, Number(e.target.value));
  setOption(name, clamped === null ? null : clamped);
});

settingsPanel.addEventListener('click', (e) => {
  if (!e.target.closest('#opt-reset')) return;
  optionOverrides = {};
  persistOverrides();
  renderSettings();
  renderPickerDot();
});

// ── Sessions ──
async function loadSessions() {
  try {
    sessions = await api('/sessions');
  } catch (e) {
    sessions = [];
  }
  renderSessions();
}

function renderSessions() {
  if (!sessions.length) {
    sessionList.innerHTML = '<div class="session-empty">No conversations yet. Say hello to start one.</div>';
    return;
  }
  sessionList.innerHTML = sessions.map(s => `
    <div class="session-item${current && current.id === s.id ? ' active' : ''}${stream && stream.sessionId === s.id ? ' streaming' : ''}" data-id="${esc(s.id)}" role="button" tabindex="0">
      <span class="session-main">
        <span class="session-title${isPlaceholder(s.name) ? ' placeholder' : ''}">${esc(s.name || 'Chat')}</span>
        <span class="session-sub">${esc(s.model)} · ${timeAgo(s.last_message_at || s.created_at)}</span>
      </span>
      <span class="session-actions">
        <button class="icon-btn" type="button" data-act="rename" title="Rename">${ICONS.pencil}</button>
        <button class="icon-btn danger" type="button" data-act="delete" title="Delete">${ICONS.trash}</button>
      </span>
    </div>`).join('');
}

sessionList.addEventListener('click', (e) => {
  const item = e.target.closest('.session-item');
  if (!item) return;
  const act = e.target.closest('[data-act]');
  if (act) {
    e.stopPropagation();
    if (act.dataset.act === 'rename') startRename(item);
    else if (act.dataset.act === 'delete') deleteSession(item.dataset.id);
    return;
  }
  if (e.target.closest('.session-rename')) return;
  location.hash = `#${item.dataset.id}`;
});
sessionList.addEventListener('keydown', (e) => {
  const item = e.target.closest('.session-item');
  if (!item || e.target !== item) return;
  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); location.hash = `#${item.dataset.id}`; }
  if (e.key === 'F2') startRename(item);
  if (e.key === 'Delete') deleteSession(item.dataset.id);
});
sessionList.addEventListener('dblclick', (e) => {
  const item = e.target.closest('.session-item');
  if (item && !e.target.closest('.session-rename')) startRename(item);
});

function startRename(item) {
  const titleEl = item.querySelector('.session-title');
  if (!titleEl || item.querySelector('.session-rename')) return;
  const sess = sessions.find(s => s.id === item.dataset.id);
  const inp = document.createElement('input');
  inp.className = 'session-rename';
  inp.value = sess ? sess.name : titleEl.textContent;
  inp.maxLength = 120;
  titleEl.replaceWith(inp);
  inp.focus();
  inp.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const name = inp.value.trim();
    if (save && name && sess && name !== sess.name) {
      try {
        const updated = await api(`/sessions/${sess.id}`, { method: 'PATCH', body: { name } });
        Object.assign(sess, updated);
        if (current && current.id === sess.id) { current = sess; chatTitle.textContent = sess.name; }
      } catch (err) { /* keep old name */ }
    }
    renderSessions();
  };
  inp.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter') { ev.preventDefault(); finish(true); }
    else if (ev.key === 'Escape') { ev.preventDefault(); finish(false); }
    ev.stopPropagation();
  });
  inp.addEventListener('blur', () => finish(true));
}

async function deleteSession(id) {
  const sess = sessions.find(s => s.id === id);
  if (!sess) return;
  if (!window.confirm(`Delete "${sess.name || 'this chat'}"? This cannot be undone.`)) return;
  if (stream && stream.sessionId === id) stopStreaming();
  try {
    await api(`/sessions/${id}`, { method: 'DELETE' });
  } catch (e) {
    if (e.status !== 404) return;
  }
  sessions = sessions.filter(s => s.id !== id);
  if (current && current.id === id) {
    current = null;
    if (location.hash) location.hash = ''; else newChat();
  }
  renderSessions();
}

function upsertSession(sess) {
  const idx = sessions.findIndex(s => s.id === sess.id);
  if (idx >= 0) sessions[idx] = { ...sessions[idx], ...sess }; else sessions.unshift(sess);
  sessions.sort((a, b) => new Date(b.last_message_at || b.created_at) - new Date(a.last_message_at || a.created_at));
}

// ── Opening a chat ──
function showWelcome(show) {
  welcome.hidden = !show;
  scrollBtn.hidden = true;
}

function newChat() {
  if (stream && current && stream.sessionId === current.id) {
    // Leave the running reply attached to its session; it continues in the background.
    stream.node = null;
  }
  current = null;
  messageList.innerHTML = '';
  chatTitle.textContent = 'New chat';
  document.title = 'Chat — Atlas';
  showWelcome(true);
  renderSessions();
  renderModelLabel();
  input.focus();
}

async function openSession(id) {
  if (stream && stream.sessionId !== id) stream.node = null;
  let data;
  try {
    data = await api(`/sessions/${id}`);
  } catch (e) {
    if (location.hash) location.hash = ''; else newChat();
    return;
  }
  const { messages, ...sess } = data;
  current = sess;
  upsertSession(sess);
  chatTitle.textContent = sess.name || 'Chat';
  document.title = `${sess.name || 'Chat'} — Chat`;
  showWelcome(false);
  messageList.innerHTML = '';
  messages.forEach(m => messageList.appendChild(renderMessage(m)));
  if (stream && stream.sessionId === id && stream.node) {
    // Reply still streaming for this session: reattach its live node.
    messageList.appendChild(stream.node);
  } else if (stream && stream.sessionId === id) {
    stream.node = messageList.lastElementChild && messageList.lastElementChild.classList.contains('msg-assistant') && messageList.lastElementChild.dataset.live
      ? messageList.lastElementChild : null;
  }
  highlightIn(messageList);
  renderSessions();
  renderModelLabel();
  stickToBottom = true;
  scrollToBottom(true);
  input.focus();
}

// ── Rendering messages ──
function thinkingHtml(text, seconds, live) {
  const label = live ? 'Thinking…' : (seconds != null ? `Thought for ${seconds}s` : 'Thoughts');
  return `<details class="thinking"${live ? ' open' : ''}>
    <summary>${ICONS.chev}${live ? '<span class="pulse"></span>' : ''}<span class="thinking-label">${esc(label)}</span></summary>
    <div class="thinking-body">${esc(text)}</div>
  </details>`;
}

function footerHtml(meta, content) {
  const parts = [];
  const m = meta && meta.metrics;
  if (m) {
    if (m.tokens_per_second) parts.push(`${m.tokens_per_second} tok/s`);
    if (m.completion_tokens) parts.push(`${m.completion_tokens} tokens`);
    if (m.response_time) parts.push(`${m.response_time}s`);
  }
  if (meta && meta.stopped && !meta.error) parts.push('<span class="msg-stopped">stopped</span>');
  const copy = content ? `<button class="icon-btn" type="button" data-act="copy" title="Copy reply">${ICONS.copy}</button>` : '';
  return parts.join('<span class="sep">·</span>') + copy;
}

function renderMessage(msg) {
  const node = document.createElement('article');
  node.className = `msg msg-${msg.role}`;
  if (msg.id) node.dataset.id = msg.id;
  if (msg.role === 'user') {
    node.innerHTML = `<div class="msg-body">${esc(msg.content)}</div>`;
    return node;
  }
  const meta = msg.meta || {};
  node.innerHTML = `
    <div class="msg-role">Assistant <span class="model-name">${esc(meta.model || '')}</span></div>
    <div class="msg-content">
      ${meta.thinking ? thinkingHtml(meta.thinking, meta.thinking_time, false) : ''}
      <div class="msg-body md">${mdToHtml(msg.content)}</div>
      ${meta.error ? `<div class="msg-error">${esc(meta.error)}</div>` : ''}
    </div>
    <div class="msg-footer">${footerHtml(meta, msg.content)}</div>`;
  node.dataset.raw = msg.content || '';
  return node;
}

messageList.addEventListener('click', async (e) => {
  const codeCopy = e.target.closest('.code-copy');
  if (codeCopy) {
    const code = codeCopy.closest('.code-block').querySelector('code');
    await copyText(code ? code.textContent : '', codeCopy, 'Copied');
    return;
  }
  const act = e.target.closest('[data-act="copy"]');
  if (act) {
    const node = act.closest('.msg');
    await copyText(node.dataset.raw || '', act, null);
  }
});

async function copyText(text, btn, label) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); } catch (err) { /* ignore */ }
    ta.remove();
  }
  if (label) {
    const old = btn.textContent;
    btn.textContent = label;
    setTimeout(() => { btn.textContent = old; }, 1200);
  } else {
    btn.style.color = 'var(--green)';
    setTimeout(() => { btn.style.color = ''; }, 1200);
  }
}

// ── Sending & streaming ──
form.addEventListener('submit', (e) => {
  e.preventDefault();
  if (stream) { stopStreaming(); return; }
  send();
});
input.addEventListener('input', () => { autosize(); updateSendButton(); });
input.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault();
    if (!stream) send();
  } else if (e.key === 'Escape' && stream) {
    stopStreaming();
  }
});

function stopStreaming() {
  if (!stream) return;
  stream.controller.abort();
}

async function send() {
  const text = input.value.trim();
  if (!text || stream) return;
  const model = currentModel();
  const sessionId = current ? current.id : null;
  const overrides = Object.keys(optionOverrides).length ? { ...optionOverrides } : null;

  input.value = '';
  autosize();
  showWelcome(false);
  messageList.appendChild(renderMessage({ role: 'user', content: text }));

  const node = document.createElement('article');
  node.className = 'msg msg-assistant';
  node.dataset.live = '1';
  node.innerHTML = `
    <div class="msg-role">Assistant <span class="model-name">${esc(model)}</span></div>
    <div class="msg-content"><div class="msg-body md"><span class="waiting"><i></i><i></i><i></i></span></div></div>
    <div class="msg-footer"></div>`;
  messageList.appendChild(node);
  stickToBottom = true;
  scrollToBottom(true);

  const controller = new AbortController();
  stream = { controller, sessionId, node, content: '', thinking: '', thinkStart: null, thinkEnd: null, frame: 0, model };
  updateSendButton();
  renderSessions();

  try {
    const res = await fetch(`${API}/chat/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, session_id: sessionId, model, options: overrides }),
      signal: controller.signal,
    });
    if (!res.ok) {
      let detail = res.statusText;
      try { detail = (await res.json()).detail || detail; } catch (e) { /* not json */ }
      throw new Error(detail);
    }
    await readSse(res.body, stream);
  } catch (e) {
    if (e.name === 'AbortError') {
      finishStream(stream, { stopped: true });
    } else {
      finishStream(stream, { error: e.message || 'Request failed' });
      loadModels(true);
    }
  }
}

async function readSse(body, st) {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  let nextIsError = false;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split('\n');
    buffer = lines.pop() || '';
    for (const line of lines) {
      if (line.startsWith('event: ')) { nextIsError = line.slice(7).trim() === 'error'; continue; }
      if (!line.startsWith('data: ')) continue;
      const data = line.slice(6);
      if (data === '[DONE]') { finishStream(st, {}); return; }
      let json;
      try { json = JSON.parse(data); } catch (e) { continue; }
      if (nextIsError || (json.status && json.status >= 400)) {
        nextIsError = false;
        st.error = json.error || 'Generation failed';
        continue;
      }
      handleEvent(st, json);
    }
  }
  if (stream === st) finishStream(st, { stopped: true });
}

function handleEvent(st, ev) {
  if (ev.delta != null) {
    if (ev.thinking) {
      if (st.thinkStart == null) st.thinkStart = performance.now();
      st.thinking += ev.delta;
    } else {
      if (st.thinkStart != null && st.thinkEnd == null) st.thinkEnd = performance.now();
      st.content += ev.delta;
    }
    scheduleRender(st);
    return;
  }
  switch (ev.type) {
    case 'session': {
      const sess = ev.session;
      st.sessionId = sess.id;
      upsertSession(sess);
      if (!current || current.id === sess.id) {
        current = { ...(current || {}), ...sess };
        chatTitle.textContent = sess.name || 'Chat';
        if (location.hash !== `#${sess.id}`) history.replaceState(null, '', `#${sess.id}`);
      }
      renderSessions();
      renderModelLabel();
      break;
    }
    case 'model_info':
      st.model = ev.model;
      if (st.node) st.node.querySelector('.model-name').textContent = ev.model;
      break;
    case 'metrics':
      st.metrics = ev;
      break;
    case 'message_saved':
      st.messageId = ev.id;
      break;
    case 'title': {
      const sess = sessions.find(s => s.id === ev.session_id);
      if (sess) sess.name = ev.title;
      if (current && current.id === ev.session_id) { current.name = ev.title; chatTitle.textContent = ev.title; document.title = `${ev.title} — Chat`; }
      renderSessions();
      break;
    }
    default:
      break;
  }
}

function scheduleRender(st) {
  if (st.frame || !st.node) return;
  st.frame = requestAnimationFrame(() => { st.frame = 0; renderLive(st, true); });
}

function thinkSeconds(st) {
  if (st.thinkStart == null) return null;
  return Math.max(0.1, ((st.thinkEnd != null ? st.thinkEnd : performance.now()) - st.thinkStart) / 1000).toFixed(1);
}

function renderLive(st, live) {
  if (!st.node) return;
  const contentEl = st.node.querySelector('.msg-content');
  const thinkingLive = live && st.thinkStart != null && st.thinkEnd == null && !st.content;
  let html = '';
  if (st.thinking) {
    html += thinkingHtml(st.thinking, thinkSeconds(st), thinkingLive);
  }
  const body = st.content ? mdToHtml(st.content) : (live && !st.thinking ? '<span class="waiting"><i></i><i></i><i></i></span>' : '');
  html += `<div class="msg-body md${live && st.content ? ' cursor' : ''}">${body}</div>`;
  // Keep the thinking block's open/closed state the user chose.
  const prev = contentEl.querySelector('.thinking');
  const userToggled = prev && prev.dataset.userToggled === '1';
  const wasOpen = prev ? prev.open : null;
  contentEl.innerHTML = html;
  const det = contentEl.querySelector('.thinking');
  if (det) {
    if (userToggled) { det.open = wasOpen; det.dataset.userToggled = '1'; }
    else det.open = thinkingLive;
    det.addEventListener('toggle', () => { det.dataset.userToggled = '1'; }, { once: true });
    if (thinkingLive) {
      const tb = det.querySelector('.thinking-body');
      tb.scrollTop = tb.scrollHeight;
    }
  }
  if (!live) highlightIn(contentEl);
  scrollToBottom(false);
}

function finishStream(st, extra) {
  if (st.frame) { cancelAnimationFrame(st.frame); st.frame = 0; }
  if (st.thinkStart != null && st.thinkEnd == null) st.thinkEnd = performance.now();
  const meta = {
    model: st.model,
    metrics: st.metrics,
    thinking: st.thinking,
    thinking_time: thinkSeconds(st),
    stopped: !!extra.stopped,
    error: extra.error || st.error || null,
  };
  if (st.node) {
    renderLive(st, false);
    st.node.dataset.raw = st.content;
    delete st.node.dataset.live;
    if (st.messageId) st.node.dataset.id = st.messageId;
    if (meta.error) {
      const errEl = document.createElement('div');
      errEl.className = 'msg-error';
      errEl.textContent = meta.error;
      st.node.querySelector('.msg-content').appendChild(errEl);
    }
    st.node.querySelector('.msg-footer').innerHTML = footerHtml(meta, st.content);
    if (!st.content && !st.thinking && !meta.error) st.node.remove();
  }
  if (stream === st) {
    stream = null;
    updateSendButton();
  }
  const sess = sessions.find(s => s.id === st.sessionId);
  if (sess) { sess.last_message_at = new Date().toISOString(); sess.message_count = (sess.message_count || 0) + 2; upsertSession(sess); }
  renderSessions();
  // The reply finished while another chat was open: refresh that list entry
  // only; the messages are loaded from the server when the user returns.
  scrollToBottom(false);
}

// ── Sidebar toggle, routing, shortcuts ──
function setSidebar(collapsed) {
  shell.classList.toggle('sidebar-collapsed', collapsed);
  try { localStorage.setItem(LS_SIDEBAR, collapsed ? '1' : '0'); } catch (e) { /* ignore */ }
}
$('sidebar-toggle').addEventListener('click', () => setSidebar(!shell.classList.contains('sidebar-collapsed')));
$('new-chat-btn').addEventListener('click', () => { if (location.hash) location.hash = ''; else newChat(); if (window.innerWidth <= 720) setSidebar(true); });
$('banner-retry').addEventListener('click', async () => { $('banner-retry').disabled = true; await loadModels(true); $('banner-retry').disabled = false; });

function route() {
  const m = location.hash.match(/^#([a-f0-9]{32})$/i);
  if (m) openSession(m[1]);
  else newChat();
}
window.addEventListener('hashchange', route);

document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'o') { e.preventDefault(); $('new-chat-btn').click(); }
  if (e.key === 'Escape' && !modelMenu.hidden) openModelMenu(false);
});

// ── Init ──
(async function init() {
  try { if (localStorage.getItem(LS_SIDEBAR) === '1' || (localStorage.getItem(LS_SIDEBAR) == null && window.innerWidth <= 720)) setSidebar(true); } catch (e) { /* ignore */ }
  updateSendButton();
  await Promise.all([loadConfig(), loadModels(true), loadSessions()]);
  route();
  setInterval(() => loadModels(false), STATUS_POLL_MS);
  setInterval(() => { if (!stream) renderSessions(); }, 60000);
})();
