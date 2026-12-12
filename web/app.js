// SPDX-License-Identifier: MIT  (see LICENSE)
// Hearthvault: the page. Plain JavaScript, no libraries, no outside requests.
'use strict';

/* ============================================================================ helpers */

const $ = (sel, root = document) => root.querySelector(sel);

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'html') e.innerHTML = v;
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid !== null && kid !== undefined && kid !== false)
    e.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return e;
}

function esc(s) {
  return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

async function api(method, url, body) {
  const opt = { method, headers: {} };
  // The server only accepts changes sent as JSON (that keeps other web sites out), so every
  // POST, PUT and PATCH carries a JSON body, even an empty one.
  if (body === undefined && method !== 'GET' && method !== 'DELETE') body = {};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(url, opt);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `${r.status} ${r.statusText}`);
  return data;
}

let toastTimer;
function toast(text, bad = false) {
  const t = $('#toast');
  t.textContent = text; t.className = bad ? 'bad' : ''; t.hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, bad ? 7000 : 3000);
}

// Small per-browser preferences (sidebar width, wide view, open Settings sections).
function pref(key, fallback) {
  try { const v = localStorage.getItem('lac.' + key); return v === null ? fallback : JSON.parse(v); } catch (e) { return fallback; }
}
function setPref(key, value) {
  try { localStorage.setItem('lac.' + key, JSON.stringify(value)); } catch (e) { /* storage blocked: fine */ }
}

function when(iso, withDate = true) {
  if (!iso) return '';
  const d = new Date(iso);
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (!withDate) return time;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  if (d >= today) return time;
  return d.toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' }) + ' ' + time;
}

function bytes(n) {
  if (!n) return '';
  return n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : (n / 1e6).toFixed(0) + ' MB';
}

// A button that needs a second click within 4 seconds (no pop-up dialogs).
function confirmClick(btn, label, action) {
  if (btn.dataset.armed) { delete btn.dataset.armed; btn.classList.remove('confirm'); btn.textContent = label; action(); return; }
  btn.dataset.armed = '1'; btn.classList.add('confirm'); btn.textContent = 'Click again to confirm';
  setTimeout(() => { if (btn.dataset.armed) { delete btn.dataset.armed; btn.classList.remove('confirm'); btn.textContent = label; } }, 4000);
}

/* ============================================================================ Markdown
   A small, safe renderer: all text is escaped first, links only allow http(s) and mailto,
   and pictures are shown as links (loading them would contact another site). */

function mdInline(src) {
  const codes = [], links = [];
  let s = src.replace(/`([^`\n]+)`/g, (m, c) => { codes.push(c); return `\u0000${codes.length - 1}\u0000`; });
  s = s.replace(/!\[([^\]\n]*)\]\(((?:https?:|mailto:)[^\s)]+)\)/g, (m, t, u) => `[Picture: ${t || u}](${u})`);
  s = s.replace(/\[([^\]\n]+)\]\(((?:https?:|mailto:)[^\s)]+)(?:\s+"[^"]*")?\)/g, (m, t, u) => { links.push([t, u]); return `\u0001${links.length - 1}\u0001`; });
  s = esc(s);
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<]+[^\s<.,;:!?)\]'"])/g, (m, p, u) => `${p}<a href="${u}" target="_blank" rel="noopener noreferrer">${u}</a>`);
  s = s.replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^\w])__(?=\S)([\s\S]*?\S)__(?!\w)/g, '$1<strong>$2</strong>');
  s = s.replace(/(^|[^*\w])\*(?=[^\s*])([^*\n]*?[^\s*])\*(?![*\w])/g, '$1<em>$2</em>');
  s = s.replace(/(^|[^\w])_(?=[^\s_])([^_\n]*?[^\s_])_(?!\w)/g, '$1<em>$2</em>');
  s = s.replace(/~~(?=\S)([^~\n]*?\S)~~/g, '<del>$1</del>');
  s = s.replace(/\u0001(\d+)\u0001/g, (m, i) => {
    const [t, u] = links[+i];
    return `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${mdInline(t)}</a>`;
  });
  return s.replace(/\u0000(\d+)\u0000/g, (m, i) => `<code>${esc(codes[+i])}</code>`);
}

const RE_FENCE = /^\s{0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const RE_HEAD = /^\s{0,3}(#{1,6})\s+(.*)$/;
const RE_HR = /^\s{0,3}([-*_])(\s*\1){2,}\s*$/;
const RE_QUOTE = /^\s{0,3}>/;
const RE_ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const RE_TSEP = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function indentOf(s) { return s.match(/^\s*/)[0].replace(/\t/g, '    ').length; }
function isTableStart(line, next) { return line.includes('|') && next !== undefined && RE_TSEP.test(next); }
function isBlockStart(line, next) {
  return RE_FENCE.test(line) || RE_HEAD.test(line) || RE_HR.test(line) || RE_QUOTE.test(line) || RE_ITEM.test(line) || isTableStart(line, next);
}
function splitRow(line) {
  let s = line.trim();
  if (s.startsWith('|')) s = s.slice(1);
  if (s.endsWith('|') && !s.endsWith('\\|')) s = s.slice(0, -1);
  return s.split(/(?<!\\)\|/).map(c => c.trim().replace(/\\\|/g, '|'));
}
function codeBlock(code, lang) {
  return `<div class="code"><div class="codebar"><span>${esc(lang || 'code')}</span>` +
    `<button type="button" class="small" data-copy>Copy</button></div><pre><code>${esc(code)}</code></pre></div>`;
}

function parseList(lines, i) {
  const first = lines[i].match(RE_ITEM);
  const base = indentOf(first[1]);
  const ordered = /\d/.test(first[2]);
  const items = [];
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      let j = i + 1;
      while (j < lines.length && !lines[j].trim()) j++;
      if (j < lines.length && indentOf(lines[j]) >= base && (indentOf(lines[j]) > base || RE_ITEM.test(lines[j]))) { i = j; continue; }
      break;
    }
    const m = line.match(RE_ITEM);
    const ind = indentOf(line);
    if (m && ind === base) {
      if (/\d/.test(m[2]) !== ordered) break;
      items.push({ text: [m[3]], sub: [] }); i++;
    } else if (items.length && ind > base) {
      items[items.length - 1].sub.push(line); i++;
    } else if (items.length && !m && !isBlockStart(line, lines[i + 1])) {
      items[items.length - 1].text.push(line.trim()); i++;
    } else break;
  }
  const tag = ordered ? 'ol' : 'ul';
  const start = ordered ? parseInt(first[2], 10) : 1;
  const html = items.map(it => {
    let sub = '';
    if (it.sub.length) {
      const cut = Math.min(...it.sub.filter(l => l.trim()).map(indentOf));
      sub = mdBlocks(it.sub.map(l => l.replace(/\t/g, '    ').slice(cut)).join('\n'));
    }
    return `<li>${it.text.map(mdInline).join('<br>')}${sub}</li>`;
  }).join('');
  return [`<${tag}${ordered && start !== 1 ? ` start="${start}"` : ''}>${html}</${tag}>`, i];
}

function mdBlocks(src) {
  const lines = src.replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const fence = line.match(RE_FENCE);
    if (fence) {
      const mark = fence[1], buf = [];
      i++;
      while (i < lines.length && !lines[i].trim().startsWith(mark)) buf.push(lines[i++]);
      i++;
      out.push(codeBlock(buf.join('\n'), fence[2]));
      continue;
    }
    if (!line.trim()) { i++; continue; }
    const h = line.match(RE_HEAD);
    if (h) { out.push(`<h${h[1].length}>${mdInline(h[2].replace(/\s+#+\s*$/, ''))}</h${h[1].length}>`); i++; continue; }
    if (RE_HR.test(line)) { out.push('<hr>'); i++; continue; }
    if (RE_QUOTE.test(line)) {
      const buf = [];
      while (i < lines.length && RE_QUOTE.test(lines[i])) buf.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
      out.push(`<blockquote>${mdBlocks(buf.join('\n'))}</blockquote>`);
      continue;
    }
    if (isTableStart(line, lines[i + 1])) {
      const head = splitRow(line);
      const align = splitRow(lines[i + 1]).map(c => c.startsWith(':') && c.endsWith(':') ? 'center' : c.endsWith(':') ? 'right' : '');
      const cell = (tag, c, k) => `<${tag}${align[k] ? ` style="text-align:${align[k]}"` : ''}>${mdInline(c)}</${tag}>`;
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes('|')) rows.push(splitRow(lines[i++]));
      out.push('<table><thead><tr>' + head.map((c, k) => cell('th', c, k)).join('') + '</tr></thead><tbody>' +
        rows.map(r => '<tr>' + head.map((_, k) => cell('td', r[k] || '', k)).join('') + '</tr>').join('') + '</tbody></table>');
      continue;
    }
    if (RE_ITEM.test(line)) { const [html, next] = parseList(lines, i); out.push(html); i = next; continue; }
    const buf = [];
    while (i < lines.length && lines[i].trim() && (!buf.length || !isBlockStart(lines[i], lines[i + 1]))) buf.push(lines[i++]);
    out.push(`<p>${buf.map(l => mdInline(l.trim())).join('<br>')}</p>`);
  }
  return out.join('');
}

function md(src) { return mdBlocks(src || ''); }

/* ============================================================================ sortable, filterable tables */

function makeTable({ columns, rows, placeholder = 'Type to filter', onRowClick, empty = 'Nothing to show.', sortKey, sortDir = 1, limit = 0, onDraw }) {
  const wrap = el('div', { class: 'dt-wrap' });
  const filter = el('input', { type: 'search', placeholder, 'aria-label': placeholder });
  const count = el('span', { class: 'muted' });
  const table = el('table', { class: 'dt' });
  wrap.append(el('div', { class: 'dt-bar' }, filter, count), table);
  let key = sortKey, dir = sortDir, showAll = !limit;
  const more = el('div', { class: 'showall' });
  wrap.append(more);
  const text = r => columns.map(c => String(c.value ? c.value(r) : r[c.key] ?? '')).join(' ').toLowerCase();

  function draw() {
    const words = filter.value.toLowerCase().split(/\s+/).filter(Boolean);
    let list = rows.filter(r => { const t = text(r); return words.every(w => t.includes(w)); });
    if (key) {
      const col = columns.find(c => c.key === key);
      const v = r => (col.sort ? col.sort(r) : col.value ? col.value(r) : r[key]);
      list = list.slice().sort((a, b) => {
        const x = v(a), y = v(b);
        if (x === y) return 0;
        if (x === null || x === undefined || x === '') return 1;
        if (y === null || y === undefined || y === '') return -1;
        return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true, sensitivity: 'base' })) * dir;
      });
    }
    const shown = showAll ? list : list.slice(0, limit);
    more.replaceChildren(list.length > shown.length ? el('button', { type: 'button', class: 'small', onclick: () => { showAll = true; draw(); } },
      `Show all ${list.length}`) : '');
    table.replaceChildren(
      el('thead', {}, el('tr', {}, columns.map(c => el('th', {
        title: c.sortable === false ? null : 'Click to sort',
        onclick: c.sortable === false ? null : () => { dir = key === c.key ? -dir : 1; key = c.key; draw(); },
      }, c.label, key === c.key ? el('span', { class: 'arrow' }, dir > 0 ? '▲' : '▼') : null)))),
      el('tbody', {}, shown.length ? shown.map(r => el('tr', { class: onRowClick ? 'click' : null, onclick: onRowClick ? e => { if (!e.target.closest('button,a,input')) onRowClick(r); } : null },
        columns.map(c => { const td = el('td', { class: c.nowrap ? 'nowrap' : null }); const v = c.render ? c.render(r) : c.value ? c.value(r) : (r[c.key] ?? ''); if (v instanceof Node) td.append(v); else td.innerHTML = c.html ? v : esc(v); return td; })))
        : el('tr', {}, el('td', { colspan: columns.length, class: 'muted' }, empty))));
    count.textContent = words.length ? `${list.length} of ${rows.length}` : `${rows.length} ${rows.length === 1 ? 'row' : 'rows'}`;
    if (onDraw) onDraw(list);
  }
  filter.addEventListener('input', draw);
  draw();
  wrap.redraw = draw;
  return wrap;
}

// A makeTable with tick boxes and bulk delete. deleteIds(ids) does the deleting; noun names the rows.
function bulkTable(opts, { deleteIds, noun }) {
  const sel = new Set();
  let shown = [];
  const bar = el('div', { class: 'row bulk' });
  const table = makeTable({
    ...opts,
    onDraw: list => { shown = list; drawBar(); if (opts.onDraw) opts.onDraw(list); },
    columns: [{ key: 'pick', label: '', sortable: false, value: () => '', render: r => el('input', {
      type: 'checkbox', 'aria-label': 'Select', checked: sel.has(r.id),
      onchange: e => { if (e.target.checked) sel.add(r.id); else sel.delete(r.id); drawBar(); } }) }, ...opts.columns],
  });
  function drawBar() {
    const label = `Delete selected (${sel.size})`;
    bar.replaceChildren(
      el('button', { type: 'button', class: 'small', disabled: !shown.length, onclick: () => { shown.forEach(r => sel.add(r.id)); table.redraw(); } },
        `Select all ${shown.length} shown`),
      el('button', { type: 'button', class: 'small', disabled: !sel.size, onclick: () => { sel.clear(); table.redraw(); } }, 'Select none'),
      el('button', { type: 'button', class: 'small danger', disabled: !sel.size, onclick: e => confirmClick(e.target, label, async () => {
        const n = sel.size;
        try { await deleteIds([...sel]); toast(`Deleted ${n} ${n === 1 ? noun : (noun.endsWith('y') ? noun.slice(0, -1) + 'ies' : noun + 's')}.`); }
        catch (err) { toast(err.message, true); }
      }) }, label));
  }
  const wrap = el('div', {}, bar, table);
  return wrap;
}

/* ============================================================================ state */

const S = {
  settings: {}, backends: [], presets: [], dataFile: '',
  chats: [], chat: null,                      // chat = saved chat with messages
  draft: { backend_id: null, model: '', system_prompt: '', web: 0, think: '', use_global: 1, memory: 1, app_prompts: 1, prompt_place: '' },   // a new chat before its first message
  web: null,                                  // web search settings and private-search status
  models: {},                                 // backend id -> [{id, size, params, quant}]
  modelErr: {},                               // backend id -> error text
  streaming: null,                            // AbortController while a reply streams
  pending: [],                                // pictures and documents waiting to go with the next message
};

const current = () => S.chat || S.draft;
const backendById = id => S.backends.find(b => b.id === Number(id));
let WHERE = { local: ['This PC', 'Runs on this computer'], network: ['Your network', 'Runs on another device on your network'],
  internet: ['Internet', 'Your messages leave this PC and go to this server'] };

async function loadState() {
  const st = await api('GET', '/api/state');
  S.settings = st.settings; S.backends = st.backends; S.presets = st.presets; S.dataFile = st.data_file;
  S.exportParts = st.export_parts || {};
  S.remote = st.remote || null;
  if (S.remote) {
    // A paired device: the hub PC's settings are changed there.
    $('#settingsLink').hidden = true;
    $('#remoteLine').hidden = false;
    $('#remoteLine').textContent = `${S.remote.device}, using the home hub on ${S.remote.hub} (Hearthvault ${st.version})`;
    WHERE.local = ['Hub PC', `Runs on the hub PC (${S.remote.hub})`];
    $('#memPcBtn').textContent = `Fill in the hub PC's details`;     // a browser can't read its own computer's details
    $('#memPcBtn').title = `Adds standard memories about ${S.remote.hub}, the hub PC (a browser can't read this ` +
      `computer's details; run Hearthvault on this computer and use the button there).`;
    // "Ollama (this PC)" means the hub here: show it that way (only the name shown; the hub keeps its own).
    S.backends.forEach(b => { b.name = b.name.replace(/\bthis PC\b/i, 'hub PC'); });
  }
  document.documentElement.dataset.theme = S.settings.theme || 'auto';
  $('#aboutLine').textContent = `Hearthvault ${st.version}. MIT license.`;
  const ver = $('#brandVersion');                   // the running version, beside the name
  ver.textContent = st.version; ver.hidden = false;
  ver.title = `Hearthvault ${st.version}${S.remote ? ' on the hub' : ''}. Click for Help.`;
  showUpdateState(st);
}

async function loadChats() {
  S.chats = await api('GET', '/api/chats');
  drawChatList();
}

async function loadModels(bid, force = false) {
  if (!bid) return [];
  if (S.models[bid] && !force) return S.models[bid];
  try {
    const r = await api('GET', `/api/backends/${bid}/models`);
    S.models[bid] = r.models; delete S.modelErr[bid];
  } catch (e) {
    S.models[bid] = []; S.modelErr[bid] = e.message;
  }
  return S.models[bid];
}

/* ============================================================================ sidebar */

function drawChatList() {
  const words = $('#chatFilter').value.toLowerCase().split(/\s+/).filter(Boolean);
  const list = S.chats.filter(c => words.every(w => c.title.toLowerCase().includes(w)));
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const day = 864e5;
  const group = c => c.pinned ? 'Pinned' : (() => {
    const t = new Date(c.updated);
    return t >= today ? 'Today' : t >= today - day ? 'Yesterday' : t >= today - 7 * day ? 'Previous 7 days' : 'Older';
  })();
  const nav = $('#chatList');
  nav.replaceChildren();
  let last = '';
  for (const c of list) {
    const g = group(c);
    if (g !== last) { nav.append(el('div', { class: 'group' }, g)); last = g; }
    nav.append(el('a', { href: `#/chat/${c.id}`, class: 'chatitem' + (S.chat && S.chat.id === c.id ? ' active' : ''), title: c.title },
      c.pinned ? el('span', { class: 'pin' }, '●') : null, c.title));
  }
  if (!list.length) nav.append(el('p', { class: 'muted' }, S.chats.length ? 'No chat titles match. Press Enter to search inside messages.' : 'No chats yet.'));
}

/* ============================================================================ chat view */

function showView(name) {
  for (const v of ['chatView', 'searchView', 'settingsView', 'exportView', 'memoriesView', 'helpView', 'missionView']) $('#' + v).hidden = v !== name;
  document.querySelectorAll('.sidefoot a').forEach(a => a.classList.toggle('active', a.getAttribute('href') === `#/${name.replace('View', '')}`));
}

async function openChat(id, focusMsg) {
  if (S.streaming) S.streaming.abort();
  try {
    S.chat = await api('GET', `/api/chats/${id}`);
  } catch (e) { toast(e.message, true); location.hash = '#/new'; return; }
  showView('chatView');
  drawChatHeader();
  drawMessages();
  drawChatList();
  await drawPickers();
  if (focusMsg) {
    const m = document.getElementById('m' + focusMsg);
    if (m) {
      const fold = m.closest('details.earlier');
      if (fold) fold.open = true;          // a message from before Start fresh: show the earlier messages
      m.scrollIntoView({ block: 'center' }); m.classList.add('flash');
    } else toast('That message is no longer in this chat (it was deleted).', true);
  }
  $('#input').focus();
}

function newChat() {
  if (S.streaming) S.streaming.abort();
  const from = S.chat || S.draft;     // the chat (or unsaved new chat) that was open
  S.chat = null;
  S.draft = { backend_id: Number(S.settings.default_backend_id) || (S.backends[0] && S.backends[0].id) || null,
    model: S.settings.default_model || '', system_prompt: '', use_global: 1, app_prompts: 1, prompt_place: '',
    web: S.settings.default_web === '1' ? 1 : 0, think: S.settings.default_think === 'off' ? 'off' : '',
    memory: S.settings.default_memory === '0' ? 0 : 1 };
  if (from && S.settings.new_chat_copies !== '0') {
    // New chat keeps the open chat's backend, model, Web and Thinking settings (not its own prompt).
    Object.assign(S.draft, { backend_id: from.backend_id || S.draft.backend_id, model: from.model || S.draft.model,
      web: from.web ? 1 : 0, think: from.think === 'off' ? 'off' : '', memory: from.memory === 0 ? 0 : 1 });
  }
  showView('chatView');
  drawChatHeader();
  drawMessages();
  drawChatList();
  drawPickers();
  $('#input').focus();
}

function drawChatHeader() {
  const c = current();
  $('#chatTitle').textContent = S.chat ? S.chat.title : 'New chat';
  // Export goes through the Export screen (this chat picked), so what goes into the file is in view first.
  $('#exportBtn').classList.toggle('disabled', !S.chat);
  if (S.chat) $('#exportBtn').href = `#/export/${S.chat.id}`; else $('#exportBtn').removeAttribute('href');
  $('#pinBtn').disabled = $('#deleteBtn').disabled = !S.chat;
  const lastId = S.chat && S.chat.messages && S.chat.messages.length ? S.chat.messages[S.chat.messages.length - 1].id : 0;
  $('#freshBtn').disabled = !lastId || (S.chat.fresh_from || 0) >= lastId;
  $('#pinBtn').textContent = S.chat && S.chat.pinned ? 'Unpin' : 'Pin';
  const glob = (S.settings.global_system_prompt || '').trim();
  const plain = c.app_prompts === 0;               // only the chat's own prompt is sent
  const useGlobal = c.use_global !== 0 && !plain;
  $('#sysBtn').classList.toggle('on', !!(c.system_prompt || '').trim() || (useGlobal && !!glob));
  $('#sysBtn').title = plain ? "Only this chat's prompt is sent (Hearthvault's own instructions are off)"
    : [useGlobal && glob ? 'Uses the system prompt for all chats' : '', (c.system_prompt || '').trim() ? 'has its own system prompt' : '']
      .filter(Boolean).join(' and ') || 'No system prompt';
  $('#sysBtn').textContent = plain ? 'System prompt (exact)' : 'System prompt';
  $('#sysAppPrompts').checked = !plain;
  $('#sysPlace').value = c.prompt_place === 'message' ? 'message' : '';
  showPlainOptions(plain);
  $('#sysUseGlobal').checked = c.use_global !== 0;
  $('#sysGlobalText').textContent = glob || 'There is no system prompt for all chats yet. Add one in Settings.';
  $('#sysGlobalText').classList.toggle('off', !useGlobal && !!glob);
  const webOn = !!c.web && !plain, memOn = c.memory !== 0 && !plain;
  $('#webBtn').setAttribute('aria-pressed', webOn ? 'true' : 'false');
  $('#webBtn').textContent = webOn ? 'Web: on' : 'Web: off';
  $('#memBtn').setAttribute('aria-pressed', memOn ? 'true' : 'false');
  $('#memBtn').textContent = memOn ? 'Memory: on' : 'Memory: off';
  $('#webBtn').disabled = $('#memBtn').disabled = plain;
  $('#webBtn').title = $('#memBtn').title = plain ? "Off while Hearthvault's own instructions are off (System prompt)" : '';
  $('#thinkSel').value = c.think === 'off' ? 'off' : '';
  $('#sysText').value = c.system_prompt || '';
  const b = backendById(c.backend_id);
  const badge = $('#whereBadge');
  if (b) { badge.className = 'badge ' + b.where; badge.textContent = WHERE[b.where][0]; badge.title = WHERE[b.where][1]; badge.hidden = false; }
  else badge.hidden = true;
  document.title = (S.chat ? S.chat.title + ' - ' : '') + 'Hearthvault';
}

async function drawPickers() {
  const c = current();
  $('#backendList').replaceChildren(...S.backends.map(b => el('option', { value: b.name })));
  const b = backendById(c.backend_id);
  $('#backendInp').value = b ? b.name : '';
  $('#modelInp').value = c.model || '';
  $('#modelList').replaceChildren();
  $('#modelInfo').textContent = '';
  setStatus(b ? `Connecting to ${b.name}…` : 'Pick a backend.');
  if (!b) return;
  const models = await loadModels(b.id);
  if (current() !== c) return;      // the user moved on while models loaded
  // (the label starts with the name: some browsers show only the label in the list)
  $('#modelList').replaceChildren(...models.map(m => el('option', { value: m.id },
    [m.id, m.params, m.quant, bytes(m.size), m.vision ? 'reads pictures' : ''].filter(Boolean).join(' · '))));
  if (S.modelErr[b.id]) setStatus(S.modelErr[b.id], true);
  else setStatus(`${b.name}: ${models.length} ${models.length === 1 ? 'model' : 'models'} available` +
    (models.length ? '' : '. Download one first, for example in PowerShell: ollama pull qwen3.5:9b'));
  if (!c.model && models.length) await setModel(startingModel(b.id, models));
  showModelInfo();
}

// The model a chat starts with when none is set: the default model (Settings, Defaults for new chats; on a paired
// device, the hub's), else the model of the most recent chat on this backend, else the first one.
function startingModel(backendId, models) {
  const have = id => id && models.some(m => m.id === id);
  if (have(S.settings.default_model)) return S.settings.default_model;
  const recent = (S.chats || []).filter(ch => ch.backend_id === backendId && have(ch.model))
    .sort((x, y) => (y.updated || '').localeCompare(x.updated || ''))[0];
  return recent ? recent.model : models[0].id;
}

function showModelInfo() {
  const c = current();
  const m = (S.models[c.backend_id] || []).find(x => x.id === c.model);
  $('#modelInfo').textContent = m ? [m.params && m.params + ' parameters', m.quant, bytes(m.size),
    m.vision ? 'reads pictures' : ''].filter(Boolean).join(' · ') : '';
  drawAttachRow();
}

/* ============================================================================ attachments */

const MAX_SIDE = 1600;          // pictures are shrunk to this many pixels on the longest side before sending
const MAX_PENDING = 20;         // files with one message (a scanned PDF adds its pages as pictures)
const currentModel = () => (S.models[current().backend_id] || []).find(x => x.id === current().model);

function readDataURL(blob) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(r.result);
    r.onerror = () => reject(new Error("couldn't read the file"));
    r.readAsDataURL(blob);
  });
}

// Large pictures are shrunk (screenshots stay PNG so text stays sharp; photos become JPEG).
async function shrinkPicture(dataUrl, type) {
  const img = new Image();
  await new Promise((ok, bad) => { img.onload = ok; img.onerror = () => bad(new Error("this picture can't be opened")); img.src = dataUrl; });
  const scale = Math.min(1, MAX_SIDE / Math.max(img.naturalWidth, img.naturalHeight));
  if (scale >= 1 && dataUrl.length < 6e6) return dataUrl;
  const cv = document.createElement('canvas');
  cv.width = Math.max(1, Math.round(img.naturalWidth * scale));
  cv.height = Math.max(1, Math.round(img.naturalHeight * scale));
  cv.getContext('2d').drawImage(img, 0, 0, cv.width, cv.height);
  return type === 'image/png' ? cv.toDataURL('image/png') : cv.toDataURL('image/jpeg', 0.9);
}

function attachmentMeta(a) {
  if (a.kind === 'image') return '';
  if (a.scan) return `scan · ${a.pages} page${a.pages === 1 ? '' : 's'}, read as pictures`;
  const bits = [];
  if (a.pages) bits.push(`${a.pages} page${a.pages === 1 ? '' : 's'}`);
  if (a.chars) bits.push(`about ${Math.max(1, Math.round(a.chars / 4)).toLocaleString()} tokens`);
  return bits.join(' · ');
}

async function addFiles(files) {
  for (const file of files) {
    if (S.pending.length >= MAX_PENDING) { toast(`At most ${MAX_PENDING} files go with one message.`, true); break; }
    const picture = /^image\/(png|jpeg|gif|webp)$/.test(file.type);
    const stamp = new Date().toTimeString().slice(0, 8).replace(/:/g, '-');
    const name = file.name || (picture ? `Pasted picture ${stamp}.png` : `Pasted text ${stamp}.txt`);
    const item = { key: Math.random(), name, kind: picture ? 'image' : 'document', busy: true };
    S.pending.push(item);
    drawAttachRow();
    try {
      if (file.size > 25e6 && !picture) throw new Error('larger than 25 MB');
      let url = await readDataURL(file);
      if (picture && file.type !== 'image/gif') url = await shrinkPicture(url, file.type);
      const att = await api('POST', '/api/attachments', { name, data: url.slice(url.indexOf(',') + 1) });
      const scan = att.scan && att.scan.pictures ? att.scan : null;     // a scanned PDF: its page pictures
      if (scan) att.scan = true;
      Object.assign(item, att, { busy: false, preview: picture ? url : null });
      if (scan) await addScanPages(name, scan);
    } catch (e) {
      S.pending = S.pending.filter(x => x !== item);
      toast(`${name}: ${e.message}`, true);
    }
    drawAttachRow();
  }
}

/* A scanned PDF: the server took its page pictures out; shrink them like any picture and attach them. */
async function addScanPages(name, scan) {
  for (const p of scan.pictures) {
    if (S.pending.length >= MAX_PENDING) { toast(`At most ${MAX_PENDING} files go with one message.`, true); return; }
    const item = { key: Math.random(), name: p.name, kind: 'image', busy: true };
    S.pending.push(item);
    drawAttachRow();
    try {
      const url = await shrinkPicture(`data:${p.mime};base64,${p.data}`, 'image/jpeg');
      const att = await api('POST', '/api/attachments', { name: p.name, data: url.slice(url.indexOf(',') + 1) });
      Object.assign(item, att, { busy: false, preview: url });
    } catch (e) {
      S.pending = S.pending.filter(x => x !== item);
      toast(`${p.name}: ${e.message}`, true);
    }
    drawAttachRow();
  }
  const left = scan.pages - scan.shown, missed = scan.missed;
  toast(`${name} is a scan: ${scan.pictures.length} page${scan.pictures.length === 1 ? '' : 's'} attached as pictures` +
    (left > 0 ? `, the first ${scan.shown} of ${scan.pages} (attach the rest in another message)` : '') +
    (missed ? `; ${missed} couldn't be taken out (snip and paste ${missed === 1 ? 'it' : 'them'} instead)` : '') + '.');
}

function removePending(item) {
  S.pending = S.pending.filter(x => x !== item);
  if (item.id) api('DELETE', `/api/attachments/${item.id}`).catch(() => {});
  drawAttachRow();
}

function drawAttachRow() {
  const row = $('#attachRow');
  if (!row) return;
  row.hidden = !S.pending.length;
  const chips = S.pending.map(a => el('span', { class: 'chip' + (a.busy ? ' busy' : ''), title: a.name },
    a.preview ? el('img', { src: a.preview, alt: '' }) : a.kind === 'image' ? null : el('span', { 'aria-hidden': 'true' }, '📄'),
    el('span', { class: 'name' }, a.name),
    el('span', { class: 'muted' }, a.busy ? (a.kind === 'image' ? 'Adding…' : 'Reading…') : attachmentMeta(a)),
    el('button', { type: 'button', title: 'Remove', 'aria-label': 'Remove ' + a.name, onclick: () => removePending(a) }, '✕')));
  const m = currentModel();
  if (S.pending.some(a => a.kind === 'image') && m && m.vision === false)
    chips.push(el('div', { class: 'attachwarn' }, `${m.id} can't read pictures. Pick a model marked "reads pictures", or remove the picture.`));
  const chars = S.pending.reduce((n, a) => n + (a.chars || 0), 0);
  if (chars > 60000) chips.push(el('div', { class: 'attachwarn' },
    'The model gets the first 60,000 characters of each document (about 15,000 tokens). Many models read less at once; ask about one part at a time if answers miss things.'));
  row.replaceChildren(...chips);
}

async function takeScreenshot() {
  if (!(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia)) {
    toast('Screenshots need a secure connection, which this page doesn’t have here. Snip with Windows+Shift+S, then paste with Ctrl+V.', true);
    return;
  }
  let stream;
  try { stream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false }); }
  catch (e) { if (e.name !== 'NotAllowedError') toast("Couldn't take a screenshot: " + e.message, true); return; }
  try {
    const video = document.createElement('video');
    video.muted = true;
    video.srcObject = stream;
    await video.play();
    await new Promise(r => setTimeout(r, 300));       // let a full frame arrive
    const cv = document.createElement('canvas');
    cv.width = video.videoWidth; cv.height = video.videoHeight;
    cv.getContext('2d').drawImage(video, 0, 0);
    const blob = await new Promise(r => cv.toBlob(r, 'image/png'));
    const stamp = new Date().toTimeString().slice(0, 8).replace(/:/g, '-');
    await addFiles([new File([blob], `Screenshot ${stamp}.png`, { type: 'image/png' })]);
  } catch (e) {
    toast("Couldn't take a screenshot: " + e.message, true);
  } finally {
    stream.getTracks().forEach(t => t.stop());
  }
  $('#input').focus();
}

function attachmentsEl(list) {
  if (!list || !list.length) return null;
  return el('div', { class: 'atts' }, list.map(a => a.kind === 'image'
    ? el('a', { href: a.id ? `/api/attachments/${a.id}` : '#', target: '_blank', rel: 'noopener', title: a.name },
        el('img', { src: a.preview || `/api/attachments/${a.id}`, alt: a.name, loading: 'lazy' }))
    : el('a', { class: 'doc', href: `/api/attachments/${a.id}`, title: 'Download ' + a.name },
        el('span', { 'aria-hidden': 'true' }, '📄'), a.name, el('span', { class: 'muted' }, attachmentMeta(a)))));
}

function setStatus(text, bad = false) {
  const s = $('#status');
  s.replaceChildren(bad ? el('span', { class: 'bad' }, text) : text);
}

/* System prompt panel: with Hearthvault's own instructions off, show where the chat's prompt goes and hide the
   all-chats prompt (it isn't sent). */
function showPlainOptions(plain) {
  $('#sysPlainNote').hidden = !plain;
  // the model's own page, where its makers say how it must be asked (Ollama's library; other backends: the library)
  const c = S.chat || S.draft, b = c && backendById(c.backend_id);
  const name = c && c.model && b && b.kind === 'ollama' ? c.model.split(':')[0] : '';
  $('#sysModelPage').href = !name || !/^[\w.\-\/]+$/.test(name) ? 'https://ollama.com/library'
    : name.includes('/') ? `https://ollama.com/${name}` : `https://ollama.com/library/${name}`;   // user/model: no /library
  $('#sysGlobalRow').hidden = $('#sysGlobalText').hidden = plain;
  $('label[for="sysText"]').textContent = plain ? "This chat's prompt (sent exactly as written)"
    : 'System prompt for this chat (sent after the one for all chats)';
}

async function patchChat(fields) {
  if (S.chat) {
    const r = await api('PATCH', `/api/chats/${S.chat.id}`, fields);
    Object.assign(S.chat, r);
    const item = S.chats.find(x => x.id === S.chat.id);
    if (item) Object.assign(item, { title: r.title, pinned: r.pinned, model: r.model, backend_id: r.backend_id });
    drawChatList();
  } else Object.assign(S.draft, fields);
  drawChatHeader();
}

async function setModel(id) {
  await patchChat({ model: id });
  $('#modelInp').value = id;      // also when the app picks the only model for you
  showModelInfo();
}

/* ---- web tool cards ---- */

const TOOL_STATE = {
  pending: 'Nothing is sent until you choose.',
  working: null,
  denied: 'Declined. Nothing was sent.',
  timeout: 'Not answered in time. Nothing was sent.',
};

function toolCard(t, approvalId, auto) {
  if (t.name === 'save_memory') return memoryCard(t, approvalId);
  const isSearch = t.name === 'web_search';
  const what = isSearch
    ? el('div', { class: 'what' }, el('b', {}, 'Search the web for '), /["“”]/.test(t.query || '') ? t.query : `“${t.query || ''}”`)
    : el('div', { class: 'what' }, el('b', {}, 'Read this page: '),
        el('a', { href: t.url, target: '_blank', rel: 'noopener noreferrer' }, t.url || ''));
  const card = el('div', { class: 'tool ' + (approvalId && !auto ? 'pending' : t.status), 'data-approval': approvalId || null }, what);
  if (approvalId && auto) fillToolState(card, t, true);
  else if (approvalId) {
    const allow = el('button', { type: 'button', class: 'primary', onclick: () => decide(card, approvalId, true) }, 'Allow');
    const deny = el('button', { type: 'button', onclick: () => decide(card, approvalId, false) }, 'Deny');
    const never = !isSearch && t.domain ? el('button', {
      type: 'button', class: 'danger', title: `Don't read this page, and never use ${t.domain} again (change this in Settings, Do-not-use sites)`,
      onclick: () => decide(card, approvalId, false, false, true),
    }, `Never use ${t.domain}`) : null;
    const always = !isSearch && t.domain ? el('button', {
      type: 'button', title: `Read pages from ${t.domain} without asking from now on (change this in Settings, Trusted sites)`,
      onclick: () => decide(card, approvalId, true, true),
    }, `Always allow ${t.domain}`) : null;
    card.append(el('div', { class: 'row' }, allow, always, deny, never, el('span', { class: 'muted' }, TOOL_STATE.pending)));
    setTimeout(() => allow.focus(), 50);
  } else fillToolState(card, t);
  return card;
}

const MEM_SCOPES = { household: 'The household', machine: 'One computer', person: 'One person' };

function memoryCard(t, approvalId) {
  const m = t.memory || {};
  const card = el('div', { class: 'tool memory ' + (approvalId ? 'pending' : t.status), 'data-approval': approvalId || null });
  if (!approvalId) { fillToolState(card, t); return card; }
  const text = el('textarea', { rows: 2, maxlength: 1000, 'aria-label': 'Memory' });
  text.value = m.text || '';
  const scope = el('select', { 'aria-label': 'About' }, Object.entries(MEM_SCOPES).map(([k, v]) => el('option', { value: k }, v)));
  scope.value = m.scope || 'household';
  const about = el('input', { 'aria-label': 'Name', placeholder: 'name', spellcheck: 'false', size: 16 });
  about.value = m.about || '';
  const showAbout = () => { about.hidden = scope.value === 'household'; about.placeholder = scope.value === 'machine' ? "computer's name" : "person's name"; };
  scope.addEventListener('change', showAbout); showAbout();
  const always = el('input', { type: 'checkbox' });
  always.checked = !!m.always;
  const edits = () => ({ text: text.value.trim(), scope: scope.value, about: about.value.trim(), always: always.checked ? 1 : 0 });
  const save = el('button', { type: 'button', class: 'primary', onclick: () => decide(card, approvalId, true, false, false, edits()) }, 'Save memory');
  const skip = el('button', { type: 'button', onclick: () => decide(card, approvalId, false) }, 'Skip');
  card.append(...[el('div', { class: 'what' }, el('b', {}, 'Save this to the household memory?'), text,
    el('div', { class: 'memopts' }, el('label', { class: 'inline' }, 'About ', scope), about,
      el('label', { class: 'check' }, always, ' Always use it'))),
  t.from_web ? el('div', { class: 'warn' }, 'This reply read web pages: make sure this comes from you, not from a page.') : null,
  el('div', { class: 'row' }, save, skip, el('span', { class: 'muted' }, 'Nothing is saved until you choose. You can edit it first.'))]
    .filter(Boolean));     // (append would write a skipped part out as the word "null")
  setTimeout(() => text.focus(), 50);
  return card;
}

function memoryScopeText(m, machine) {
  if (m.scope === 'machine') return `Computer: ${m.about}` + (machine && m.about.toLowerCase() === machine.toLowerCase() ? ' (this one)' : '');
  if (m.scope === 'person') return `Person: ${m.about}`;
  return 'Household';
}

function fillToolState(card, t, working) {
  if (t.name === 'save_memory') {
    const m = t.memory || {};
    card.className = 'tool memory ' + t.status;
    const label = { done: 'Saved to memory:', denied: 'Not saved:', timeout: 'Not saved (no answer in time):', error: 'Not saved:' }[t.status] || 'Memory:';
    card.replaceChildren(...[el('div', { class: 'what' }, el('b', {}, label + ' '), m.text || '',
      m.scope && m.scope !== 'household' ? el('span', { class: 'scopetag' }, ' ' + memoryScopeText(m)) : null),
      t.error ? el('div', { class: 'state' }, t.error) : null,
      t.status === 'done' ? el('div', { class: 'state' }, el('a', { href: '#/memories' }, 'See all memories')) : null].filter(Boolean));
    return;
  }
  card.querySelectorAll('.row, .state, details').forEach(n => n.remove());
  card.className = 'tool ' + (working ? 'working' : t.status);
  const isSearch = t.name === 'web_search';
  let text;
  const trustedNote = t.auto ? `Trusted site ${t.auto}, read without asking. ` : '';
  if (working) text = isSearch ? 'Allowed. Searching…' : (t.auto ? `Trusted site ${t.auto}: reading without asking…` : 'Allowed. Reading the page…');
  else if (t.status === 'blocked') text = `Skipped: ${t.blocked} is on your do-not-use list. Nothing was sent.`;
  else if (t.repeat && t.status === 'done') text = 'Already read above, so it was not read again.';
  else if (t.repeat) text = 'Already tried above: ' + (t.error || "it didn't work") + ' Not tried again.';
  else if (t.status === 'done') text = isSearch ? `Found ${t.summary || 'results'}.` : `${trustedNote}Read ${t.summary || 'the page'}${t.title && t.title !== t.url ? ': ' + t.title : ''}.`;
  else if (t.status === 'error') text = trustedNote + "Didn't work: " + (t.error || 'unknown problem') +
    (t.auto_blocked ? ` ${t.auto_blocked} was added to your do-not-use list, so it won't be tried again (change this in Settings).` : '');
  else text = TOOL_STATE[t.status] || t.status;
  card.append(el('div', { class: 'state' }, text));
  if (!working && isSearch && t.results && t.results.length) {
    card.append(el('details', {}, el('summary', {}, 'Results'), el('ol', {}, t.results.map(r =>
      el('li', {}, el('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer' }, r.title || r.url))))));
  }
}

async function decide(card, approvalId, allow, trustSite = false, blockSite = false, memory = null) {
  card.querySelectorAll('button').forEach(b => { b.disabled = true; });
  try {
    const r = await api('POST', `/api/approvals/${approvalId}`, { allow, trust_site: trustSite, block_site: blockSite, ...(memory ? { memory } : {}) });
    if (r.trusted) toast(`${r.trusted} is now a trusted site: its pages are read without asking. Change this in Settings.`);
    if (r.blocked) toast(`${r.blocked} is on your do-not-use list now. Change this in Settings.`);
    if (r.warning) toast(r.warning, true);
  } catch (e) { toast(e.message, true); card.querySelectorAll('button').forEach(b => { b.disabled = false; }); }
}

function parseTools(m) {
  if (Array.isArray(m.tools)) return m.tools;
  try { return m.tools ? JSON.parse(m.tools) : []; } catch (e) { return []; }
}

function messageEl(m) {
  const mine = m.role === 'user';
  const who = el('div', { class: 'who' }, el('b', {}, mine ? 'You' : (m.model || 'Assistant')), ' · ', when(m.created));
  const body = el('div', { class: 'body' });
  if (m.thinking) body.append(el('details', { class: 'thinking' }, el('summary', {}, 'Thinking'), el('div', { class: 'md', html: md(m.thinking) })));
  const tools = parseTools(m);
  if (tools.length) body.append(el('div', { class: 'tools' }, tools.map(t => toolCard(t))));
  const atts = attachmentsEl(m.attachments);
  if (atts) body.append(atts);
  if (m.content || !atts) body.append(el('div', { class: 'md', html: md(m.content) }));
  let used = [];
  try { used = Array.isArray(m.memories) ? m.memories : (m.memories ? JSON.parse(m.memories) : []); } catch (e) { used = []; }
  if (used.length) body.append(el('details', { class: 'used' }, el('summary', {}, `Used ${used.length} memor${used.length === 1 ? 'y' : 'ies'}`),
    el('ul', {}, used.map(u => el('li', {}, u.text, ' ', el('span', { class: 'scopetag' }, memoryScopeText(u)))))));
  if (m.status === 'stopped') body.append(el('div', { class: 'stopped' }, 'Stopped before the end.'));
  if (m.status === 'error') body.append(el('div', { class: 'error' }, m.error || 'Something went wrong.'));
  const foot = el('div', { class: 'foot' });
  if (!mine && m.status !== 'error') {
    const bits = [];
    if (m.completion_tokens) bits.push(`${m.completion_tokens}${m.tokens_estimated ? '~' : ''} tokens`);
    if (m.tokens_per_sec) bits.push(`${m.tokens_per_sec} tokens/s`);
    if (m.duration_ms) bits.push(`${(m.duration_ms / 1000).toFixed(1)} s`);
    if (m.first_token_ms) bits.push(`first word after ${(m.first_token_ms / 1000).toFixed(1)} s`);
    foot.append(bits.join(' · '));
    if (m.gpu_percent !== null && m.gpu_percent !== undefined)
      foot.append(el('span', { class: m.gpu_percent < 100 ? 'cpu' : null, title: 'Share of the model in graphics memory, as ollama ps shows it' },
        m.gpu_percent >= 100 ? 'on GPU' : m.gpu_percent <= 0 ? 'on CPU only (slow)' : `${m.gpu_percent}% GPU, rest on CPU`));
  }
  foot.append(el('button', { type: 'button', 'data-copymsg': m.id, title: 'Copy the text' }, 'Copy'));
  if (mine && m.content) foot.append(el('button', { type: 'button', title: 'Save something from this message to the household memory (you can edit it first)',
    onclick: () => { S.memPrefill = m.content; location.hash = '#/memories'; } }, 'Remember…'));
  if (!mine && m.id && /^\*(Questions about Hearthvault itself|This answer may get Hearthvault's own)/.test(m.content || '')) {
    const msgs = (S.chat && S.chat.messages) || [];
    const q = msgs.slice(0, msgs.findIndex(x => x.id === m.id)).reverse().find(x => x.role === 'user');
    if (q) foot.append(helpSearchButton(q.content));     // stays under the answer, to click once it's done
  }
  if (!mine && m.content && m.id) foot.append(el('button', { type: 'button', 'data-useprompt': m.id,
    title: "Put this answer (or the first block of text in a box within it) into this chat's own system prompt, for you to review and save" }, "Use as this chat's prompt"));
  return el('div', { class: `msg ${m.role}`, id: m.id ? 'm' + m.id : null }, who, body, foot);
}

function drawMessages() {
  const box = $('#messages');
  box.replaceChildren();
  const msgs = S.chat ? S.chat.messages : [];
  if (!msgs.length) {
    const b = backendById(current().backend_id);
    box.append(el('div', { class: 'welcome' },
      el('h2', {}, 'What would you like to ask?'),
      el('p', { class: 'muted' }, b ? `Answers come from ${b.name}. ${WHERE[b.where][1]}.` : 'Pick a backend and a model above.')));
    return;
  }
  const mark = S.chat.fresh_from || 0;
  const earlier = msgs.filter(m => m.id && m.id <= mark), later = msgs.filter(m => !m.id || m.id > mark);
  if (earlier.length) {
    const cid = S.chat.id;
    const undo = el('button', { type: 'button', class: 'small', title: 'Send these messages to the model again',
      onclick: async e => { e.preventDefault(); await freshStart(false); } }, 'Include them again');
    const del = el('button', { type: 'button', class: 'small danger', title: 'Delete these messages for good (export them first if you want to keep them)',
      onclick: e => { e.preventDefault(); confirmClick(e.currentTarget, 'Delete them', async () => {
        try {
          const r = await api('POST', `/api/chats/${cid}/delete-earlier`);
          toast(`${r.deleted} earlier message${r.deleted === 1 ? '' : 's'} deleted.`);
          S.chat = r; drawChatHeader(); drawMessages();
        } catch (err) { toast(err.message, true); }
      }); } }, 'Delete them');
    box.append(el('details', { class: 'earlier' },
      el('summary', { title: 'Click to show or hide them' }, `Earlier messages (${earlier.length}): not sent to the model`, undo, del),
      ...earlier.map(messageEl)));
    box.append(el('div', { class: 'freshline' }, 'Fresh start'));
    if (!later.length) {
      box.append(el('p', { class: 'muted' }, 'Ask your next question: the model starts from here, with only the system prompts.'));
      return;
    }
  }
  for (const m of later) box.append(messageEl(m));
  const last = msgs[msgs.length - 1];
  if (last.role === 'assistant' || last.role === 'user') {
    const again = el('button', { type: 'button', onclick: () => send(true) }, last.role === 'user' ? 'Answer this' : 'Regenerate');
    (box.lastElementChild.querySelector('.foot') || box.lastElementChild).append(again);
  }
  box.scrollTop = box.scrollHeight;
}

async function freshStart(on = true) {
  if (!S.chat) return;
  try {
    S.chat = await api('POST', `/api/chats/${S.chat.id}/fresh`, { on });
    drawChatHeader(); drawMessages();
    toast(on ? 'Fresh start: your next question is answered without the messages above.' : 'The earlier messages are sent to the model again.');
    $('#input').focus();
  } catch (e) { toast(e.message, true); }
}

function nearBottom(box) { return box.scrollHeight - box.scrollTop - box.clientHeight < 80; }

async function ensureChat() {
  if (S.chat) return S.chat;
  const d = S.draft;
  const c = await api('POST', '/api/chats', { backend_id: d.backend_id, model: d.model, system_prompt: d.system_prompt, web: d.web, think: d.think, use_global: d.use_global, app_prompts: d.app_prompts, prompt_place: d.prompt_place });
  c.messages = [];
  S.chat = c;
  S.chats.unshift({ id: c.id, title: c.title, pinned: 0, updated: c.updated, model: c.model, backend_id: c.backend_id, message_count: 0 });
  history.replaceState(null, '', `#/chat/${c.id}`);
  drawChatHeader();
  return c;
}

async function send(regenerate = false) {
  if (S.streaming) return;
  const input = $('#input');
  const text = input.value.trim();
  const files = regenerate ? [] : S.pending.slice();
  if (files.some(a => a.busy)) { toast('Wait a moment: an attachment is still being added.'); return; }
  if (!regenerate && !text && !files.length) return;
  const c = current();
  if (!backendById(c.backend_id)) { toast('Pick a backend first.', true); $('#backendInp').focus(); return; }
  if (!c.model) { toast('Pick a model first.', true); $('#modelInp').focus(); return; }
  let chat;
  try { chat = await ensureChat(); } catch (e) { toast(e.message, true); return; }

  const box = $('#messages');
  if (!chat.messages.length) box.replaceChildren();
  if (regenerate) {
    while (chat.messages.length && chat.messages[chat.messages.length - 1].role === 'assistant') {
      const gone = chat.messages.pop();
      const node = document.getElementById('m' + gone.id); if (node) node.remove();
    }
    box.querySelectorAll('.foot button:not([data-copymsg])').forEach(b => b.remove());
  } else {
    input.value = ''; autosize();
    S.pending = []; drawAttachRow();
    box.querySelectorAll('.foot button:not([data-copymsg])').forEach(b => b.remove());
    box.append(messageEl({ role: 'user', content: text, created: new Date().toISOString(), attachments: files }));
  }
  const thinkBox = el('div', { class: 'md' });
  const think = el('details', { class: 'thinking', open: true, hidden: true }, el('summary', {}, 'Thinking…'), thinkBox);
  const textBox = el('div', { class: 'md typing' });
  const toolsBox = el('div', { class: 'tools', hidden: true });
  const live = el('div', { class: 'msg assistant' },
    el('div', { class: 'who' }, el('b', {}, chat.model), ' · ', when(new Date().toISOString())),
    el('div', { class: 'body' }, think, toolsBox, textBox));
  box.append(live);
  box.scrollTop = box.scrollHeight;

  const ctrl = new AbortController();
  S.streaming = ctrl;
  setSending(true);
  let thinking = '', answer = '', drawPending = false, failed = null;
  const redraw = () => {
    if (drawPending) return;
    drawPending = true;
    requestAnimationFrame(() => {
      drawPending = false;
      const stick = nearBottom(box);
      if (thinking) { think.hidden = false; thinkBox.innerHTML = md(thinking); }
      textBox.innerHTML = md(answer);
      if (answer && think.open && thinking) { think.open = false; think.querySelector('summary').textContent = 'Thinking'; }
      if (stick) box.scrollTop = box.scrollHeight;
    });
  };
  try {
    const r = await fetch(`/api/chats/${chat.id}/send`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(regenerate ? { regenerate: true } : { content: text, attachments: files.map(a => a.id) }), signal: ctrl.signal,
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      if (files.length && !S.pending.length) { S.pending = files; drawAttachRow(); }   // not sent: keep them for another try
      if (!regenerate && !input.value) { input.value = text; autosize(); }
      throw new Error(d.error || `${r.status} ${r.statusText}`);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, nl); buf = buf.slice(nl + 1);
        if (!line.trim()) continue;
        const ev = JSON.parse(line);
        if (ev.type === 'start' && ev.chat) {
          if (ev.chat.title !== chat.title) { chat.title = ev.chat.title; drawChatHeader(); }
        } else if (ev.type === 'thinking') { thinking += ev.text; redraw(); }
        else if (ev.type === 'text') { answer += ev.text; redraw(); }
        else if (ev.type === 'tool_request') {
          if (answer && !answer.endsWith('\n\n')) answer += '\n\n';
          toolsBox.hidden = false;
          toolsBox.append(toolCard(ev.tool, ev.approval_id, ev.auto));
          box.scrollTop = box.scrollHeight;
        } else if (ev.type === 'tool_status') {
          const card = toolsBox.querySelector(`[data-approval="${ev.approval_id}"]`);
          if (card) fillToolState(card, ev.tool || {}, ev.status === 'working');
        } else if (ev.type === 'tool_note') {
          toolsBox.hidden = false;
          toolsBox.append(toolCard(ev.tool));
        } else if (ev.type === 'note') {
          toolsBox.hidden = false;
          const note = el('div', { class: 'note' }, ev.text);
          if (ev.help_search) note.append(' ', helpSearchButton(ev.help_search));
          toolsBox.append(note);
        }
      }
    }
  } catch (e) {
    if (e.name !== 'AbortError') failed = e.message;
  }
  S.streaming = null;
  setSending(false);
  textBox.classList.remove('typing');
  if (failed && !answer) { live.querySelector('.body').append(el('div', { class: 'error' }, failed)); }
  await refreshChat(chat.id, !!failed);
}

// After a reply (or Stop), reload the chat from the server so ids, stats and titles match.
async function refreshChat(id, keepView) {
  for (let tries = 0; tries < 6; tries++) {
    let fresh;
    try { fresh = await api('GET', `/api/chats/${id}`); } catch (e) { return; }
    const last = fresh.messages[fresh.messages.length - 1];
    if ((last && last.role === 'assistant') || tries === 5) {
      if (!S.chat || S.chat.id !== id) return;   // the user opened another chat meanwhile
      S.chat = fresh;
      const item = S.chats.find(x => x.id === id);
      if (item) Object.assign(item, { title: fresh.title, updated: fresh.updated, message_count: fresh.messages.length });
      S.chats.sort((a, b) => (b.pinned - a.pinned) || String(b.updated).localeCompare(String(a.updated)));
      drawChatHeader(); drawChatList();
      if (!(keepView && last && last.role !== 'assistant')) drawMessages();
      return;
    }
    await new Promise(r => setTimeout(r, 400));
  }
}

function setSending(on) {
  const b = $('#sendBtn');
  b.textContent = on ? 'Stop' : 'Send';
  b.classList.toggle('stop', on);
  b.classList.toggle('primary', !on);
}

function autosize() {
  const t = $('#input');
  t.style.height = 'auto';
  t.style.height = Math.min(t.scrollHeight + 2, window.innerHeight * 0.4) + 'px';
}

function startRename() {
  if (!S.chat) return;
  const h = $('#chatTitle');
  const inp = el('input', { class: 'titleedit', value: S.chat.title, 'aria-label': 'Chat title' });
  h.hidden = true;
  h.after(inp);
  inp.focus(); inp.select();
  let done = false;
  const finish = async save => {
    if (done) return; done = true;
    inp.remove(); h.hidden = false;
    if (save && inp.value.trim() && inp.value.trim() !== S.chat.title) {
      try { await patchChat({ title: inp.value.trim() }); } catch (e) { toast(e.message, true); }
    }
  };
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') finish(true); if (e.key === 'Escape') finish(false); });
  inp.addEventListener('blur', () => finish(true));
}

/* ============================================================================ search view */

async function openSearch(q) {
  showView('searchView');
  $('#searchInp').value = q || '';
  $('#searchInp').focus();
  const out = $('#searchResults');
  if (!q) { out.replaceChildren(el('p', { class: 'muted' }, 'Finds messages containing all of the words you type.')); return; }
  let res;
  try { res = await api('GET', '/api/search?q=' + encodeURIComponent(q)); } catch (e) { toast(e.message, true); return; }
  const words = q.split(/\s+/).filter(Boolean).map(w => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const re = new RegExp('(' + words.join('|') + ')', 'gi');
  const hl = s => esc(s).replace(re, '<mark>$1</mark>');
  out.replaceChildren(makeTable({
    rows: res.results, placeholder: 'Filter these results', empty: 'No messages contain all of those words.',
    sortKey: 'created', sortDir: -1,
    onRowClick: r => { location.hash = `#/chat/${r.chat_id}/m${r.id}`; },
    columns: [
      { key: 'created', label: 'When', nowrap: true, render: r => when(r.created) },
      { key: 'chat_title', label: 'Chat' },
      { key: 'role', label: 'Who', value: r => r.role === 'user' ? 'You' : (r.model || 'Assistant') },
      { key: 'snippet', label: 'Text', html: true, render: r => hl(r.snippet) },
    ],
  }));
}

/* ============================================================================ settings view */

let editingBackend = null;

async function openSettings(section) {
  showView('settingsView');
  await loadState();
  if (S.remote) { location.hash = '#/new'; return; }
  drawHub();
  drawLink();
  restoreSections();
  drawBackendTable();
  setCount('backends', S.backends.length);
  drawModels();
  $('#presetButtons').replaceChildren(...S.presets.map(p => el('button', { type: 'button', class: 'small', onclick: () => fillBackendForm(null, p) }, p.name)));
  fillBackendForm(null);
  // defaults
  $('#dBackendList').replaceChildren(...S.backends.map(b => el('option', { value: b.name })));
  const db = backendById(S.settings.default_backend_id);
  $('#dBackend').value = db ? db.name : '';
  $('#dModel').value = S.settings.default_model || '';
  $('#gSystem').value = S.settings.global_system_prompt || '';
  $('#dTheme').value = S.settings.theme || 'auto';
  $('#dWeb').value = S.settings.default_web === '1' ? '1' : '0';
  $('#dCopy').value = S.settings.new_chat_copies === '0' ? '0' : '1';
  $('#dThink').value = S.settings.default_think === 'off' ? 'off' : '';
  $('#dMem').value = S.settings.default_memory === '0' ? '0' : '1';
  fillDefaultModels();
  await loadWeb();
  $('#wProvider').value = S.web.provider;
  $('#wUrl').value = S.web.searxng_url || '';
  drawWebSettings();
  drawSites('trusted');
  drawSites('blocked');
  drawRequests();
  if (section) {
    const d = document.getElementById('sec-' + section);
    if (d) { d.open = true; saveSections(); d.scrollIntoView({ block: 'start' }); }
  }
  $('#dataFile').textContent = S.dataFile;
}

async function fillDefaultModels() {
  const b = S.backends.find(x => x.name === $('#dBackend').value);
  const models = b ? await loadModels(b.id) : [];
  $('#dModelList').replaceChildren(...models.map(m => el('option', { value: m.id })));
}

const testResults = {};
function drawBackendTable() {
  $('#backendTable').replaceChildren(makeTable({
    rows: S.backends, placeholder: 'Filter backends', empty: 'No backends yet. Add one below.', sortKey: 'name',
    columns: [
      { key: 'name', label: 'Name' },
      { key: 'base_url', label: 'Address', render: r => el('code', {}, r.base_url) },
      { key: 'kind', label: 'Type', value: r => r.kind === 'ollama' ? 'Ollama' : 'OpenAI-compatible' },
      { key: 'where', label: 'Where', render: r => el('span', { class: 'badge ' + r.where, title: WHERE[r.where][1] }, WHERE[r.where][0]), value: r => WHERE[r.where][0] },
      { key: 'has_key', label: 'API key', value: r => r.has_key ? 'Saved' : 'None' },
      { key: 'test', label: 'Status', value: r => testResults[r.id] || '' },
      { key: 'actions', label: '', sortable: false, value: () => '', render: r => el('span', { class: 'row', style: 'margin:0;flex-wrap:nowrap' },
          el('button', { type: 'button', class: 'small', onclick: () => testBackend(r) }, 'Test'),
          el('button', { type: 'button', class: 'small', onclick: () => fillBackendForm(r) }, 'Edit'),
          el('button', { type: 'button', class: 'small danger', onclick: e => confirmClick(e.target, 'Delete', () => deleteBackend(r)) }, 'Delete')) },
    ],
  }));
}

async function testBackend(b) {
  testResults[b.id] = 'Testing…'; drawBackendTable();
  const models = await loadModels(b.id, true);
  testResults[b.id] = S.modelErr[b.id] ? 'Problem: ' + S.modelErr[b.id] : `OK, ${models.length} ${models.length === 1 ? 'model' : 'models'}`;
  drawBackendTable();
}

async function deleteBackend(b) {
  try { const r = await api('DELETE', `/api/backends/${b.id}`); S.backends = r.backends; drawBackendTable(); toast(`Removed ${b.name}.`); }
  catch (e) { toast(e.message, true); }
}

function fillBackendForm(b, preset) {
  editingBackend = b ? b.id : null;
  const src = b || preset || { name: '', base_url: '', kind: 'ollama' };
  $('#backendFormTitle').textContent = b ? `Edit ${b.name}` : 'Add a backend';
  $('#bName').value = src.name; $('#bUrl').value = src.base_url; $('#bKind').value = src.kind;
  $('#bKey').value = ''; $('#bKey').placeholder = b && b.has_key ? '(saved; leave blank to keep it)' : '';
  $('#bClear').checked = false; $('#bClearWrap').hidden = !(b && b.has_key);
  if (b || preset) $('#bName').focus();
}

/* ---- web search settings ---- */

async function loadWeb() {
  try { S.web = await api('GET', '/api/websearch'); } catch (e) { toast(e.message, true); }
  return S.web;
}

let webPoll = null;
function drawWebSettings() {
  const w = S.web, m = w.managed, provider = $('#wProvider').value;
  $('#wManaged').hidden = provider !== 'searxng';
  $('#wUrlBox').hidden = provider !== 'searxng_url';
  const labels = {
    not_installed: ['Not set up yet.', ''], installing: ['Setting up… you can keep using chats meanwhile.', ''],
    starting: ['Starting…', ''], running: ['Running on this PC.', 'state-running'], stopped: ['Set up, not running. It starts by itself when a chat searches.', ''],
  };
  const [text, cls] = labels[m.state] || [m.state, ''];
  $('#wState').replaceChildren(el('span', { class: m.error ? 'state-bad' : cls }, m.error ? 'Problem: ' + m.error : text),
    ...(m.installed && m.installed.installed ? [el('span', { class: 'muted' }, ` (installed ${when(m.installed.installed)})`)] : []));
  const btn = (label, path, cls, confirm) => el('button', {
    type: 'button', class: cls || null,
    onclick: e => confirm ? confirmClick(e.target, label, () => webAction(path)) : webAction(path),
  }, label);
  const busy = m.state === 'installing' || m.state === 'starting';
  const buttons = [];
  if (!m.python_ok) buttons.push(el('span', { class: 'state-bad' }, `Needs Python 3.10 or newer (this PC has ${m.python}). Run the Hearthvault installer again to get it.`));
  else if (busy) buttons.push(el('span', { class: 'muted' }, 'Working…'));
  else if (m.state === 'not_installed') buttons.push(btn('Set up private search', 'setup', 'primary'));
  else {
    if (m.state === 'running') buttons.push(btn('Stop', 'stop')); else buttons.push(btn('Start', 'start', 'primary'));
    buttons.push(btn('Update to the newest version', 'setup'));
    buttons.push(btn('Remove', 'remove', 'danger', true));
  }
  $('#wButtons').replaceChildren(...buttons);
  $('#wSteps').hidden = !m.steps.length;
  $('#wSteps').textContent = m.steps.join('\n');
  clearTimeout(webPoll);
  if (busy && !$('#settingsView').hidden) webPoll = setTimeout(async () => { await loadWeb(); drawWebSettings(); if (!S.web.managed.state.match(/ing$/)) drawRequests(); }, 1500);
}

async function webAction(path) {
  try { const r = await api('POST', `/api/websearch/${path}`); S.web.managed = r.managed; }
  catch (e) { toast(e.message, true); }
  drawWebSettings();
  if (path === 'remove') toast('Private search removed.');
}

/* ---- trusted and do-not-use site lists (same table, form and buttons) ---- */

const SITE_UI = {
  trusted: { table: '#trustedTable', form: '#trustedForm', input: '#tSite', add: '#tAdd', cancel: '#tCancel',
    empty: 'No trusted sites yet. Every page asks first.', filter: 'Filter trusted sites',
    added: 'Site added: its pages will be read without asking.', removed: d => `${d} removed: its pages will ask first again.` },
  blocked: { table: '#blockedTable', form: '#blockedForm', input: '#bSite', add: '#bAdd', cancel: '#bCancelSite',
    empty: 'No do-not-use sites yet.', filter: 'Filter do-not-use sites',
    added: 'Site added: it will not be used.', removed: d => `${d} removed: the model may use it again.` },
};
const editing = { trusted: null, blocked: null };

async function drawSites(kind) {
  const ui = SITE_UI[kind];
  let rows = [];
  try { rows = await api('GET', `/api/sites/${kind}`); } catch (e) { toast(e.message, true); }
  const columns = [
    { key: 'domain', label: 'Site (and its subdomains)', render: r => el('code', {}, r.domain), value: r => r.domain },
    { key: 'created', label: 'Added', nowrap: true, render: r => when(r.created) },
  ];
  if (kind === 'trusted') columns.push({ key: 'pages_read', label: 'Pages read', sort: r => r.pages_read });
  else columns.push({ key: 'reason', label: 'Why' });
  columns.push({ key: 'actions', label: '', sortable: false, value: () => '', render: r => el('span', { class: 'row', style: 'margin:0;flex-wrap:nowrap' },
    el('button', { type: 'button', class: 'small', onclick: () => {
      editing[kind] = r.id; $(ui.input).value = r.domain; $(ui.add).textContent = 'Save change'; $(ui.cancel).hidden = false; $(ui.input).focus();
    } }, 'Edit'),
    el('button', { type: 'button', class: 'small danger', onclick: e => confirmClick(e.target, 'Delete', async () => {
      try { await api('DELETE', `/api/sites/${kind}/${r.id}`); toast(ui.removed(r.domain)); drawSites(kind); }
      catch (err) { toast(err.message, true); }
    }) }, 'Delete')) });
  $(ui.table).replaceChildren(bulkTable({ rows, placeholder: ui.filter, empty: ui.empty, sortKey: 'domain', columns, limit: 15 }, {
    noun: 'site', deleteIds: async ids => { await api('POST', `/api/sites/${kind}/delete`, { ids }); drawSites(kind); },
  }));
  setCount(kind, rows.length);
}

function resetSiteForm(kind) {
  const ui = SITE_UI[kind];
  editing[kind] = null; $(ui.input).value = ''; $(ui.add).textContent = 'Add site'; $(ui.cancel).hidden = true;
}

function wireSiteForm(kind) {
  const ui = SITE_UI[kind];
  $(ui.form).addEventListener('submit', async e => {
    e.preventDefault();
    try {
      if (editing[kind]) await api('PUT', `/api/sites/${kind}/${editing[kind]}`, { domain: $(ui.input).value });
      else await api('POST', `/api/sites/${kind}`, { domain: $(ui.input).value });
      toast(editing[kind] ? 'Site updated.' : ui.added);
      resetSiteForm(kind); drawSites('trusted'); drawSites('blocked');     // a site moves between the lists
    } catch (err) { toast(err.message, true); }
  });
  $(ui.cancel).addEventListener('click', () => resetSiteForm(kind));
}

async function drawRequests() {
  let rows = [];
  try { rows = await api('GET', '/api/requests'); } catch (e) { toast(e.message, true); }
  const KIND = { search: 'Search', page: 'Read page', setup: 'Setup download', model: 'Model download', hub: 'Home hub' };
  setCount('requests', rows.length);
  $('#requestTable').replaceChildren(bulkTable({
    rows, placeholder: 'Filter requests', empty: 'Nothing has been sent yet.', sortKey: 'created', sortDir: -1, limit: 20,
    columns: [
      { key: 'created', label: 'When', nowrap: true, render: r => when(r.created) },
      { key: 'kind', label: 'What', value: r => KIND[r.kind] || r.kind },
      { key: 'target', label: 'Search words or address', render: r => r.kind === 'search' ? r.target : el('code', {}, r.target) },
      { key: 'provider', label: 'Sent to' },
      { key: 'status', label: 'Result', value: r => r.status === 'declined' ? 'Declined, not sent' : r.status === 'skipped' ? 'Skipped, not sent: ' + r.detail : [r.status === 'ok' ? 'OK' : r.status, r.detail].filter(Boolean).join(': ') },
      { key: 'chat_title', label: 'Chat', render: r => r.chat_id ? el('a', { href: `#/chat/${r.chat_id}`, class: 'ellip', title: r.chat_title || 'Deleted chat' }, r.chat_title || 'Deleted chat') : '' },
      { key: 'duration_ms', label: 'Time', nowrap: true, value: r => r.duration_ms ? (r.duration_ms / 1000).toFixed(1) + ' s' : '', sort: r => r.duration_ms },
    ],
  }, { noun: 'log entry', deleteIds: async ids => { await api('POST', '/api/requests/delete', { ids }); drawRequests(); } }));
}

/* ---- models (Ollama): list, download, delete ---- */

function modelBackend() {
  const olls = S.backends.filter(b => b.kind === 'ollama');
  return olls.find(b => b.name === $('#mBackend').value) || null;
}

function drawContextSetting() {
  const v = String(S.settings.ollama_context || 'auto');
  $('#ctxInp').value = /^\d+$/.test(v) ? v : 'Automatic';
}

async function saveContextSetting(e) {
  e.preventDefault();
  const raw = $('#ctxInp').value.trim().toLowerCase();
  const value = !raw || raw.startsWith('auto') ? 'auto'
    : /^\d+\s*k$/.test(raw) ? String(parseInt(raw, 10) * 1024) : raw.replace(/[^\d]/g, '');   // "16k" = 16384
  if (value !== 'auto' && !(Number(value) >= 2048 && Number(value) <= 262144))
    return toast('Pick Automatic or a number of tokens from 2048 to 262144, like 16384.', true);
  try {
    S.settings = await api('PUT', '/api/settings', { ollama_context: value });
    drawContextSetting();
    toast(value === 'auto' ? 'Context length: Automatic (what fits each model on this PC).' : `Context length: ${value} tokens for every model.`);
  } catch (err) { toast(err.message, true); }
}

async function drawModels() {
  drawContextSetting();
  const olls = S.backends.filter(b => b.kind === 'ollama');
  $('#mBackendList').replaceChildren(...olls.map(b => el('option', { value: b.name })));
  if (!modelBackend()) {
    const def = olls.find(b => b.id === Number(S.settings.default_backend_id)) || olls[0];
    $('#mBackend').value = def ? def.name : '';
  }
  const b = modelBackend();
  if (!b) {
    $('#modelTable').replaceChildren(el('p', { class: 'muted' }, 'Add an Ollama backend above to manage models here.'));
    setCount('models', 0);
    return;
  }
  delete S.models[b.id];
  const models = await loadModels(b.id, true);
  drawSuggestions(b, models);
  setCount('models', models.length);
  if (S.modelErr[b.id]) { $('#modelTable').replaceChildren(el('p', { class: 'state-bad' }, S.modelErr[b.id])); return; }
  $('#modelTable').replaceChildren(makeTable({
    rows: models, placeholder: 'Filter models', empty: 'No models yet. Download one below.', sortKey: 'id',
    columns: [
      { key: 'id', label: 'Model', render: r => el('code', {}, r.id), value: r => r.id },
      { key: 'params', label: 'Parameters', sort: r => parseFloat(r.params) || 0 },
      { key: 'quant', label: 'Quantization' },
      { key: 'size', label: 'Size', value: r => bytes(r.size), sort: r => r.size || 0 },
      { key: 'context_fit', label: 'Reads at once', value: r => r.context_fit ? `${Math.round(r.context_fit / 1024)}k tokens` : '',
        sort: r => r.context_fit || 0 },
      { key: 'modified', label: 'Downloaded', nowrap: true, value: r => r.modified ? when(r.modified) : '', sort: r => r.modified || '' },
      { key: 'actions', label: '', sortable: false, value: () => '', render: r => el('button', {
        type: 'button', class: 'small danger', onclick: e => confirmClick(e.target, 'Delete', async () => {
          try { await api('POST', `/api/backends/${b.id}/delete-model`, { model: r.id }); toast(`${r.id} deleted from ${b.name}.`); drawModels(); }
          catch (err) { toast(err.message, true); }
        }) }, 'Delete') },
    ],
  }));
  drawDownloads();
}

const FIT = { gpu: 'fits in graphics memory: fast', partly: 'partly on the processor: slower',
              too_big: 'too big for this PC', unknown: '' };
async function drawSuggestions(b, installed) {
  let r;
  try { r = await api('GET', `/api/backends/${b.id}/suggestions`); } catch (e) { return; }
  const have = new Set(installed.map(m => m.id));
  const hw = r.hardware, gib = n => `${Math.round(n / 2 ** 30)} GB`;   // how cards and RAM are sold
  const gpu = hw.gpus.length ? hw.gpus.map(g => `${g.name} (${gib(g.memory)} graphics memory)`).join(', ') : 'no graphics card found';
  const lim = r.limits || {};
  $('#mHardware').replaceChildren(...(r.local ? [
    el('b', {}, 'This PC: '), `${gpu}${hw.ram ? `, ${gib(hw.ram)} RAM` : ''}.`, el('br'),
    lim.gpu_gb
      ? `Runs fast (all on the graphics card): models with a download size up to about ${lim.gpu_gb} GB. `
      : 'No graphics card found: models run on the processor, slowly. Small ones (under about 3 GB) work best. ',
    lim.partly_gb > lim.gpu_gb ? `Up to about ${lim.partly_gb} GB runs too, partly on the processor (slower). ` : '',
    lim.site_filter ? el('span', {}, 'On ollama.com, set ', el('b', {}, 'Download size'), ` to "${lim.site_filter}".`) : '',
    el('br'), 'Click the box below for suggestions, best fits first (the biggest that fits is usually the best).',
  ] : [`${b.name} is on another computer, so its hardware can't be checked from here.`]));
  $('#mSuggest').replaceChildren(...r.models.map(m => el('option', {
    value: m.name,
    // some browsers show only the label, so it starts with the name
    label: [m.name, `${m.size_gb} GB`, m.use, r.local ? FIT[m.fit] : '', have.has(m.name) ? 'already downloaded' : ''].filter(Boolean).join(' · '),
  })));
}

let dlPoll = null;
const dlSeen = {};
async function drawDownloads() {
  let r;
  try { r = await api('GET', '/api/downloads'); } catch (e) { return; }
  const jobs = r.downloads.slice().reverse();
  $('#downloads').replaceChildren(...jobs.map(j => el('div', { class: 'dl' },
    el('code', {}, j.model),
    j.state === 'error' ? el('span', { class: 'bad' }, j.error) :
      el('progress', { max: 100, value: j.percent, title: `${j.percent}%` }),
    el('span', { class: 'muted' }, j.state === 'done' ? 'Downloaded' : j.state === 'error' ? 'Failed' :
      `${j.status}${j.total ? ` · ${bytes(j.completed)} of ${bytes(j.total)} (${j.percent}%)` : ''}`))));
  let finished = false;
  for (const j of jobs) {
    if (dlSeen[j.key] === 'downloading' && j.state !== 'downloading') {
      finished = true;
      if (j.state === 'done') toast(`${j.model} is downloaded and ready to use.`); else toast(j.error, true);
    }
    dlSeen[j.key] = j.state;
  }
  if (finished) { Object.keys(S.models).forEach(k => delete S.models[k]); drawModels(); drawRequests(); return; }
  clearTimeout(dlPoll);
  if (jobs.some(j => j.state === 'downloading') && !$('#settingsView').hidden) dlPoll = setTimeout(drawDownloads, 1000);
}

/* ============================================================================ updates */

// The page remembers which build it was loaded from. When the program behind it changes (the hub, or this
// PC, was updated and restarted), the page says to reload, because an old page can't talk to a new program.
function showUpdateState(p) {
  if (!S.build) S.build = p.build;
  const moved = S.build && p.build && p.build !== S.build;
  $('#reloadBanner').hidden = !moved;
  if (moved) $('#reloadText').textContent = `Hearthvault${S.remote ? ' on the hub' : ''} was updated to version ${p.version}. ` +
    'Reload this page to use it (your chats are saved).';
  $('#restartBanner').hidden = moved || !p.restart_needed;
  if (S.remote && p.restart_needed)
    $('#restartBanner').textContent = `Hearthvault on ${S.remote.hub} has been updated. It will use the new version once ` +
      'it is restarted on the hub PC. You can keep working.';
}

async function checkForUpdate() {
  try { showUpdateState(await api('GET', '/api/ping')); } catch (e) { /* not reachable right now: try later */ }
}

/* ============================================================================ home hub */

let hubPoll = null, hubDevicesShown = '';
async function drawHub(status, fromPoll = false) {
  let h = status;
  if (!h) { try { h = await api('GET', '/api/hub'); } catch (e) { return; } }
  $('#hubOn').checked = h.enabled;
  $('#hubPort').value = h.port;
  setCount('hub', h.running ? 'on' : 'off');
  $('#hubStatus').textContent = h.error ? h.error :
    h.running ? `On. ${h.devices.length} paired device${h.devices.length === 1 ? '' : 's'}. This PC is called ${h.hub_name}.` :
    'Off: only this PC can use Hearthvault.';
  $('#hubStatus').className = h.error ? 'state-bad' : h.running ? 'state-ok' : 'muted';
  if (h.running && h.discovery_error) $('#hubStatus').textContent += ' ' + h.discovery_error;
  $('#hubAddresses').replaceChildren(...(h.running ? [el('p', {}, 'On another computer on your home network, open one of these in the browser: ',
    ...h.addresses.flatMap((a, i) => [i ? ' or ' : '', el('code', {}, a)]))] : []));
  $('#hubCode').disabled = !h.running;
  const joins = h.joins || [];
  $('#hubJoins').replaceChildren(...(joins.length ? [el('div', { class: 'joins' },
    el('h3', {}, `Waiting to join (${joins.length})`),
    el('p', { class: 'muted' }, 'Approve only when the device shows the same number. Requests expire after an hour.'),
    ...joins.map(j => el('div', { class: 'join' },
      el('span', { class: 'num', title: 'The number the device shows' }, j.number),
      el('b', {}, j.name),
      el('span', { class: 'muted' }, `${j.kind === 'pc' ? 'Hearthvault on a PC' + (j.version ? ' (' + j.version + ')' : '') : 'Browser'}` +
        ` · from ${j.ip} · ${when(j.asked)}`),
      el('button', { type: 'button', class: 'primary', onclick: () => decideJoin(j, true) }, 'Approve'),
      el('button', { type: 'button', onclick: () => decideJoin(j, false) }, 'Deny'))))] : []));
  $('#hubCodeBox').replaceChildren(...(h.code ? [el('span', { class: 'code' }, h.code.code),
    el('span', { class: 'muted' }, ` Type this on the other device within ${Math.ceil(h.code.seconds / 60)} min. It works once.`)] : []));
  // The regular refresh leaves the device table alone unless the devices changed, so ticks and the filter stay put.
  const devicesNow = JSON.stringify(h.devices.map(d => [d.id, d.name, d.kind, d.version, d.last_ip]));
  if (!fromPoll || devicesNow !== hubDevicesShown) {
  hubDevicesShown = devicesNow;
  $('#hubDevices').replaceChildren(bulkTable({
    rows: h.devices, placeholder: 'Filter devices', sortKey: 'last_seen', sortDir: -1,
    empty: h.running ? 'No devices yet. Click Add a device, then open the address above on the other device.' : 'No devices.',
    columns: [
      { key: 'name', label: 'Device' },
      { key: 'kind', label: 'Kind', value: r => r.kind === 'pc' ? `Hearthvault on a PC${r.version ? ' (' + r.version + ')' : ''}` : 'Browser' },
      { key: 'last_ip', label: 'Last address' },
      { key: 'last_seen', label: 'Last used', nowrap: true, value: r => when(r.last_seen), sort: r => r.last_seen || '' },
      { key: 'created', label: 'Paired', nowrap: true, value: r => when(r.created), sort: r => r.created || '' },
    ],
  }, { noun: 'device', deleteIds: async ids => { drawHub(await api('POST', '/api/hub/devices/delete', { ids })); } }));
  }
  clearTimeout(hubPoll);
  // while the hub runs, keep the requests to join (and a device that just paired) up to date
  if (h.running && !$('#settingsView').hidden) hubPoll = setTimeout(() => drawHub(null, true), 4000);
}

async function decideJoin(j, approve) {
  try {
    const h = await api('POST', `/api/hub/joins/${j.id}`, { approve });
    toast(approve ? `${j.name} can now use this hub.` : `${j.name}'s request was denied.`);
    drawHub(h);
  } catch (e) { toast(e.message, true); drawHub(); }
}

function wireHub() {
  $('#hubSave').addEventListener('click', async () => {
    try {
      const h = await api('PUT', '/api/hub', { enabled: $('#hubOn').checked, port: Number($('#hubPort').value) });
      drawHub(h);
      toast(h.error ? h.error : h.running ? 'Home hub is on.' : 'Home hub is off: only this PC can use Hearthvault.', !!h.error);
    } catch (e) { toast(e.message, true); }
  });
  $('#hubCode').addEventListener('click', async () => {
    try { drawHub(await api('POST', '/api/hub/code')); } catch (e) { toast(e.message, true); }
  });
}

/* ============================================================================ link to a home hub (this PC's side) */

async function drawLink(state) {
  let st = state;
  if (!st) { try { st = await api('GET', '/api/link'); } catch (e) { return; } }
  S.link = st.link;
  const link = st.link;
  setCount('link', link ? 'linked' : st.is_hub ? 'this PC is the hub' : 'not linked');
  const pending = st.pending;
  const hubHere = st.is_hub && !link && !pending;      // the hub itself has nothing to link to
  $('#linkIsHub').hidden = !hubHere;
  $('#linkPanel').hidden = hubHere;
  $('#linkOff').hidden = !!link || !!pending;
  $('#linkWait').hidden = !pending;
  $('#linkOn').hidden = !link;
  if (pending) {
    $('#linkWaitText').textContent = `Asked ${pending.hub} to let this PC (${st.computer}) join. Someone at the hub PC ` +
      'approves it in Settings, Home hub, when it shows this number:';
    $('#linkNumber').textContent = pending.number;
    clearTimeout(linkPoll);
    if (!$('#settingsView').hidden) linkPoll = setTimeout(checkJoin, 4000);
  }
  $('#memSendPc').hidden = !link;
  if (link) {
    $('#linkStatus').textContent = `Linked to ${link.hub_name || 'the hub'} at ${link.url} since ${when(link.linked)}. ` +
      `This PC is known there as ${st.computer}.`;
    $('#linkLast').textContent = link.last_error ? 'Last try failed: ' + link.last_error :
      link.last_sent ? `Details last sent ${when(link.last_sent)}.` : 'Nothing sent yet.';
    $('#linkLast').className = link.last_error ? 'state-bad' : 'muted';
  }
}

let linkPoll = null;
async function checkJoin() {
  try {
    const st = await api('POST', '/api/link/join/check');
    if (st.state === 'approved') toast(`Joined ${st.link.hub_name || 'the hub'}. You can now send this PC's details there.`);
    else if (st.state === 'denied') toast('The hub denied the request.', true);
    else if (st.state === 'expired') toast('The request expired (or the hub was restarted). Ask again.', true);
    drawLink(st);
  } catch (e) { toast(e.message, true); clearTimeout(linkPoll); linkPoll = setTimeout(checkJoin, 10000); }
}

async function askToJoin(url) {
  try { drawLink(await api('POST', '/api/link/join', { url })); drawRequests(); }
  catch (e) { toast(e.message, true); drawRequests(); }
}

async function sendPcDetails() {
  try {
    const r = await api('POST', '/api/link/details');
    const done = [r.added && `${r.added} added`, r.updated && `${r.updated} updated`, r.unchanged && `${r.unchanged} already up to date`]
      .filter(Boolean).join(', ');
    toast(`Sent ${r.computer}'s details to ${r.link.hub_name || 'the hub'}: ${done}.`);
    drawLink(r);
    drawRequests();
  } catch (e) { toast(e.message, true); drawLink(); }
}

function wireLink() {
  $('#linkBtn').addEventListener('click', async () => {
    try {
      const st = await api('POST', '/api/link', { url: $('#linkUrl').value, code: $('#linkCode').value });
      $('#linkCode').value = '';
      toast(`Linked to ${st.link.hub_name || 'the hub'}. You can now send this PC's details there.`);
      drawLink(st);
      drawRequests();
    } catch (e) { toast(e.message, true); drawRequests(); }
  });
  $('#linkSendDetails').addEventListener('click', sendPcDetails);
  $('#linkAsk').addEventListener('click', () => askToJoin($('#linkUrl').value));
  $('#linkCancel').addEventListener('click', async () => {
    clearTimeout(linkPoll);
    try { drawLink(await api('POST', '/api/link/join/cancel')); } catch (e) { toast(e.message, true); }
  });
  $('#linkFind').addEventListener('click', async () => {
    $('#linkFind').disabled = true;
    $('#linkFound').textContent = 'Looking…';
    try {
      const r = await api('GET', '/api/link/discover');
      $('#linkFound').textContent = r.hubs.length ? '' : 'No hub answered. Is Home hub on there? Some routers keep ' +
        'Wi-Fi and wired computers apart: then type the address instead.';
      $('#linkHubs').replaceChildren(...r.hubs.map(h => el('div', { class: 'foundhub' },
        el('b', {}, h.hub), el('code', {}, h.url), el('span', { class: 'muted' }, h.version ? 'Hearthvault ' + h.version : ''),
        el('button', { type: 'button', class: 'primary', onclick: () => askToJoin(h.url) }, 'Ask to join'))));
    } catch (e) { toast(e.message, true); $('#linkFound').textContent = ''; }
    $('#linkFind').disabled = false;
  });
  $('#memSendPc').addEventListener('click', sendPcDetails);
  $('#updCheck').addEventListener('click', checkForUpdates);
  $('#updRun').addEventListener('click', () => confirmClick($('#updRun'), 'Update now', runUpdate));
  $('#linkUnlink').addEventListener('click', () => confirmClick($('#linkUnlink'), 'Unlink', async () => {
    try { drawLink(await api('DELETE', '/api/link')); toast('Unlinked. The hub keeps what was already sent.'); }
    catch (e) { toast(e.message, true); }
  }));
}

/* ============================================================================ memories */

let memData = null, memEditing = null, memShown = [];

function openHelp(topic, query) {
  showView('helpView');
  document.title = 'Help - Hearthvault';
  if (query !== undefined) { $('#helpSearch').value = query; drawHelpResults(); }
  const target = topic && document.getElementById('help-' + topic);
  if (target) target.scrollIntoView({ block: 'start' }); else $('#helpView').scrollTop = 0;
  if (query) $('#helpSearch').focus();
}

// <site-help-search> (tests/make_site_pages.py copies this block into the website's Help page)
/* Help search: no AI, just the words of the question matched to the Help page's sections (the same simple word
   stems as memories, rarer words counting more). It can't invent anything, and it's instant on any computer. */
const HELP_STOP = new Set(('a about above after again all am an and any are as at be because been before being below between ' +
  'both but by can could did do does doing down during each few for from further had has have having he her here hers ' +
  'him his how i if in into is it its just me more most my no nor not now of off on once only or other our out over own ' +
  'same she should so some such than that the their them then there these they this those through to too under until up ' +
  'very was we were what when where which while who whom why will with would you your tell know please give show find ' +
  'get make need want like also us one two new hearthvault app program use using used way').split(' '));

function helpStem(w) {
  for (const end of ['ing', 'ies', 'es', 'ed', 's']) {
    if (w.length > end.length + 2 && w.endsWith(end)) return w.slice(0, -end.length) + (end === 'ies' ? 'y' : '');
  }
  return w;
}

function helpWords(text) {
  const out = new Set();
  for (const w of (text.toLowerCase().match(/[a-z0-9]+/g) || [])) {
    if (w.length >= 3 && !HELP_STOP.has(w)) out.add(helpStem(w));
  }
  return out;
}

/* The words to look for (the same rules as the archive's Help in export-iphone-messages). Whole words match whole
   Help words (stemmed). The last word, while it's still being typed (no space or punctuation after it), also
   matches any Help word that starts with it, so "encr" finds "encrypted"; it needs 2 or more letters and mustn't
   be a stop word. Finished, it matches exactly as it will once a space is typed. */
function helpTerms(query) {
  const q = query.toLowerCase(), raw = q.match(/[a-z0-9]+/g) || [];
  const typing = raw.length && /[a-z0-9]$/.test(q) ? raw.pop() : '';
  const terms = [...helpWords(raw.join(' '))].map(w => ({ w }));
  if (typing.length >= 2 && !HELP_STOP.has(typing)) {
    const whole = [...helpWords(typing)][0] || '';          // the word as a finished word ('' if under 3 letters)
    if (!terms.some(t => t.w === whole)) terms.push({ w: whole, prefix: typing });
  }
  return terms;
}

/* Whether a set of Help words has a term: the one test used for scoring, rarity, headings and snippets. */
function helpHas(words, term) {
  if (term.w && words.has(term.w)) return true;
  if (!term.prefix) return false;
  for (const w of words) if (w.startsWith(term.prefix)) return true;
  return false;
}

/* Text of a Help element with a space between blocks, list items and table cells (so a snippet never reads
   "--verify FOLDERCheck"), the same whether the page is shown or not. */
const HELP_BLOCKS = /^(P|LI|TD|TH|TR|UL|OL|DIV|DT|DD|H\d|TABLE|THEAD|TBODY|PRE|BLOCKQUOTE|BR|DETAILS|SUMMARY)$/;
function helpText(node) {
  let out = '';
  for (const c of node.childNodes) {
    if (c.nodeType === 3) out += c.nodeValue;
    else if (c.nodeType === 1) {
      const block = HELP_BLOCKS.test(c.tagName);
      out += (block ? ' ' : '') + helpText(c) + (block ? ' ' : '');
    }
  }
  return out;
}

let helpSections = null;
function loadHelpSections() {
  if (helpSections) return helpSections;
  helpSections = [];
  document.querySelectorAll('#helpView article.help').forEach(art => {
    const h2 = art.querySelector('h2'), topic = h2 ? h2.textContent.trim() : '';
    let cur = { title: topic, at: art, text: '' };
    const parts = [cur];
    for (const node of art.children) {
      if (node.tagName === 'H2') continue;
      if (node.tagName === 'H3') {
        cur = { title: topic + ' › ' + node.textContent.trim(), at: node, text: '' };
        parts.push(cur);
      } else cur.text += helpText(node) + ' ';
    }
    for (const p of parts) {
      p.text = p.text.replace(/\s+/g, ' ').trim();
      if (p.text) { p.words = helpWords(p.title + ' ' + p.text); p.titleWords = helpWords(p.title); helpSections.push(p); }
    }
  });
  return helpSections;
}

function searchHelp(query, most = 5) {
  const terms = helpTerms(query), all = loadHelpSections();
  if (!terms.length) return [];
  const n = all.length, scored = [];
  for (const s of all) {
    let score = 0;
    for (const t of terms) {
      if (!helpHas(s.words, t)) continue;
      const df = all.filter(x => helpHas(x.words, t)).length;
      score += Math.log((n + 1) / (df + 0.5));
      if (helpHas(s.titleWords, t)) score += 1;          // a word in the heading counts a little more
    }
    if (score > 0) scored.push([score, s]);
  }
  return scored.sort((a, b) => b[0] - a[0]).slice(0, most).map(x => x[1]);
}

function helpSnippet(s, terms) {
  const sentences = s.text.match(/[^.!?]+[.!?]*/g) || [s.text];
  const best = sentences.map(t => { const w = helpWords(t); return [terms.filter(x => helpHas(w, x)).length, t]; })
    .sort((a, b) => b[0] - a[0])[0];
  const t = (best ? best[1] : s.text).trim();
  return t.length > 220 ? t.slice(0, 217) + '…' : t;
}

function drawHelpResults() {
  const q = $('#helpSearch').value, box = $('#helpResults'), terms = helpTerms(q);
  if (!terms.length) { box.replaceChildren(); box.hidden = true; return; }   // nothing to look for yet
  const found = searchHelp(q);
  box.hidden = false;
  if (!found.length) {
    box.replaceChildren(el('p', { class: 'muted' }, 'Nothing in Help matches those words. Try other words, or browse the topics below.'));
    return;
  }
  box.replaceChildren(...found.map(s => el('button', { type: 'button', class: 'helphit', onclick: () => {
    s.at.scrollIntoView({ block: 'start' });
    s.at.classList.remove('flash'); void s.at.offsetWidth; s.at.classList.add('flash');
  } }, el('b', {}, s.title), el('span', {}, helpSnippet(s, terms)))));
}
// </site-help-search>

async function openMemories() {
  showView('memoriesView');
  document.title = 'Memories - Hearthvault';
  resetMemForm();
  if (S.memPrefill) {
    $('#memText').value = S.memPrefill.replace(/^\s*(please\s+)?(remember|don'?t forget|note)( that)?[:,]?\s*/i, '');
    S.memPrefill = null;
    $('#memText').focus();
  }
  await drawMemories();
  if (!S.remote) drawLink();
}

function memSourceText(r) {
  const how = { you: 'You', chat: 'A chat', import: 'Imported', system: 'PC details' }[r.source] || r.source;
  return r.created_on ? `${how}, on ${r.created_on}` : how;
}

async function drawMemories() {
  try { memData = await api('GET', '/api/memories'); } catch (e) { toast(e.message, true); return; }
  $('#memMachine').textContent = `This computer is called ${memData.machine}.`;
  fillMemAbout();
  $('#memTable').replaceChildren(bulkTable({
    rows: memData.memories, placeholder: 'Filter memories', sortKey: 'updated', sortDir: -1,
    empty: 'No memories yet. Add one above, or tell a chat with Memory on to "remember that…".',
    onRowClick: r => editMemory(r),
    onDraw: list => { memShown = list; updateMemExport(); },
    columns: [
      { key: 'text', label: 'Memory' },
      { key: 'scope', label: 'About', value: r => memoryScopeText(r, memData.machine),
        render: r => el('span', { class: 'scopetag' }, memoryScopeText(r, memData.machine)) },
      { key: 'always', label: 'Always', value: r => r.always ? 'Always' : '', sort: r => r.always },
      { key: 'source', label: 'From', value: r => memSourceText(r) },
      { key: 'updated', label: 'Changed', nowrap: true, value: r => when(r.updated), sort: r => r.updated || '' },
    ],
  }, { noun: 'memory', deleteIds: async ids => { await api('POST', '/api/memories/delete', { ids }); await drawMemories(); } }));
}

function updateMemExport() {
  const all = memData && memShown.length === memData.memories.length;
  const ids = all ? '' : memShown.map(r => r.id).join(',');
  for (const [sel, fmt] of [['#memExportJson', 'json'], ['#memExportMd', 'md']]) {
    const a = $(sel);
    a.classList.toggle('disabled', !memShown.length);
    if (memShown.length) a.href = `/api/memories/export?format=${fmt}` + (ids ? `&ids=${ids}` : ''); else a.removeAttribute('href');
  }
  $('#memExportNote').textContent = !memData || !memData.memories.length ? '' :
    all ? `Exports all ${memShown.length}.` : `Exports the ${memShown.length} shown by the filter.`;
}

function fillMemAbout() {
  const scope = $('#memScope').value;
  $('#memAboutLabel').hidden = scope === 'household';
  $('#memAboutWord').textContent = scope === 'machine' ? 'Computer' : 'Person';
  const names = !memData ? [] : scope === 'machine' ? memData.machines : memData.people;
  $('#memAboutList').replaceChildren(...names.map(n => el('option', { value: n })));
  if (scope === 'machine' && !$('#memAbout').value && memData) $('#memAbout').value = memData.machine;
}

function resetMemForm() {
  memEditing = null;
  $('#memForm').reset();
  $('#memFormTitle').textContent = 'Add a memory';
  $('#memSave').textContent = 'Add memory';
  $('#memCancel').hidden = true;
  fillMemAbout();
}

function editMemory(r) {
  memEditing = r.id;
  $('#memText').value = r.text;
  $('#memScope').value = r.scope;
  $('#memAbout').value = r.about;
  $('#memAlways').checked = !!r.always;
  fillMemAbout();
  $('#memFormTitle').textContent = 'Change this memory';
  $('#memSave').textContent = 'Save changes';
  $('#memCancel').hidden = false;
  $('#memForm').scrollIntoView({ block: 'nearest' });
  $('#memText').focus();
}

function wireMemories() {
  $('#memScope').addEventListener('change', () => { $('#memAbout').value = ''; fillMemAbout(); });
  $('#memCancel').addEventListener('click', resetMemForm);
  $('#memForm').addEventListener('submit', async e => {
    e.preventDefault();
    const data = { text: $('#memText').value.trim(), scope: $('#memScope').value, about: $('#memAbout').value.trim(),
      always: $('#memAlways').checked ? 1 : 0 };
    try {
      if (memEditing) await api('PATCH', `/api/memories/${memEditing}`, data);
      else await api('POST', '/api/memories', data);
      toast(memEditing ? 'Memory changed.' : 'Memory added.');
      resetMemForm();
      await drawMemories();
    } catch (err) { toast(err.message, true); }
  });
  $('#memImportBtn').addEventListener('click', () => $('#memImportFile').click());
  $('#memPcBtn').addEventListener('click', async () => {
    try {
      const r = await api('POST', '/api/memories/computer');
      const done = [r.added && `${r.added} added`, r.updated && `${r.updated} updated`, r.unchanged && `${r.unchanged} already up to date`]
        .filter(Boolean).join(', ');
      toast(`Details of ${r.computer}: ${done}. Click again after changing its hardware or software.`);
      await drawMemories();
    } catch (err) { toast(err.message, true); }
  });
  $('#memImportFile').addEventListener('change', async e => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    let data;
    try { data = JSON.parse(await file.text()); } catch (err) { toast(`${file.name} isn't a memories file.`, true); return; }
    try {
      const r = await api('POST', '/api/memories/import', data);
      toast(`Imported from ${data.from_pc || file.name}: ${r.added} added, ${r.updated} updated, ${r.unchanged} already here` +
        (r.skipped ? `, ${r.skipped} skipped (not readable)` : '') + '.');
      await drawMemories();
    } catch (err) { toast(err.message, true); }
  });
  $('#memBtn').addEventListener('click', async () => {
    const on = current().memory === 0;
    try { await patchChat({ memory: on ? 1 : 0 }); } catch (e) { toast(e.message, true); return; }
    toast(on ? 'Memory is on: this chat uses saved memories and may suggest new ones (you approve each).'
      : 'Memory is off for this chat: no memories are sent, and none are suggested.');
  });
}

/* ---- collapsible Settings sections ---- */

function setCount(key, n) { const c = document.getElementById('count-' + key); if (c) c.textContent = `(${n})`; }

function restoreSections() {
  const open = pref('openSections', null);
  document.querySelectorAll('details.sect').forEach(d => { d.open = open ? open.includes(d.dataset.sect) : true; });
}

function saveSections() {
  setPref('openSections', [...document.querySelectorAll('details.sect')].filter(d => d.open).map(d => d.dataset.sect));
}

/* ---- export screen ---- */

let exportRows = [], exportShown = [];
const exportSel = new Set();

async function openExport(chatId) {
  showView('exportView');
  await loadState();
  await loadChats();
  const include = (S.settings.export_include || 'all') === 'all' ? Object.keys(S.exportParts) : S.settings.export_include.split(',');
  $('#exportParts').replaceChildren(...Object.entries(S.exportParts).map(([k, label]) =>
    el('label', { class: 'check' }, el('input', { type: 'checkbox', value: k, checked: include.includes(k), onchange: saveExportParts }), label)));
  exportRows = S.chats.map(c => ({ ...c }));
  exportSel.clear();
  const picked = chatId && exportRows.find(r => r.id === chatId);
  if (picked) exportSel.add(picked.id);
  setExportToday();                                   // each visit starts at today: less to send by mistake
  $('#exVisible').checked = $('#exCheck').checked = true;
  closeReview();
  $('#exForChat').hidden = !picked;
  if (picked) $('#exForChat').textContent = `Exporting "${picked.title}". Check what to include below, then click Download.`;
  drawExportTable();
}

function exportInclude() {
  const parts = [...document.querySelectorAll('#exportParts input:checked')].map(i => i.value);
  return parts.length === Object.keys(S.exportParts).length ? 'all' : parts.join(',');
}

async function saveExportParts() {
  updateExportLink();
  try { S.settings = await api('PUT', '/api/settings', { export_include: exportInclude() }); } catch (e) { toast(e.message, true); }
  updateExportLink();
}

function drawExportTable() {
  $('#exportTable').replaceChildren(makeTable({
    rows: exportRows, placeholder: 'Filter chats', empty: 'No chats yet.', sortKey: 'updated', sortDir: -1,
    onDraw: list => { exportShown = list; updateExportLink(); },
    columns: [
      { key: 'pick', label: '', sortable: false, value: () => '', render: r => el('input', {
        type: 'checkbox', 'aria-label': 'Export ' + r.title, checked: exportSel.has(r.id),
        onchange: e => { if (e.target.checked) exportSel.add(r.id); else exportSel.delete(r.id); updateExportLink(); } }) },
      { key: 'title', label: 'Chat' },
      { key: 'models_used', label: 'Models used', value: r => (r.models_used || r.model || '').split(',').join(', ') },
      { key: 'message_count', label: 'Messages', sort: r => r.message_count },
      { key: 'updated', label: 'Last used', nowrap: true, render: r => when(r.updated) },
    ],
  }));
  updateExportLink();
}

// Delete only ever acts on ticked chats you can see (a filter can hide ticked ones).
function exDeleteIds() { return exportShown.filter(r => exportSel.has(r.id)).map(r => r.id); }
function exDeleteLabel() { const n = exDeleteIds().length; return n > 1 ? `Delete ${n} chats` : 'Delete selected'; }

/* Settings → Updates: only when the user clicks. Check compares this copy with GitHub's; Update now runs the
   installer, as the user would (Windows: its own PowerShell window, which restarts Hearthvault). */
async function checkForUpdates() {
  $('#updCheck').disabled = true;
  $('#updStatus').textContent = 'Checking GitHub…';
  $('#updResult').hidden = true;
  try {
    const r = await api('POST', '/api/update/check', {});
    const newer = r.newer_version, changed = r.changed.length > 0;
    $('#updSummary').replaceChildren(
      newer ? el('b', {}, `Hearthvault ${r.latest_version} is available.`) :
      changed ? el('b', {}, 'Newer changes are available.') : el('b', {}, 'You have the latest.'),
      newer ? ` This copy is ${r.this_version}.` :
      changed ? ` They aren't a numbered release yet (both are ${r.this_version}); Hearthvault is still in development.` : '');
    $('#updNews').replaceChildren(...(newer || changed ? r.news : []).map(n => {
      const li = el('li');
      li.innerHTML = mdInline(n);          // the changelog's bold and code; mdInline escapes everything first
      return li;
    }));
    if ((newer || changed) && r.more_news) $('#updNews').append(el('li', { class: 'muted' }, `…and ${r.more_news} more (see What's new on hearthvault.org).`));
    $('#updRunBox').hidden = !(newer || changed);
    $('#updRunNote').textContent = 'Update now downloads and runs the installer from github.com/leducjjr/hearthvault, ' +
      'the same command you would type yourself. ' + (r.windows
        ? 'It opens in its own window, stops Hearthvault, updates it and starts it again; this page reloads by itself.'
        : 'When it has finished, restart Hearthvault (a banner here will say so).');
    $('#updResult').hidden = false;
    $('#updStatus').textContent = `Checked ${new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}.`;
  } catch (e) {
    $('#updStatus').textContent = e.message;
  } finally {
    $('#updCheck').disabled = false;
  }
}

async function runUpdate() {
  try {
    const r = await api('POST', '/api/update/run', {});
    $('#updRun').disabled = true;
    $('#updStatus').textContent = r.windows
      ? 'Updating in the installer window… this page reloads when the new copy is running.'
      : `Updating… (progress is written to ${r.log}). Restart Hearthvault when the banner asks.`;
  } catch (e) {
    toast(e.message, true);
  }
}

/* A question about the app asked in a chat: search the Help page for it. */
function helpSearchButton(question) {
  return el('button', { type: 'button', class: 'small', onclick: () => {
    location.hash = '#/help?q=' + encodeURIComponent(question);
  } }, 'Search Help for this');
}

function setExportToday() {
  const d = new Date(), pad = n => String(n).padStart(2, '0');
  const day = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  $('#exFrom').value = day + 'T00:00'; $('#exTo').value = day + 'T23:59';
}

function exportQuery() {
  const fmt = (document.querySelector('input[name="exportFmt"]:checked') || {}).value || 'md';
  const iso = v => v ? encodeURIComponent(new Date(v).toISOString()) : '';
  const from = $('#exFrom').value, to = $('#exTo').value;
  return `ids=${[...exportSel].join(',')}&format=${fmt}&include=${encodeURIComponent(exportInclude() || 'none')}` +
    (from ? `&from=${iso(from)}` : '') + (to ? `&to=${iso(to)}` : '') + ($('#exVisible').checked ? '&visible=1' : '');
}

/* ---- private details check: review what the check found, tick what to remove, download ---- */
let review = null;     // { query, findings, ctl }

function closeReview() {
  if (review && review.ctl) review.ctl.abort();
  review = null;
  $('#exReview').hidden = true;
}

function reviewRemove() { return review ? review.findings.filter(f => f.remove).map(f => f.text) : []; }

function drawReviewButton() {
  const n = reviewRemove().length;
  $('#exReviewGo').textContent = n ? `Download with ${n} removed` : 'Download as is';
}

function findingRow(f) {
  const box = el('input', { type: 'checkbox', checked: f.remove, 'aria-label': 'Remove ' + f.text,
    onchange: e => { f.remove = e.target.checked; drawReviewButton(); } });
  return el('label', { class: 'finding' }, box,
    el('span', { class: 'fkind' }, f.kind + (f.count > 1 ? ` (${f.count} times)` : '') + (f.source.includes('model') ? '' : ' · pattern')),
    el('span', { class: 'fctx' }, f.before, el('mark', {}, f.text), f.after));
}

async function runCheck() {
  closeReview();
  const query = exportQuery(), ctl = new AbortController();
  review = { query, findings: [], ctl };
  $('#exReview').hidden = false;
  $('#exReviewList').replaceChildren(); $('#exReviewNotes').replaceChildren(); $('#exReviewBtns').hidden = true;
  $('#exReviewState').textContent = 'Checking…';
  const bar = $('#exReviewProgress'); bar.hidden = false; bar.removeAttribute('value');
  $('#exReview').scrollIntoView({ block: 'nearest' });
  try {
    const r = await fetch('/api/export/check?' + query, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                          body: '{}', signal: ctl.signal });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = '', done = null, model = null;
    for (;;) {
      const { value, done: end } = await reader.read();
      if (end) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i); buf = buf.slice(i + 1);
        if (!line.trim()) continue;
        const ev = JSON.parse(line);
        if (ev.start) { model = ev.start.model; $('#exReviewState').textContent = model ? `Checking with ${model}…` : 'Checking…'; }
        if (ev.progress !== undefined) { bar.max = ev.of; bar.value = ev.progress;
          $('#exReviewState').textContent = `Checking with ${model}: part ${ev.progress + 1} of ${ev.of}…`; }
        if (ev.done) done = ev.done;
      }
    }
    if (!done) throw new Error('The check stopped before it finished.');
    if (!review || review.query !== query) return;
    bar.hidden = true;
    review.findings = done.findings.map(f => ({ ...f, remove: true }));
    const n = review.findings.length;
    $('#exReviewState').textContent = n
      ? `Found ${n} possible private detail${n === 1 ? '' : 's'}${done.model ? ` (pattern check and ${done.model})` : ' (pattern check)'}. ` +
        'Ticked ones are replaced with [removed] in the file; untick any that are fine to share.'
      : `Nothing private found${done.model ? ` by the pattern check or ${done.model}` : ' by the pattern check'}. It can miss things, so read the file before you share it.`;
    $('#exReviewList').replaceChildren(...review.findings.map(findingRow));
    $('#exReviewNotes').replaceChildren(...done.notes.map(t => el('li', {}, t)));
    $('#exReviewAll').hidden = $('#exReviewNone').hidden = !n;
    $('#exReviewBtns').hidden = false;
    drawReviewButton();
  } catch (e) {
    if (e.name === 'AbortError') return;
    bar.hidden = true;
    $('#exReviewState').textContent = 'The check failed: ' + e.message;
    $('#exReviewBtns').hidden = false; $('#exReviewAll').hidden = $('#exReviewNone').hidden = true;
    review.findings = []; drawReviewButton();
  }
}

async function downloadReviewed() {
  if (!review) return;
  try {
    const r = await fetch('/api/export?' + review.query, { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                          body: JSON.stringify({ remove: reviewRemove() }) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    const cd = r.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename\*=UTF-8''([^;]+)/);
    const name = m ? decodeURIComponent(m[1]) : 'Hearthvault export';
    const url = URL.createObjectURL(await r.blob());
    const a = el('a', { href: url, download: name }); document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
    const n = reviewRemove().length;
    toast(n ? `Downloaded with ${n} detail${n === 1 ? '' : 's'} removed. Read it through before you share it.` : 'Downloaded.');
    closeReview();
  } catch (e) { toast(e.message, true); }
}

function updateExportLink() {
  const a = $('#exDownload');
  if (review && review.query !== exportQuery()) closeReview();       // the choices changed: check again
  $('#exCount').textContent = `${exportSel.size} of ${exportRows.length} chats selected`;
  a.classList.toggle('disabled', !exportSel.size);
  $('#exDelete').disabled = !exDeleteIds().length;
  if (!$('#exDelete').dataset.armed) $('#exDelete').textContent = exDeleteLabel();
  const from = $('#exFrom').value, to = $('#exTo').value;
  $('#exPeriodNote').textContent = from || to
    ? `Only messages ${from ? 'from ' + new Date(from).toLocaleString() : ''}${from && to ? ' ' : ''}${to ? 'to ' + new Date(to).toLocaleString() : ''}. Chats with no messages in the period are skipped.`
    : 'Leave both empty for all messages. Chats with no messages in the period are skipped.';
  if (exportSel.size) a.href = '/api/export?' + exportQuery();
  else a.removeAttribute('href');
  a.textContent = $('#exCheck').checked ? 'Check and download' : 'Download';
}

/* ---- resizable layout ---- */

function applyLayout() {
  document.documentElement.style.setProperty('--side-w', pref('sideWidth', 280) + 'px');
  const wide = !!pref('wide', false);
  document.body.classList.toggle('wide', wide);
  $('#wideBtn').setAttribute('aria-pressed', wide ? 'true' : 'false');
}

function wireLayout() {
  const handle = $('#sideHandle');
  handle.addEventListener('pointerdown', e => {
    e.preventDefault();
    handle.setPointerCapture(e.pointerId);
    handle.classList.add('dragging'); document.body.classList.add('dragging');
    const move = ev => {
      const w = Math.max(180, Math.min(560, ev.clientX));
      document.documentElement.style.setProperty('--side-w', w + 'px');
    };
    const up = ev => {
      handle.removeEventListener('pointermove', move); handle.removeEventListener('pointerup', up);
      handle.classList.remove('dragging'); document.body.classList.remove('dragging');
      setPref('sideWidth', Math.max(180, Math.min(560, ev.clientX)));
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
  });
  handle.addEventListener('dblclick', () => { setPref('sideWidth', 280); applyLayout(); });
  $('#wideBtn').addEventListener('click', () => { setPref('wide', !pref('wide', false)); applyLayout(); });
  applyLayout();
}

/* ============================================================================ wiring */

function route() {
  const h = location.hash || '#/new';
  let m;
  if ((m = h.match(/^#\/chat\/(\d+)(?:\/m(\d+))?$/))) {
    const id = Number(m[1]);
    if (S.chat && S.chat.id === id && !m[2] && !$('#chatView').hidden) return;
    openChat(id, m[2]);
  } else if ((m = h.match(/^#\/search(?:\?q=(.*))?$/))) openSearch(m[1] ? decodeURIComponent(m[1]) : '');
  else if (h === '#/settings') openSettings();
  else if ((m = h.match(/^#\/settings\/(\w+)$/))) openSettings(m[1]);
  else if (h === '#/export') openExport();
  else if ((m = h.match(/^#\/export\/(\d+)$/))) openExport(Number(m[1]));
  else if (h === '#/memories') openMemories();
  else if ((m = h.match(/^#\/help(?:\/(\w+))?(?:\?q=(.*))?$/))) openHelp(m[1], m[2] !== undefined ? decodeURIComponent(m[2]) : undefined);
  else if (h === '#/mission') { showView('missionView'); document.title = 'Mission - Hearthvault'; $('#missionView').scrollTop = 0; }
  else newChat();
}

/* A browser only lists the <datalist> choices that match what is already in the box, so a picker
   showing its current choice would list only that one. While the box has focus it is emptied (the
   current choice stays visible as the placeholder) so every choice is listed; leaving it without
   picking puts the choice back. */
function showAllChoices(input) {
  let kept = null, hint = input.placeholder;
  input.addEventListener('focus', () => {
    if (!input.value) return;
    kept = input.value; hint = input.placeholder;
    input.placeholder = kept; input.value = '';
  });
  input.addEventListener('blur', () => {
    if (kept !== null && !input.value) input.value = kept;
    input.placeholder = hint; kept = null;
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Escape' && kept !== null) { input.value = kept; kept = null; input.blur(); }
  });
}

function wire() {
  document.querySelectorAll('input[list]').forEach(showAllChoices);
  $('#helpSearch').addEventListener('input', drawHelpResults);
  wireMemories();
  wireHub();
  wireLink();
  $('#reloadBtn').addEventListener('click', () => location.reload());
  setInterval(checkForUpdate, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkForUpdate(); });
  window.addEventListener('hashchange', route);
  wireLayout();
  document.querySelectorAll('details.sect').forEach(d => d.addEventListener('toggle', saveSections));
  $('#collapseAll').addEventListener('click', () => { document.querySelectorAll('details.sect').forEach(d => { d.open = false; }); saveSections(); });
  $('#expandAll').addEventListener('click', () => { document.querySelectorAll('details.sect').forEach(d => { d.open = true; }); saveSections(); });
  $('#exSelAll').addEventListener('click', () => { exportShown.forEach(r => exportSel.add(r.id)); drawExportTable(); });
  $('#exSelNone').addEventListener('click', () => { exportSel.clear(); drawExportTable(); });
  $('#exDelete').addEventListener('click', e => confirmClick(e.currentTarget, exDeleteLabel(), async () => {
    const ids = exDeleteIds();
    if (!ids.length) return;
    try {
      const r = await api('POST', '/api/chats/delete', { ids });
      toast(`${r.deleted} chat${r.deleted === 1 ? '' : 's'} deleted.`);
      if (S.chat && ids.includes(S.chat.id)) S.chat = null;
      exportSel.clear();
      await openExport();
      drawChatList();
    } catch (err) { toast(err.message, true); }
  }));
  document.querySelectorAll('input[name="exportFmt"]').forEach(i => i.addEventListener('change', updateExportLink));
  ['#exFrom', '#exTo'].forEach(sel => $(sel).addEventListener('change', updateExportLink));
  $('#exClear').addEventListener('click', () => { $('#exFrom').value = ''; $('#exTo').value = ''; updateExportLink(); });
  $('#exToday').addEventListener('click', () => { setExportToday(); updateExportLink(); });
  ['#exVisible', '#exCheck'].forEach(sel => $(sel).addEventListener('change', updateExportLink));
  $('#exDownload').addEventListener('click', e => {
    if (!$('#exCheck').checked || !exportSel.size) return;       // no check: the link downloads as before
    e.preventDefault();
    runCheck();
  });
  $('#exReviewGo').addEventListener('click', downloadReviewed);
  $('#exReviewCancel').addEventListener('click', closeReview);
  $('#exReviewAll').addEventListener('click', () => { review.findings.forEach(f => { f.remove = true; });
    $('#exReviewList').replaceChildren(...review.findings.map(findingRow)); drawReviewButton(); });
  $('#exReviewNone').addEventListener('click', () => { review.findings.forEach(f => { f.remove = false; });
    $('#exReviewList').replaceChildren(...review.findings.map(findingRow)); drawReviewButton(); });
  $('#newChat').addEventListener('click', () => { location.hash = '#/new'; newChat(); });
  $('#chatFilter').addEventListener('input', drawChatList);
  $('#chatFilter').addEventListener('keydown', e => {
    if (e.key === 'Enter' && e.target.value.trim()) location.hash = '#/search?q=' + encodeURIComponent(e.target.value.trim());
  });

  $('#composer').addEventListener('submit', e => { e.preventDefault(); if (S.streaming) S.streaming.abort(); else send(false); });
  $('#attachBtn').addEventListener('click', () => $('#fileInp').click());
  $('#fileInp').addEventListener('change', e => { addFiles([...e.target.files]); e.target.value = ''; });
  const canShoot = window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia;
  if (!canShoot) {
    $('#shotBtn').disabled = true;
    $('#shotBtn').title = 'Screenshots need a secure (HTTPS) connection, which this page doesn’t have here. ' +
      'Snip with Windows+Shift+S (or your system’s screenshot keys), then paste with Ctrl+V.';
  }
  $('#shotBtn').addEventListener('click', takeScreenshot);
  $('#input').addEventListener('paste', e => {
    const files = [...(e.clipboardData ? e.clipboardData.files : [])];
    if (files.length) { e.preventDefault(); addFiles(files); }
  });
  const chatView = $('#chatView');
  chatView.addEventListener('dragover', e => {
    if (![...e.dataTransfer.types].includes('Files')) return;
    e.preventDefault(); chatView.classList.add('dropping');
  });
  chatView.addEventListener('dragleave', e => { if (!chatView.contains(e.relatedTarget)) chatView.classList.remove('dropping'); });
  chatView.addEventListener('drop', e => {
    chatView.classList.remove('dropping');
    if (!e.dataTransfer.files.length) return;
    e.preventDefault(); addFiles([...e.dataTransfer.files]);
  });
  $('#input').addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!S.streaming) send(false); }
  });
  $('#input').addEventListener('input', autosize);
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.streaming) S.streaming.abort(); });

  $('#chatTitle').addEventListener('click', startRename);
  $('#chatTitle').addEventListener('keydown', e => { if (e.key === 'Enter') startRename(); });
  $('#freshBtn').addEventListener('click', () => freshStart(true));
  $('#pinBtn').addEventListener('click', () => patchChat({ pinned: S.chat && !S.chat.pinned }).catch(e => toast(e.message, true)));
  $('#deleteBtn').addEventListener('click', e => confirmClick(e.target, 'Delete', async () => {
    try {
      await api('DELETE', `/api/chats/${S.chat.id}`);
      S.chats = S.chats.filter(x => x.id !== S.chat.id);
      toast('Chat deleted.');
      location.hash = '#/new'; newChat();
    } catch (err) { toast(err.message, true); }
  }));
  $('#sysBtn').addEventListener('click', () => { $('#sysPanel').hidden = !$('#sysPanel').hidden; if (!$('#sysPanel').hidden) $('#sysText').focus(); });
  $('#sysClose').addEventListener('click', () => { $('#sysPanel').hidden = true; });
  $('#sysSave').addEventListener('click', async () => {
    try {
      await patchChat({ system_prompt: $('#sysText').value, use_global: $('#sysUseGlobal').checked ? 1 : 0,
        app_prompts: $('#sysAppPrompts').checked ? 1 : 0, prompt_place: $('#sysPlace').value });
      $('#sysPanel').hidden = true; toast('System prompt saved for this chat.');
    } catch (e) { toast(e.message, true); }
  });
  $('#sysAppPrompts').addEventListener('change', e => showPlainOptions(!e.target.checked));
  $('#sysUseGlobal').addEventListener('change', e => {
    $('#sysGlobalText').classList.toggle('off', !e.target.checked && !!(S.settings.global_system_prompt || '').trim());
  });
  $('#globalForm').addEventListener('submit', async e => {
    e.preventDefault();
    try { S.settings = await api('PUT', '/api/settings', { global_system_prompt: $('#gSystem').value }); toast('Saved. Every chat uses it unless the chat switches it off.'); }
    catch (e) { toast(e.message, true); }
  });

  $('#webBtn').addEventListener('click', async () => {
    const on = !current().web;
    try { await patchChat({ web: on ? 1 : 0 }); } catch (e) { toast(e.message, true); return; }
    if (on) {
      await loadWeb();
      const w = S.web;
      if (w.provider === 'searxng' && w.managed.state === 'not_installed')
        toast('Web is on. Private search isn\'t set up yet: go to Settings, Web search, and click Set up.', true);
      else toast('Web is on. The model will ask before every search or page.');
    }
  });
  $('#thinkSel').addEventListener('change', e => patchChat({ think: e.target.value }).catch(err => toast(err.message, true)));

  $('#backendInp').addEventListener('change', async e => {
    const b = S.backends.find(x => x.name === e.target.value);
    if (!b) { toast('No backend has that name. Add it in Settings.', true); return; }
    await patchChat({ backend_id: b.id });
    drawPickers();
  });
  $('#modelInp').addEventListener('change', async e => {
    const id = e.target.value.trim();
    const known = (S.models[current().backend_id] || []).some(m => m.id === id);
    if (id && !known) toast(`"${id}" isn't in this backend's list. It will be tried anyway.`);
    try { await setModel(id); } catch (err) { toast(err.message, true); }
  });

  // Copy buttons (messages and code blocks).
  $('#messages').addEventListener('click', async e => {
    const b = e.target.closest('button');
    if (!b) return;
    let text = null;
    if (b.dataset.useprompt) {
      const m = S.chat && S.chat.messages.find(x => String(x.id) === b.dataset.useprompt);
      if (!m) return;
      const block = m.content.match(/```[^\n]*\n([\s\S]*?)```/);
      $('#sysText').value = (block ? block[1] : m.content).trim();
      $('#sysPanel').hidden = false;
      $('#sysText').focus();
      $('#sysText').scrollIntoView({ block: 'center' });
      toast("Put into this chat's prompt. Review it, then click Save.");
      return;
    }
    if (b.hasAttribute('data-copy')) text = b.closest('.code').querySelector('code').textContent;
    else if (b.dataset.copymsg) {
      const m = S.chat && S.chat.messages.find(x => String(x.id) === b.dataset.copymsg);
      text = m ? m.content : b.closest('.msg').querySelector('.md:last-of-type').innerText;
    }
    if (text === null) return;
    try { await navigator.clipboard.writeText(text); const old = b.textContent; b.textContent = 'Copied'; setTimeout(() => { b.textContent = old; }, 1200); }
    catch (err) { toast('Copying is blocked by the browser.', true); }
  });

  $('#searchForm').addEventListener('submit', e => { e.preventDefault(); location.hash = '#/search?q=' + encodeURIComponent($('#searchInp').value.trim()); });

  $('#backendForm').addEventListener('submit', async e => {
    e.preventDefault();
    const body = { name: $('#bName').value, base_url: $('#bUrl').value, kind: $('#bKind').value, api_key: $('#bKey').value, clear_key: $('#bClear').checked };
    try {
      const r = editingBackend ? await api('PUT', `/api/backends/${editingBackend}`, body) : await api('POST', '/api/backends', body);
      S.backends = r.backends; delete S.models[r.id];
      toast('Backend saved.');
      fillBackendForm(null); drawBackendTable();
      testBackend(backendById(r.id));
    } catch (err) { toast(err.message, true); }
  });
  $('#bCancel').addEventListener('click', () => fillBackendForm(null));
  $('#dBackend').addEventListener('change', fillDefaultModels);
  $('#defaultsForm').addEventListener('submit', async e => {
    e.preventDefault();
    const b = S.backends.find(x => x.name === $('#dBackend').value);
    try {
      S.settings = await api('PUT', '/api/settings', { default_backend_id: b ? b.id : '', default_model: $('#dModel').value.trim(),
        theme: $('#dTheme').value,
        default_web: $('#dWeb').value, default_think: $('#dThink').value, new_chat_copies: $('#dCopy').value,
        default_memory: $('#dMem').value });
      document.documentElement.dataset.theme = S.settings.theme;
      toast('Defaults saved. New chats will use them.');
    } catch (err) { toast(err.message, true); }
  });
  $('#dTheme').addEventListener('change', e => { document.documentElement.dataset.theme = e.target.value; });
  $('#wProvider').addEventListener('change', drawWebSettings);
  $('#mBackend').addEventListener('change', drawModels);
  $('#importBtn').addEventListener('click', () => $('#importFile').click());
  $('#importFile').addEventListener('change', async e => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file) return;
    let data;
    try { data = JSON.parse(await file.text()); } catch (err) { toast(`${file.name} isn't a settings file.`, true); return; }
    try {
      const r = await api('POST', '/api/settings/import', data);
      const bits = [`${r.settings} settings`, `${r.backends_added} backends added`, `${r.backends_updated} updated`,
                    `${r.sites_added} sites added`];
      toast(`Imported from ${data.from_pc || file.name}: ${bits.join(', ')}.` +
            (r.need_keys.length ? ` Type the API key again for: ${r.need_keys.join(', ')}.` : ''));
      await loadState();
      openSettings();
    } catch (err) { toast(err.message, true); }
  });
  $('#ctxForm').addEventListener('submit', saveContextSetting);
  $('#pullForm').addEventListener('submit', async e => {
    e.preventDefault();
    const b = modelBackend();
    if (!b) { toast('Pick an Ollama backend first.', true); return; }
    try {
      const r = await api('POST', `/api/backends/${b.id}/pull`, { model: $('#mName').value.trim() });
      toast(r.started ? `Downloading ${$('#mName').value.trim()}…` : 'That model is already downloading.');
      $('#mName').value = '';
      drawDownloads();
    } catch (err) { toast(err.message, true); }
  });
  wireSiteForm('trusted');
  wireSiteForm('blocked');
  $('#wSave').addEventListener('click', async () => {
    try {
      S.settings = await api('PUT', '/api/settings', { web_provider: $('#wProvider').value, web_searxng_url: $('#wUrl').value.trim() });
      await loadWeb(); drawWebSettings();
      toast('Web search settings saved.');
    } catch (e) { toast(e.message, true); }
  });
  $('#wTestForm').addEventListener('submit', async e => {
    e.preventDefault();
    const q = $('#wTestQ').value.trim();
    if (!q) return;
    if ($('#wProvider').value !== S.web.provider) { toast('Click Save first, so the test uses this choice.', true); return; }
    const out = $('#wTestOut');
    out.replaceChildren(el('p', { class: 'muted' }, 'Searching…'));
    try {
      const r = await api('GET', '/api/websearch/test?q=' + encodeURIComponent(q));
      out.replaceChildren(el('p', { class: 'muted' }, `${r.results.length} results from ${r.provider}`), makeTable({
        rows: r.results, placeholder: 'Filter results', empty: 'No results.',
        columns: [
          { key: 'title', label: 'Title', render: x => el('a', { href: x.url, target: '_blank', rel: 'noopener noreferrer' }, x.title || x.url), value: x => x.title },
          { key: 'snippet', label: 'Snippet' },
        ],
      }));
    } catch (err) { out.replaceChildren(el('p', { class: 'state-bad' }, err.message)); }
    drawRequests();
  });
}

async function start() {
  wire();
  try { await loadState(); await loadChats(); }
  catch (e) { toast('Hearthvault is not running. Start it again from the shortcut. (' + e.message + ')', true); return; }
  route();
}

if (typeof document !== 'undefined') document.addEventListener('DOMContentLoaded', start);
if (typeof module !== 'undefined') module.exports = { md, mdInline, esc };   // for tests/markdown_test.js
