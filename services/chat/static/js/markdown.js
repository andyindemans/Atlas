// Minimal Markdown -> HTML for chat replies. Everything is HTML-escaped first
// and only the markup this file produces is emitted, so model output can never
// inject tags. Handles fenced code (also unclosed, for streaming), headings,
// lists with nesting, blockquotes, tables, rules, emphasis, inline code, links.

export function esc(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

// Control characters cannot come from escaped model text, so they make safe
// placeholder delimiters for the pieces that are rendered separately.
const NUL = '\u0000';
const FENCE_RE = /```[ \t]*([\w+#.-]*)[^\n]*\n([\s\S]*?)(?:\n[ \t]*```[ \t]*(?=\n|$)|$)/g;
const PLACEHOLDER = (n) => `${NUL}BLOCK${n}${NUL}`;
const PLACEHOLDER_RE = /^\u0000BLOCK(\d+)\u0000$/;
const CODE_RE = /\u0000(\d+)\u0000/g;
const LIST_RE = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const HEADING_RE = /^(#{1,6})\s+(.*?)\s*#*\s*$/;
const HR_RE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const TABLE_SEP_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const SAFE_URL_RE = /^(https?:\/\/|mailto:)/i;

export function codeBlockHtml(lang, code) {
  const language = (lang || '').toLowerCase();
  return `<div class="code-block"><div class="code-head"><span>${esc(language || 'text')}</span>` +
    `<button class="code-copy" type="button" title="Copy code">Copy</button></div>` +
    `<pre><code class="${language ? 'language-' + esc(language) : ''}">${esc(code)}</code></pre></div>`;
}

function inline(raw) {
  let s = esc(raw.replace(/\u0000/g, ''));
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (m, c) => { codes.push(c); return `${NUL}${codes.length - 1}${NUL}`; });
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^\w])__(.+?)__(?!\w)/g, '$1<strong>$2</strong>');
  s = s.replace(/(^|[^*\w])\*([^*\n]+?)\*(?!\w)/g, '$1<em>$2</em>');
  s = s.replace(/(^|[^\w])_([^_\n]+?)_(?!\w)/g, '$1<em>$2</em>');
  s = s.replace(/~~(.+?)~~/g, '<del>$1</del>');
  s = s.replace(/\[([^\]\n]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g, (m, text, url) =>
    SAFE_URL_RE.test(url) ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${text}</a>` : `${text} (${url})`);
  s = s.replace(/(^|[^"'>=\w])(https?:\/\/[^\s<]*[^\s<.,;:!?)"'])/g, '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');
  s = s.replace(CODE_RE, (m, n) => `<code>${codes[n]}</code>`);
  return s;
}

function buildList(items, from, to) {
  let html = '';
  const ordered = items[from].ordered;
  let k = from;
  while (k < to) {
    const it = items[k];
    let j = k + 1;
    while (j < to && items[j].indent > it.indent + 1) j++;
    html += '<li>' + it.lines.map(inline).join('<br>') +
      (j > k + 1 ? buildList(items, k + 1, j) : '') + '</li>';
    k = j;
  }
  return ordered ? `<ol>${html}</ol>` : `<ul>${html}</ul>`;
}

function parseList(lines, i) {
  const items = [];
  while (i < lines.length) {
    const m = lines[i].match(LIST_RE);
    if (m) { items.push({ indent: m[1].length, ordered: /\d/.test(m[2]), lines: [m[3]] }); i++; continue; }
    if (lines[i].trim() === '') {
      // A blank line keeps the list going only for another item of the same
      // kind; "- a" followed by "1. b" starts a new list.
      const nm = i + 1 < lines.length ? lines[i + 1].match(LIST_RE) : null;
      if (nm && (nm[1].length > items[0].indent || /\d/.test(nm[2]) === items[0].ordered)) { i++; continue; }
      break;
    }
    if (items.length && /^\s{2,}\S/.test(lines[i])) { items[items.length - 1].lines.push(lines[i].trim()); i++; continue; }
    break;
  }
  return { html: buildList(items, 0, items.length), next: i };
}

function splitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|')) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));
}

function parseTable(lines, i) {
  const header = splitRow(lines[i]);
  const aligns = splitRow(lines[i + 1]).map(c => /^:-+:$/.test(c) ? 'center' : /-+:$/.test(c) ? 'right' : '');
  let html = '<table><thead><tr>' + header.map((c, k) =>
    `<th${aligns[k] ? ` style="text-align:${aligns[k]}"` : ''}>${inline(c)}</th>`).join('') + '</tr></thead><tbody>';
  i += 2;
  while (i < lines.length && lines[i].includes('|') && lines[i].trim() !== '') {
    const cells = splitRow(lines[i]);
    html += '<tr>' + header.map((_, k) =>
      `<td${aligns[k] ? ` style="text-align:${aligns[k]}"` : ''}>${inline(cells[k] || '')}</td>`).join('') + '</tr>';
    i++;
  }
  return { html: html + '</tbody></table>', next: i };
}

function isTableStart(lines, i) {
  return lines[i].includes('|') && i + 1 < lines.length && TABLE_SEP_RE.test(lines[i + 1]);
}

function isBlockStart(line) {
  return PLACEHOLDER_RE.test(line) || HEADING_RE.test(line) || HR_RE.test(line) ||
    LIST_RE.test(line) || /^>/.test(line);
}

function renderBlocks(text, blocks) {
  const lines = text.split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const ph = line.match(PLACEHOLDER_RE);
    if (ph) { out.push(blocks[+ph[1]]); i++; continue; }
    if (line.trim() === '') { i++; continue; }
    let m;
    if ((m = line.match(HEADING_RE))) { out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
    if (HR_RE.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^>/.test(line)) {
      const quoted = [];
      while (i < lines.length && /^>/.test(lines[i])) { quoted.push(lines[i].replace(/^>\s?/, '')); i++; }
      out.push(`<blockquote>${renderBlocks(quoted.join('\n'), blocks)}</blockquote>`);
      continue;
    }
    if (isTableStart(lines, i)) { const t = parseTable(lines, i); out.push(t.html); i = t.next; continue; }
    if (LIST_RE.test(line)) { const l = parseList(lines, i); out.push(l.html); i = l.next; continue; }
    const para = [line];
    i++;
    while (i < lines.length && lines[i].trim() !== '' && !isBlockStart(lines[i]) && !isTableStart(lines, i)) {
      para.push(lines[i]); i++;
    }
    out.push(`<p>${para.map(inline).join('<br>')}</p>`);
  }
  return out.join('\n');
}

export function mdToHtml(text) {
  const blocks = [];
  const src = String(text == null ? '' : text).replace(/\r\n?/g, '\n').replace(/\u0000/g, '')
    .replace(FENCE_RE, (m, lang, code) => { blocks.push(codeBlockHtml(lang, code)); return '\n' + PLACEHOLDER(blocks.length - 1) + '\n'; });
  return renderBlocks(src, blocks);
}
