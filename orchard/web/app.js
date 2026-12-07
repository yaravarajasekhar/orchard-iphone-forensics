'use strict';
/* Orchard UI — no frameworks, no network beyond 127.0.0.1. All evidence text is inserted as text nodes. */

// ------------------------------------------------------------------ helpers
const $ = (s, el = document) => el.querySelector(s);
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'text') el.textContent = v;
    else if (k === 'style') el.style.cssText = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const c of kids.flat(Infinity)) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  // rows and cards that open something on click are reachable by keyboard too (Enter/Space: see boot)
  if (attrs && attrs.onclick && attrs.tabindex == null && /\b(clickable|convrow|tl-item)\b/.test(attrs.class || '')) el.tabIndex = 0;
  return el;
}
const svg = (path, cls = '') => {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 20 20'); if (cls) s.setAttribute('class', cls); s.setAttribute('aria-hidden', 'true');
  s.innerHTML = path; return s; // static icon markup only, never evidence
};
const ICON = {
  acquire: '<rect x="6" y="2.5" width="8" height="15" rx="2"/><path d="M9 14.5h2"/><path d="M3 7v6M17 7v6"/>',
  overview: '<rect x="3" y="3" width="6" height="6" rx="1.5"/><rect x="11" y="3" width="6" height="6" rx="1.5"/><rect x="3" y="11" width="6" height="6" rx="1.5"/><rect x="11" y="11" width="6" height="6" rx="1.5"/>',
  chats: '<path d="M4 4h12a1.5 1.5 0 0 1 1.5 1.5v7A1.5 1.5 0 0 1 16 14H9l-4 3v-3H4a1.5 1.5 0 0 1-1.5-1.5v-7A1.5 1.5 0 0 1 4 4z"/>',
  calls: '<path d="M5 3h3l1.5 4-2 1.2a9 9 0 0 0 4.3 4.3l1.2-2 4 1.5v3a1.5 1.5 0 0 1-1.6 1.5A14 14 0 0 1 3.5 4.6 1.5 1.5 0 0 1 5 3z"/>',
  contacts: '<circle cx="10" cy="7" r="3.2"/><path d="M3.8 17a6.2 6.2 0 0 1 12.4 0"/>',
  apps: '<rect x="3" y="3" width="14" height="14" rx="3.5"/><path d="M7 10h6M10 7v6"/>',
  files: '<path d="M3 5.5A1.5 1.5 0 0 1 4.5 4h3.8l1.6 2h5.6A1.5 1.5 0 0 1 17 7.5v7a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 3 14.5z"/>',
  timeline: '<circle cx="10" cy="10" r="7"/><path d="M10 6v4l2.5 2"/>',
  bookmarks: '<path d="M6 3h8v14l-4-3-4 3z"/>',
  integrity: '<path d="M10 2.5l6 2.5v4.5c0 3.8-2.6 6.6-6 8-3.4-1.4-6-4.2-6-8V5z"/><path d="M7.3 10l1.9 1.9 3.6-3.8"/>',
  check: '<path d="M4 10.5l3.5 3.5L16 6"/>',
  open: '<path d="M8 4l-5 5v0M3 4v5h5" transform="rotate(180 10 10)"/><path d="M11 3h6v6M17 3l-8 8M15 12v4.5a.5.5 0 0 1-.5.5h-11a.5.5 0 0 1-.5-.5v-11a.5.5 0 0 1 .5-.5H8"/>',
  refresh: '<path d="M16 6a7 7 0 1 0 1 5"/><path d="M16 2.5V6h-3.5"/>',
  down: '<path d="M10 3v10M5.5 8.5L10 13l4.5-4.5M4 17h12"/>',
  file: '<path d="M5 2.5h6.5L15 6v11.5H5z"/><path d="M11.5 2.5V6H15"/>',
  dir: '<path d="M2.5 5.5A1.5 1.5 0 0 1 4 4h3.5l1.6 2H16a1.5 1.5 0 0 1 1.5 1.5v7A1.5 1.5 0 0 1 16 16H4a1.5 1.5 0 0 1-1.5-1.5z"/>',
  lock: '<rect x="4.5" y="9" width="11" height="8" rx="1.5"/><path d="M7 9V6.5a3 3 0 0 1 6 0V9"/>',
  wa: '<path d="M10 3a7 7 0 0 0-6.1 10.5L3 17l3.6-.9A7 7 0 1 0 10 3z"/><path d="M7 9h6M7 11.5h4"/>',
};

const api = {
  async req(method, path, body) {
    const r = await fetch(path, { method, headers: { 'X-Orchard': '1', 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body) });
    let data = null;
    try { data = await r.json(); } catch { data = null; }
    if (!r.ok) { const e = new Error((data && data.error) || `Request failed (${r.status})`); e.status = r.status; e.data = data; throw e; }
    return data;
  },
  get(p) { return this.req('GET', p); },
  post(p, b) { return this.req('POST', p, b || {}); },
  del(p) { return this.req('DELETE', p); },
};
const enc = encodeURIComponent;

const S = { status: null, ov: null, utc: false, route: '', chat: null, files: null, devices: [] };
try { S.utc = localStorage.getItem('orchard.utc') === '1'; } catch { /* storage may be unavailable */ }

function pad(n) { return String(n).padStart(2, '0'); }
function dt(ts) { return ts == null ? null : new Date(ts * 1000); }
function fmtTime(ts, withSec = false) {
  const d = dt(ts); if (!d) return '—';
  const H = S.utc ? d.getUTCHours() : d.getHours(), M = S.utc ? d.getUTCMinutes() : d.getMinutes();
  const s = withSec ? ':' + pad(S.utc ? d.getUTCSeconds() : d.getSeconds()) : '';
  return `${pad(H)}:${pad(M)}${s}`;
}
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
function dayKey(ts) {
  const d = dt(ts); if (!d) return 'unknown';
  return S.utc ? `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}` : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function fmtDay(ts) {
  const d = dt(ts); if (!d) return 'Unknown date';
  const wd = S.utc ? d.getUTCDay() : d.getDay(), dd = S.utc ? d.getUTCDate() : d.getDate();
  const mm = S.utc ? d.getUTCMonth() : d.getMonth(), yy = S.utc ? d.getUTCFullYear() : d.getFullYear();
  return `${DAYS[wd]} ${dd} ${MONTHS[mm]} ${yy}`;
}
function fmtFull(ts) { return ts == null ? '—' : `${fmtDay(ts)}, ${fmtTime(ts, true)} ${S.utc ? 'UTC' : tzLabel()}`; }
function fmtShort(ts) {
  const d = dt(ts); if (!d) return '';
  const dd = S.utc ? d.getUTCDate() : d.getDate(), mm = S.utc ? d.getUTCMonth() : d.getMonth();
  return `${dd} ${MONTHS[mm]}`;
}
function tzLabel() {
  const o = -new Date().getTimezoneOffset(), s = o >= 0 ? '+' : '-', a = Math.abs(o);
  return `UTC${s}${pad(Math.floor(a / 60))}:${pad(a % 60)}`;
}
function size(n) {
  if (n == null || isNaN(n)) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0; n = Number(n);
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return i === 0 ? `${n} B` : `${n.toFixed(n < 10 ? 1 : 0)} ${u[i]}`;
}
function dur(s) { s = Math.round(s || 0); if (s < 60) return `${s}s`; const m = Math.floor(s / 60); return m < 60 ? `${m}m ${pad(s % 60)}s` : `${Math.floor(m / 60)}h ${pad(m % 60)}m`; }
function initials(name) {
  const p = String(name || '?').replace(/[^\p{L}\p{N} ]/gu, ' ').trim().split(/\s+/).filter(Boolean);
  return ((p[0] || '?')[0] + (p.length > 1 ? p[p.length - 1][0] : '')).toUpperCase();
}
const AV = ['#f0b43c', '#6ea8ff', '#4fbf8b', '#e58fb5', '#b49cff', '#7fd4d9', '#f39b6d', '#c3d36a'];
function avColor(s) { let x = 0; for (const c of String(s || '')) x = (x * 31 + c.charCodeAt(0)) >>> 0; return AV[x % AV.length]; }
function avatar(name, sm) { return h('span', { class: 'avatar' + (sm ? ' sm' : ''), style: `background:${avColor(name)}`, 'aria-hidden': 'true' }, initials(name)); }
function toast(msg, error) {
  const t = $('#toast'); t.textContent = msg; t.className = 'toast' + (error ? ' error' : ''); t.hidden = false;
  clearTimeout(toast._t); toast._t = setTimeout(() => { t.hidden = true; }, error ? 6000 : 2600);
}
function snippet(text) { // \u0002 … \u0003 mark FTS hits
  const out = []; const parts = String(text || '').split(/(\u0002[^\u0003]*\u0003)/);
  for (const p of parts) out.push(p.startsWith('\u0002') ? h('mark', null, p.slice(1, -1)) : p);
  return out;
}
function spinner() { return h('span', { class: 'spinner', 'aria-label': 'Loading' }); }
function view() { return $('#view'); }
function mount(el) { const v = view(); v.replaceChildren(el); v.scrollTop = 0; }
function hasCase() { return !!(S.status && S.status.case && S.status.case.indexed && S.ov); }

// ------------------------------------------------------------------- frame
const NAV = [
  ['acquire', 'Acquire'], null, ['overview', 'Overview'], ['chats', 'Chats'], ['wa', 'WhatsApp'], ['calls', 'Calls'], ['persons', 'People across apps'], ['contacts', 'Contacts'],
  ['apps', 'Apps and coverage'], ['files', 'Files'], ['timeline', 'Timeline'], ['keywords', 'Keyword lists'], ['map', 'Locations'], null, ['bookmarks', 'Report'], ['integrity', 'Integrity'],
];
function renderNav() {
  const nav = $('#nav'); nav.replaceChildren();
  const c = S.ov && S.ov.counts;
  const counts = c ? { chats: c.messages, calls: c.calls, contacts: c.contacts, files: c.files, bookmarks: c.bookmarks } : {};
  const waArt = ((S.ov && S.ov.artifacts) || []).filter(a => /^whatsapp/.test(a.id) && !/not installed/.test(a.note || ''));
  if (waArt.length) counts.wa = waArt.reduce((n, a) => n + (a.records || 0), 0);
  for (const item of NAV) {
    if (!item) { nav.append(h('div', { class: 'nav-sep' })); continue; }
    const [id, label] = item;
    if (id === 'wa' && !waArt.length) continue;
    const disabled = id !== 'acquire' && !hasCase();
    nav.append(h('a', { class: 'nav-item', href: `#/${id}`, 'aria-current': S.route === id ? 'page' : null, 'aria-disabled': disabled ? 'true' : null },
      svg(ICON[id]), h('span', null, label), counts[id] != null ? h('span', { class: 'count' }, counts[id].toLocaleString()) : null));
    // Safari, Notes, Photos and the other artifact pages (artifacts.js), only those with records
    if (id === 'contacts' && hasCase() && typeof artNavItems === 'function') for (const [aid, alabel, n] of artNavItems()) {
      nav.append(h('a', { class: 'nav-item', href: `#/${aid}`, 'aria-current': S.route === aid ? 'page' : null },
        svg(AICON[aid]), h('span', null, alabel), h('span', { class: 'count' }, n.toLocaleString())));
    }
  }
  const st = S.status;
  const lib = st && st.library;
  $('#rail-foot').replaceChildren(
    h('div', null, `Orchard ${st ? st.version : ''}`),
    h('div', null, lib && lib.ok ? `Device library ${lib.version}` : 'Device library not installed'),
  );
}
function updateBackupBlock() {
  const btn = h('button', { class: 'btn primary', onclick: async () => {
    btn.disabled = true;
    try { const r = await api.post('/api/case/update-backup', {}); ACQ.job = r.job; ACQ.jobKind = 'update'; go('/acquire'); }
    catch (e) { toast(e.message, true); btn.disabled = false; }
  } }, 'Update the backup');
  return h('div', { class: 'wa-update' },
    h('p', { style: 'margin:8px 0 6px' }, h('strong', null, 'Turned WhatsApp’s encrypted chat backup off? '),
      'Open WhatsApp on the iPhone once, then either make a new acquisition into a new case (dependable; it takes as long as the first one), ',
      'or update this backup. An update asks the iPhone only for what changed, but the iPhone can decide to send everything again, so it may take just as long. ',
      'The original backup is not written to either way, and Orchard proves that afterwards.'),
    h('div', { class: 'row', style: 'gap:8px' }, h('a', { class: 'btn', href: '#/acquire' }, 'New acquisition'), btn));
}
function reindexCard(rx) {
  const pw = h('input', { class: 'input', type: 'password', autocomplete: 'off', 'aria-label': 'Backup password',
    placeholder: 'Backup password — leave empty to try every password Orchard has used' });
  const btn = h('button', { class: 'btn primary', onclick: async () => {
    btn.disabled = true;
    try {
      const r = await api.post('/api/case/reindex', { password: pw.value });
      ACQ.job = r.job; ACQ.jobKind = 'reindex'; go('/acquire');
    } catch (e) { toast(e.message, true); btn.disabled = false; }
  } }, 'Find the password and index');
  pw.addEventListener('keydown', e => { if (e.key === 'Enter') btn.click(); });
  return h('div', { class: 'warn-box', style: 'margin:0 0 16px;border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
    h('h3', { style: 'color:var(--amber)' }, 'The backup is in this case, but it is not indexed yet'),
    h('p', { style: 'margin:4px 0 10px' }, 'The acquisition and hashing are done. Only opening the encrypted backup failed',
      rx.error ? ` (${rx.error.replace(/^\w+: /, '')})` : '', '. Nothing needs to be acquired again and the iPhone is not needed. ',
      'Orchard first tries the password you type, then every password it has used in earlier cases.'),
    h('div', { class: 'row' }, pw, btn));
}
function devOf(ov) {
  const d = (ov && ov.meta && ov.meta.device) || {};
  if (d.ios_version || d.product_type) return d;
  const ev = (ov && ov.case && ov.case.evidence) || {};
  return ev.device || d;
}
function outcomeOf(ov) { return ((ov && ov.case && ov.case.evidence) || {}).outcome || null; }
function sealEl(stamp) {
  const ov = S.ov;
  if (!ov) return null;
  const oc = outcomeOf(ov);
  if (oc && !oc.ok) return h('span', { class: 'seal bad', title: 'Some acquisition steps failed. See Overview.' }, svg(ICON.integrity), 'Acquisition incomplete');
  const digest = ov.meta && ov.meta.evidence_digest;
  const chain = ov.audit && ov.audit.ok;
  if (!chain) return h('span', { class: 'seal bad' }, svg(ICON.integrity), 'Audit chain broken');
  if (!digest) return h('span', { class: 'seal open' }, svg(ICON.integrity), 'Hashing evidence');
  return h('span', { class: 'seal ok' + (stamp ? ' stamp' : ''), title: `Evidence hash list SHA-256 ${digest}` }, svg(ICON.check), 'Evidence sealed');
}
function renderTag(stamp) {
  const slot = $('#exhibit-tag');
  if (!S.ov) { slot.replaceChildren(h('span', { class: 'no-case' }, 'No case open')); return; }
  const m = S.ov.case || {}, d = devOf(S.ov);
  slot.replaceChildren(h('div', { class: 'exhibit', title: [m.exhibit ? `Exhibit ${m.exhibit}` : '', d.device_name || '', `Case ${m.case_number || ''}`].filter(Boolean).join(' · ') },
    h('span', { class: 'ex-id' }, m.exhibit ? `Exhibit ${m.exhibit}` : (m.case_number || 'Case')),
    h('span', { class: 'ex-dev' }, d.device_name || d.product_type || 'iPhone'),
    h('span', { class: 'ex-dim' }, `iOS ${d.ios_version || '?'}`),
    h('span', { class: 'ex-dim' }, m.case_number || ''),
    sealEl(stamp)));
}
function renderClock() {
  $('#clock-toggle').textContent = S.utc ? 'Times in UTC' : `Times in ${tzLabel()}`;
}

async function refreshStatus() {
  S.status = await api.get('/api/status');
  if (S.status.case && S.status.case.indexed) {
    const prevDigest = S.ov && S.ov.meta && S.ov.meta.evidence_digest;
    try { S.ov = await api.get('/api/case'); } catch { S.ov = null; }
    const nowDigest = S.ov && S.ov.meta && S.ov.meta.evidence_digest;
    renderTag(!prevDigest && !!nowDigest && refreshStatus.seen);
    refreshStatus.seen = true;
  } else { S.ov = null; renderTag(); }
  renderNav();
}

// ------------------------------------------------------------------ router
const ROUTES = {};
function go(path) { if (location.hash !== '#' + path) location.hash = path; else route(); }
async function route() {
  const raw = location.hash.replace(/^#/, '') || (hasCase() ? '/overview' : '/acquire');
  const [pathPart, query] = raw.split('?');
  const parts = pathPart.split('/').filter(Boolean);
  const name = parts[0] || 'acquire';
  S.route = name;
  renderNav();
  const params = new URLSearchParams(query || '');
  const fn = ROUTES[name] || ROUTES.acquire;
  if (name !== 'acquire' && !hasCase()) { go('/acquire'); return; }
  try { await fn(parts.slice(1).map(decodeURIComponent), params); }
  catch (e) { mount(h('div', { class: 'page' }, h('div', { class: 'panel' }, h('h2', null, 'Something went wrong'), h('p', { class: 'err' }, e.message)))); }
}

// ----------------------------------------------------------------- acquire
const ACQ = { tab: 'device', udid: null, probe: null, selection: new Set(), job: null, planVersion: '' };

ROUTES.acquire = async () => {
  if (ACQ.job) return renderJob();
  const page = h('div', { class: 'page' });
  page.append(h('div', { class: 'page-head' }, h('div', null,
    h('h1', null, 'Acquire an iPhone'),
    h('p', { class: 'lede' }, 'Connect an unlocked iPhone with a USB cable and tap Trust on it. Orchard reads the iOS version, tests which extraction services answer, and lists what can be taken.'))));
  const tabs = h('div', { class: 'tabs', role: 'tablist' });
  for (const [id, label] of [['device', 'Connected iPhone'], ['backup', 'Open an existing backup'], ['cases', 'Recent cases']]) {
    tabs.append(h('button', { class: 'tab', role: 'tab', 'aria-selected': ACQ.tab === id ? 'true' : 'false', onclick: () => { ACQ.tab = id; ROUTES.acquire(); } }, label));
  }
  page.append(tabs);
  const body = h('div');
  page.append(body);
  mount(page);
  if (ACQ.tab === 'device') return renderDeviceTab(body);
  if (ACQ.tab === 'backup') return renderBackupTab(body);
  return renderCasesTab(body);
};

async function renderDeviceTab(body) {
  const left = h('div', { class: 'panel' });
  const right = h('div');
  body.append(h('div', { class: 'acq' }, left, right));
  left.append(h('div', { class: 'row' }, h('h2', { class: 'grow', style: 'margin:0' }, 'Devices'),
    h('button', { class: 'btn small ghost', onclick: () => renderDeviceTab(clear(body)) }, svg(ICON.refresh), 'Refresh')));
  const list = h('div', { class: 'dev-list', style: 'margin-top:12px' }, h('div', { class: 'muted' }, spinner(), ' Looking for iPhones…'));
  left.append(list);
  left.append(h('div', { class: 'section-title' }, 'No phone here yet? See what an iOS version allows'));
  const vin = h('input', { class: 'input', placeholder: 'iOS version, e.g. 17.5', value: ACQ.planVersion, 'aria-label': 'iOS version' });
  left.append(h('div', { class: 'row' }, vin, h('button', { class: 'btn', onclick: async () => {
    ACQ.planVersion = vin.value.trim(); ACQ.udid = null;
    const r = await api.get('/api/plan?ios=' + enc(ACQ.planVersion));
    renderPlanOnly(right, r.plan);
  } }, 'Show')));
  let devs;
  try { devs = await api.get('/api/devices'); } catch (e) { list.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  list.replaceChildren();
  if (devs.error) list.append(h('p', { class: 'err' }, devs.error));
  if (devs.library && !devs.library.ok) {
    list.append(h('div', { class: 'warn-box', style: 'margin:0 0 8px' }, h('h3', null, 'Device library not installed'),
      h('p', { style: 'margin:4px 0 0' }, devs.library.fix)));
  }
  if (!devs.devices.length) list.append(h('p', { class: 'muted' }, 'No iPhone found. Check the cable, unlock the phone and tap Trust.'));
  for (const d of devs.devices) {
    list.append(h('button', { class: 'dev', 'aria-pressed': ACQ.udid === d.udid ? 'true' : 'false', onclick: () => probeDevice(d.udid, right, list) },
      h('span', { class: 'phone-glyph', 'aria-hidden': 'true' }),
      h('span', { class: 'grow' }, h('div', { style: 'font-weight:600' }, d.demo ? 'Demo iPhone' : 'iPhone'),
        h('div', { class: 'mono faint' }, d.udid)),
      d.demo ? h('span', { class: 'badge warn' }, 'Simulated') : h('span', { class: 'badge dim' }, d.connection)));
  }
  if (ACQ.probe && ACQ.udid) renderProbe(right, ACQ.probe);
  else right.append(h('div', { class: 'panel empty' }, h('h2', null, 'Choose a device'), h('p', null, 'Its details and an acquisition checklist appear here.')));
}
function clear(el) { el.replaceChildren(); return el; }

async function probeDevice(udid, right, list) {
  ACQ.udid = udid;
  clearTimeout(ACQ.probeTimer);
  const token = (ACQ.probeToken = (ACQ.probeToken || 0) + 1);
  for (const b of list.querySelectorAll('.dev')) b.setAttribute('aria-pressed', b.textContent.includes(udid) ? 'true' : 'false');
  const steps = h('div', { class: 'steps' });
  const hint = h('p', { class: 'muted', style: 'margin:12px 0 0' });
  right.replaceChildren(h('div', { class: 'panel' }, h('h2', null, 'Reading the iPhone'), steps, hint));
  let job;
  try { job = (await api.post('/api/devices/probe', { udid })).job; }
  catch (e) { right.replaceChildren(h('div', { class: 'panel' }, h('h2', null, 'Could not read this iPhone'), h('p', { class: 'err' }, e.message))); return; }
  const t0 = Date.now();
  const tick = async () => {
    if (token !== ACQ.probeToken) return; // another device was chosen
    let j;
    try { j = await api.get(`/api/jobs/${job}`); } catch (e) { hint.textContent = e.message; return; }
    const now = Date.now() / 1000;
    steps.replaceChildren(...j.steps.map(s => h('div', { class: `step ${s.status}` }, h('span', { class: 's-ico' }),
      h('div', null, h('div', { style: 'font-weight:550' }, s.label), s.error ? h('div', { class: 'err', style: 'font-size:12.5px' }, s.error) : null),
      h('div', { class: 'muted num', style: 'font-size:12.5px' },
        s.status === 'running' && s.started ? `${Math.max(0, Math.round(now - s.started))} s` : s.seconds != null ? `${s.seconds} s` : s.status === 'pending' ? 'Waiting' : ''))));
    const running = j.steps.find(s => s.status === 'running');
    const waited = running && running.started ? now - running.started : 0;
    if (j.attention) { hint.replaceChildren(h('span', { class: 'unlock-alert', style: 'margin:0' }, h('span', { class: 'ua-lock' }, svg(ICON.lock)), h('span', null, h('strong', null, 'Unlock the iPhone'), h('div', null, j.attention)))); }
    else if (running && running.id === 'connect' && waited > 8) hint.textContent = 'Look at the iPhone: unlock it, and if it asks “Trust this computer?”, tap Trust and enter the passcode. Orchard waits up to 75 seconds.';
    else if (running && running.id === 'apps' && waited > 10) hint.textContent = 'Phones with many apps take longer here. Orchard waits up to 60 seconds.';
    else hint.textContent = `Working for ${Math.round((Date.now() - t0) / 1000)} s. Each step also prints in the terminal window running Orchard.`;
    if (j.status === 'running') { ACQ.probeTimer = setTimeout(tick, 400); return; }
    if (j.status === 'error') {
      right.replaceChildren(h('div', { class: 'panel' }, h('h2', null, 'Could not read this iPhone'), steps,
        h('p', { class: 'err', style: 'margin-top:12px' }, j.error),
        h('p', { class: 'muted' }, 'Unlock the phone, keep the screen on, tap Trust and enter the passcode if asked, then choose the device again. If it keeps failing, unplug and replug the cable.'),
        h('button', { class: 'btn', onclick: () => probeDevice(udid, right, list) }, svg(ICON.refresh), 'Try again')));
      return;
    }
    ACQ.probe = j.result;
    ACQ.selection = new Set(ACQ.probe.plan.filter(i => i.default).map(i => i.id));
    renderProbe(right, ACQ.probe);
  };
  tick();
}

function renderPlanOnly(right, plan) {
  right.replaceChildren(h('div', { class: 'panel' },
    h('h2', null, `What iOS ${ACQ.planVersion || '(any version)'} usually allows`),
    h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Expected options for this version. With the phone connected, Orchard tests each service for real.'),
    h('div', { class: 'checklist' }, plan.map(i => checkRow(i, false)))));
}

function checkRow(item, interactive) {
  const unavailable = item.status === 'unavailable';
  const on = interactive && ACQ.selection.has(item.id);
  const cb = h('input', { type: 'checkbox', checked: on, disabled: !interactive || unavailable || item.required, 'aria-label': item.label });
  const row = h('label', { class: 'check' + (on ? ' on' : '') + (unavailable ? ' unavailable' : '') }, cb,
    h('div', null,
      h('div', { class: 'c-title' }, item.label,
        item.recommended ? h('span', { class: 'badge ok' }, 'Recommended') : null,
        item.status === 'action' ? h('span', { class: 'badge warn' }, 'Needs a step on the phone') : null,
        unavailable ? h('span', { class: 'badge bad' }, 'Not available') : null,
        item.required ? h('span', { class: 'badge dim' }, 'Always taken') : null),
      item.gives ? h('div', { class: 'c-gives' }, item.gives) : null,
      item.missing ? h('div', { class: 'c-missing' }, 'Not included: ' + item.missing) : null,
      item.note ? h('div', { class: 'c-note' }, item.note) : null),
    h('div', { class: 'c-size' }, item.estimate_bytes ? `up to ${size(item.estimate_bytes)}` : ''));
  if (interactive) cb.addEventListener('change', () => {
    if (cb.checked) ACQ.selection.add(item.id); else ACQ.selection.delete(item.id);
    row.classList.toggle('on', cb.checked);
    if (ACQ.onSelection) ACQ.onSelection();
  });
  return row;
}

function renderProbe(right, p) {
  const i = p.info;
  const card = h('div', { class: 'panel' });
  card.append(h('div', { class: 'devcard' },
    h('div', { class: 'big-tag' },
      h('div', { class: 't-model' }, modelName(i.product_type)),
      h('div', { class: 't-ios' }, `iOS ${i.ios_version || '?'} (${i.build || '?'})`),
      h('div', { class: 't-name' }, i.device_name || '')),
    h('dl', { class: 'kv' },
      h('dt', null, 'Serial'), h('dd', { class: 'mono' }, i.serial || '—'),
      h('dt', null, 'IMEI'), h('dd', { class: 'mono' }, i.imei || '—'),
      h('dt', null, 'Phone number'), h('dd', null, i.phone_number || '—'),
      h('dt', null, 'Backup encryption'), h('dd', null, i.will_encrypt ? h('span', { class: 'badge warn' }, p.leftover ? 'On — set by Orchard, will be removed' : 'On — password needed') : h('span', { class: 'badge dim' }, 'Off')),
      h('dt', null, 'Storage used'), h('dd', null, i.data_used ? `${size(i.data_used)} of ${size(i.data_capacity)}` : '—'),
      h('dt', null, 'Free space here'), h('dd', null, size(p.free_space)))));
  if (p.leftover) {
    card.append(h('div', { class: 'warn-box', style: 'border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
      h('h3', { style: 'color:var(--amber)' }, 'Backup encryption is on because of an earlier Orchard run'),
      h('p', { style: 'margin:4px 0 0' }, `Orchard set a temporary backup password during ${p.leftover.cases[0]} and could not remove it. `,
        'You do not need a password: Orchard knows it from that case’s audit log, removes it before the backup, and records that in both cases. The iPhone may ask for its passcode.')));
  }
  if (p.warnings.length) {
    card.append(h('div', { class: 'warn-box' },
      h('h3', null, `${p.warnings.length} installed app${p.warnings.length > 1 ? 's keep' : ' keeps'} data out of any backup`),
      h('ul', null, p.warnings.map(w => h('li', null, h('strong', null, w.name), ` — ${w.note} `, w.alt ? h('span', { class: 'muted' }, `Other sources: ${w.alt}`) : null)))));
  }
  const items = h('div', { class: 'panel' }, h('h2', null, 'Choose what to take'), h('div', { class: 'checklist' }, p.plan.map(it => checkRow(it, true))));
  const backupItem = p.plan.find(x => x.id === 'backup');
  const pwMode = backupItem && backupItem.options.password_mode;
  const needPw = pwMode === 'known' && !p.leftover;
  const pw = h('input', { class: 'input', type: 'password', placeholder: needPw ? 'Backup password set on this iPhone' : p.leftover ? 'Not needed — Orchard removes its leftover password first' : 'Leave empty to generate one', autocomplete: 'off', 'aria-label': 'Backup password' });
  pw.addEventListener('input', () => pw.classList.remove('invalid'));
  items.append(h('div', { class: 'section-title' }, needPw ? 'Backup password (required — this iPhone already encrypts backups)' : p.leftover ? 'Backup password' : 'Temporary backup password (optional)'), pw);
  const shared = (p.plan.find(x => x.id === 'shared_docs') || { options: {} }).options.apps || [];
  const appSel = new Set(shared);
  if (shared.length) {
    items.append(h('div', { class: 'section-title' }, 'Apps whose shared files will be copied'),
      h('div', { class: 'chips' }, shared.map(b => {
        const a = p.apps.find(x => x.bundle_id === b) || { name: b };
        const c = h('button', { class: 'chip', 'aria-pressed': 'true', onclick: () => { const on = c.getAttribute('aria-pressed') === 'true'; c.setAttribute('aria-pressed', on ? 'false' : 'true'); on ? appSel.delete(b) : appSel.add(b); } }, a.name);
        return c;
      })));
  }
  const appsPanel = h('div', { class: 'panel' }, h('h2', null, `Installed apps (${p.apps.length})`),
    h('table', { class: 'table' }, h('thead', null, h('tr', null, h('th', null, 'App'), h('th', null, 'Version'), h('th', null, 'Expected in backup'))),
      h('tbody', null, p.apps.map(a => h('tr', null,
        h('td', null, h('div', null, a.name), h('div', { class: 'mono faint' }, a.bundle_id)),
        h('td', null, a.version || '—'),
        h('td', null, a.expected === 'excluded' ? h('span', { class: 'badge bad' }, 'No — excluded by the app') : a.expected === 'included' ? h('span', { class: 'badge ok' }, 'Yes') : h('span', { class: 'badge dim' }, 'Measured after backup')))))));
  const ci = { num: h('input', { class: 'input', placeholder: 'e.g. ETH-2026-041' }), ex: h('input', { class: 'input', placeholder: 'e.g. A1' }),
    who: h('input', { class: 'input', placeholder: 'Your name' }), notes: h('textarea', { class: 'input', placeholder: 'Seizure details, condition of the device, authority' }) };
  const folder = h('input', { class: 'input mono', placeholder: p.cases_root || 'Default case folder', value: ACQ.casesRoot || '', spellcheck: 'false' });
  const spaceBox = h('div', { class: 'space-box', 'aria-live': 'polite' });
  let spaceTimer = null, lastSpace = null;
  const refreshSpace = () => {
    clearTimeout(spaceTimer);
    spaceTimer = setTimeout(async () => {
      let r;
      try { r = await api.post('/api/space', { path: folder.value.trim(), selection: [...ACQ.selection], data_used: i.data_used, photo_usage: i.photo_usage }); }
      catch (e) { spaceBox.replaceChildren(h('span', { class: 'err' }, e.message)); return; }
      lastSpace = r;
      if (r.error) { spaceBox.className = 'space-box bad'; spaceBox.replaceChildren(r.error); return; }
      const dbl = ACQ.selection.has('backup') && ACQ.selection.has('media');
      const pct = Math.min(100, Math.round(100 * r.need / Math.max(1, r.free)));
      spaceBox.className = 'space-box ' + (r.free < r.reserve + 512 * 1024 * 1024 ? 'bad' : r.tight ? 'warn' : 'ok');
      spaceBox.replaceChildren(
        h('div', { class: 'sb-line' }, h('strong', null, `${size(r.free)} free`), h('span', { class: 'muted' }, ` on the drive holding ${r.path}${r.exists ? '' : ' (will be created)'}`)),
        h('div', { class: 'bar' }, h('i', { style: `width:${pct}%` })),
        h('div', { class: 'sb-line' }, `This selection may need up to ${size(r.need)}`, r.unknown.length ? ` plus the Media folder (its size is only known once copied)` : '', '.'),
        r.free < r.reserve + 512 * 1024 * 1024 ? h('p', null, 'Not enough space to start. Choose a folder on a bigger drive.') :
        r.tight ? h('p', null, 'This may not fit. Orchard will run the backup first so the chats are safe, and stop any later step before the drive is full. A bigger drive avoids that.') : '',
        dbl ? h('p', { class: 'muted' }, 'Photos are stored twice when both Media folder and the backup are chosen: an iTunes backup already contains the Camera Roll (unless iCloud Photos is on). Untick Media folder to save space, or keep it for the originals with their file-system times.') : '');
    }, 250);
  };
  ACQ.onSelection = refreshSpace;
  folder.addEventListener('input', () => { ACQ.casesRoot = folder.value.trim(); refreshSpace(); });
  refreshSpace();
  const start = h('button', { class: 'btn primary big', onclick: async () => {
    if (lastSpace && !lastSpace.error && lastSpace.free < lastSpace.reserve + 512 * 1024 * 1024) { toast('Not enough free space on that drive. Choose another folder.', true); return; }
    if (needPw && ACQ.selection.has('backup') && !pw.value) {
      pw.classList.add('invalid'); pw.scrollIntoView({ block: 'center' }); pw.focus();
      toast('This iPhone already encrypts its backups. Enter its backup password, or untick Encrypted backup.', true); return;
    }
    start.disabled = true;
    try {
      const r = await api.post('/api/acquire', { udid: ACQ.udid, cases_root: folder.value.trim() || null,
        case: { case_number: ci.num.value.trim(), exhibit: ci.ex.value.trim(), examiner: ci.who.value.trim(), notes: ci.notes.value.trim() },
        selection: [...ACQ.selection], options: { password_mode: pwMode, backup_password: pw.value || null, shared_apps: [...appSel] } });
      ACQ.job = r.job; renderJob();
    } catch (e) { toast(e.message, true); start.disabled = false; }
  } }, 'Start acquisition');
  const casePanel = h('div', { class: 'panel' }, h('h2', null, 'Case details'),
    h('div', { class: 'grid2' }, field('Case number', ci.num), field('Exhibit', ci.ex)),
    h('div', { style: 'margin-top:12px' }, field('Examiner', ci.who)),
    h('div', { style: 'margin-top:12px' }, field('Notes', ci.notes)),
    h('div', { style: 'margin-top:12px' }, field('Save the case in', folder)), spaceBox,
    h('div', { class: 'warn-box', style: 'margin-top:16px;border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
      h('h3', { style: 'color:var(--amber)' }, 'Before you start'),
      h('p', { style: 'margin:4px 0 0' }, 'On the iPhone, set Settings › Display & Brightness › Auto-Lock to Never, and keep it on charge. A locked iPhone refuses every extraction service. If it locks anyway, Orchard pauses and waits up to 3 minutes for you to unlock it. Note the Auto-Lock change in your case notes.')),
    h('div', { class: 'row', style: 'margin-top:18px' }, start, h('span', { class: 'muted' }, 'Keep the iPhone unlocked and connected until it finishes.')));
  right.replaceChildren(card, items, casePanel, appsPanel);
}
// Column headings sort the rows shown (click, Enter or Space; again to reverse). A cell sorts by its data-sort
// (times, sizes, durations), else as a number when the whole column is numeric, else as text. Blanks go last.
function sortable(table) {
  const ths = [...table.tHead.rows[0].cells];
  ths.forEach((th, i) => {
    if (!th.textContent.trim()) return;
    th.classList.add('sortable'); th.tabIndex = 0; th.setAttribute('aria-sort', 'none'); th.title = 'Sort by this column';
    const run = () => {
      const asc = th.getAttribute('aria-sort') !== 'ascending';
      for (const x of ths) if (x.hasAttribute('aria-sort')) x.setAttribute('aria-sort', 'none');
      th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
      const body = table.tBodies[0];
      if (body._more) body._more(); // rows still waiting (fillRows) are sorted too
      const key = r => {
        const c = r.cells[i], d = c.dataset.sort != null ? c : c.querySelector('[data-sort]');
        if (d) return d.dataset.sort === '' ? null : Number(d.dataset.sort);
        const t = c.textContent.trim(); return t === '' || t === '—' ? null : t;
      };
      const ks = [...body.rows].filter(r => r.cells.length === ths.length).map(r => [r, key(r)]);
      const num = ks.every(([, k]) => k === null || typeof k === 'number' || /^-?[\d,]+(\.\d+)?$/.test(k));
      const val = k => k === null ? null : num ? Number(String(k).replace(/,/g, '')) : String(k);
      ks.sort((a, b) => {
        const x = val(a[1]), y = val(b[1]);
        if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
        const c = num ? x - y : x.localeCompare(y, undefined, { numeric: true, sensitivity: 'base' });
        return asc ? c : -c;
      });
      body.append(...ks.map(([r]) => r));
    };
    th.addEventListener('click', run);
    th.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); run(); } });
  });
  return table;
}
function unsorted(table) { for (const th of table.tHead.rows[0].cells) if (th.hasAttribute('aria-sort')) th.setAttribute('aria-sort', 'none'); }
/* Long lists: the first rows go in at once, the rest as the reader scrolls towards them (laying out a table of
   30,000 rows froze the page for seconds). Sorting puts every row in first (sortable). */
function fillRows(body, items, row, first = 300) {
  if (body._io) body._io.disconnect();
  const tok = body._fill = {};
  body._io = null; body._more = null;
  let i = Math.min(first, items.length), io = null, tries = 0;
  body.replaceChildren(...items.slice(0, i).map(row));
  if (i >= items.length) return;
  const more = n => {
    if (io) io.disconnect();
    const end = Math.min(items.length, i + n);
    body.append(...items.slice(i, end).map(row)); i = end;
    if (i < items.length) watch(); else body._io = body._more = null;
  };
  const scroller = () => { for (let p = body.parentElement; p; p = p.parentElement) if (p.scrollHeight > p.clientHeight && /auto|scroll/.test(getComputedStyle(p).overflowY)) return p; return null; };
  const watch = () => {
    if (body._fill !== tok || i >= items.length) return; // the list was drawn again, or is complete
    if (!io && !body.isConnected && tries++ < 120) { requestAnimationFrame(watch); return; } // not on the page yet
    if (!io) io = body._io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) more(500); }, { root: body.isConnected ? scroller() : null, rootMargin: '0px 0px 2400px 0px' });
    io.observe(body.lastElementChild);
  };
  body._more = () => more(items.length);
  watch();
}
function field(label, input) { const id = 'f' + Math.random().toString(36).slice(2); input.id = id; return h('div', { class: 'field' }, h('label', { for: id }, label), input); }
const MODELS = { 'iPhone15,2': 'iPhone 14 Pro', 'iPhone15,3': 'iPhone 14 Pro Max', 'iPhone14,7': 'iPhone 14', 'iPhone14,8': 'iPhone 14 Plus',
  'iPhone15,4': 'iPhone 15', 'iPhone15,5': 'iPhone 15 Plus', 'iPhone16,1': 'iPhone 15 Pro', 'iPhone16,2': 'iPhone 15 Pro Max',
  'iPhone17,1': 'iPhone 16 Pro', 'iPhone17,2': 'iPhone 16 Pro Max', 'iPhone17,3': 'iPhone 16', 'iPhone17,4': 'iPhone 16 Plus', 'iPhone17,5': 'iPhone 16e',
  'iPhone14,5': 'iPhone 13', 'iPhone14,2': 'iPhone 13 Pro', 'iPhone14,3': 'iPhone 13 Pro Max', 'iPhone14,4': 'iPhone 13 mini',
  'iPhone13,2': 'iPhone 12', 'iPhone13,3': 'iPhone 12 Pro', 'iPhone13,4': 'iPhone 12 Pro Max', 'iPhone13,1': 'iPhone 12 mini',
  'iPhone12,1': 'iPhone 11', 'iPhone12,3': 'iPhone 11 Pro', 'iPhone12,5': 'iPhone 11 Pro Max', 'iPhone14,6': 'iPhone SE (3rd gen)', 'iPhone12,8': 'iPhone SE (2nd gen)' };
function modelName(pt) { return MODELS[pt] || pt || 'iPhone'; }

async function renderJob() {
  const page = h('div', { class: 'page' });
  const offline = ACQ.jobKind === 'reindex';
  const head = h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Working…'), h('p', { class: 'lede' }, offline
    ? 'Reading the backup that is already in the case. The iPhone is not needed and the evidence files are not changed.'
    : ACQ.jobKind === 'update'
      ? 'Asking the iPhone only for what changed since the case’s backup. Keep it unlocked and connected. The original backup is never written to; Orchard checks it file by file afterwards.'
      : 'Keep the iPhone unlocked and connected. Every step is hashed and written to the audit log.')));
  const bar = h('div', { class: 'bar big' }, h('i', { style: 'width:0%' }));
  const msg = h('div', { class: 'muted', style: 'margin-top:8px' }, 'Starting…');
  const steps = h('div', { class: 'steps' });
  const alert = h('div', { class: 'unlock-alert', role: 'alert', hidden: true },
    h('div', { class: 'ua-lock' }, svg(ICON.lock || ICON.integrity)), h('div', null, h('strong', null, 'Unlock the iPhone'), h('div', { class: 'ua-msg' })));
  const log = h('div', { class: 'log', role: 'log' });
  const foot = h('div', { class: 'row', style: 'margin-top:16px' });
  page.append(head, alert, h('div', { class: 'panel' }, bar, msg), h('div', { class: 'panel' }, steps, log, foot));
  mount(page);
  let since = 0;
  const tick = async () => {
    let j;
    try { j = await api.get(`/api/jobs/${ACQ.job}?since=${since}`); } catch (e) { msg.textContent = e.message; return; }
    since = j.log_total;
    bar.firstChild.style.width = `${Math.round(j.progress * 100)}%`;
    msg.textContent = `${Math.round(j.progress * 100)}% · ${j.message}`;
    alert.hidden = !(j.status === 'running' && j.attention);
    if (!alert.hidden) alert.querySelector('.ua-msg').textContent = j.attention;
    steps.replaceChildren(...j.steps.map(s => {
      const bits = [];
      if (s.status === 'running') {
        if (s.progress != null) bits.push(`${Math.round(s.progress * 100)}%`);
        if (s.bytes) bits.push(size(s.bytes));
        if (s.rate) bits.push(`${size(s.rate)}/s`);
        if (s.eta != null) bits.push(`about ${dur(s.eta)} left`);
        else if (s.elapsed != null) bits.push(dur(s.elapsed));
      }
      const right = s.status === 'running' ? bits.join(' · ') : (s.summary ? s.summary + (s.elapsed != null ? ` · ${dur(s.elapsed)}` : '') : (s.status === 'pending' ? 'Waiting' : ''));
      return h('div', { class: `step ${s.status}` }, h('span', { class: 's-ico' }),
        h('div', null, h('div', { style: 'font-weight:550' }, s.label), s.status === 'running' && s.progress != null ? h('div', { class: 'bar' }, h('i', { style: `width:${Math.round(s.progress * 100)}%` })) : null,
          s.error ? h('div', { class: 'err', style: 'font-size:12.5px' }, s.error) : null,
          s.status === 'error' && s.summary ? h('div', { class: 'muted', style: 'font-size:12.5px' }, `Kept and hashed: ${s.summary}`) : null,
          s.status === 'running' && s.note ? h('div', { class: 'muted', style: 'font-size:12.5px' }, s.note) : null),
        h('div', { class: 'muted num', style: 'font-size:12.5px;text-align:right' }, right));
    }));
    for (const l of j.log) log.append(h('div', { class: l.level }, `${l.ts.slice(11, 19)}  ${l.msg}`));
    log.scrollTop = log.scrollHeight;
    if (j.status === 'running') { ACQ.timer = setTimeout(tick, 450); return; }
    head.querySelector('h1').textContent = j.status === 'done' ? (j.result && j.result.ok === false ? 'Finished with errors' : 'Done') : 'Stopped';
    head.querySelector('.lede').textContent = j.status === 'done' ? 'Everything acquired is hashed and listed in evidence_hashes.csv. The audit log records each step.' : 'See the log below for what went wrong.';
    if (j.error) log.append(h('div', { class: 'error' }, j.error));
    ACQ.job = null;
    await refreshStatus();
    const backupStep = j.steps.find(s => s.id === 'backup');
    const failed = j.steps.filter(s => s.status === 'error');
    if (failed.length) foot.before(h('div', { class: 'warn-box', style: 'margin-top:14px' }, h('h3', null, `${failed.length} step${failed.length > 1 ? 's' : ''} failed`),
      h('ul', null, failed.map(s => h('li', null, h('strong', null, s.label), ' — ', s.error || 'failed'))),
      (() => { const hints = [...new Set(failed.map(s => s.hint).filter(Boolean))];
        return hints.length ? hints.map(t => h('p', { style: 'margin:6px 0 0' }, h('strong', null, 'What to do: '), t))
          : h('p', { style: 'margin:6px 0 0' }, 'Run python -m orchard why for a plain summary of what went wrong.'); })()));
    const again = h('button', { class: 'btn' + (backupStep && backupStep.status === 'error' ? ' primary' : ''), onclick: () => { ACQ.probe = null; go('/acquire'); ROUTES.acquire(); } }, backupStep && backupStep.status === 'error' ? 'Try again' : 'Back to devices');
    const indexFailed = j.steps.some(s => (s.id === 'index' || s.id === 'password') && s.status === 'error');
    ACQ.jobKind = null;
    const open = hasCase() ? h('button', { class: 'btn' + (backupStep && backupStep.status === 'error' ? '' : ' primary'), onclick: () => go('/overview') },
      indexFailed ? 'Open the case and enter the password' : 'Open the case') : null;
    foot.append(...(backupStep && backupStep.status === 'error' ? [again, open] : [open, again]).filter(Boolean));
  };
  tick();
}

function renderBackupTab(body) {
  const path = h('input', { class: 'input mono', placeholder: 'Folder of the backup (named after the device UDID)' });
  const pw = h('input', { class: 'input', type: 'password', placeholder: 'Only for encrypted backups', autocomplete: 'off' });
  const info = h('div');
  const ci = { num: h('input', { class: 'input' }), ex: h('input', { class: 'input' }), who: h('input', { class: 'input' }) };
  const insp = h('button', { class: 'btn', onclick: async () => {
    info.replaceChildren(spinner());
    try {
      const r = await api.post('/api/backups/inspect', { path: path.value.trim() });
      const d = r.device;
      info.replaceChildren(h('dl', { class: 'kv', style: 'margin-top:14px' },
        h('dt', null, 'Device'), h('dd', null, `${d.device_name || ''} — ${modelName(d.product_type)}`),
        h('dt', null, 'iOS'), h('dd', null, `${d.ios_version || '?'} (${d.build || '?'})`),
        h('dt', null, 'Backup taken'), h('dd', null, fmtFull(d.last_backup)),
        h('dt', null, 'Encrypted'), h('dd', null, r.encrypted ? h('span', { class: 'badge warn' }, 'Yes — enter the password') : h('span', { class: 'badge dim' }, 'No (call history, Safari and Health will be missing)')),
        h('dt', null, 'Folder'), h('dd', { class: 'mono' }, r.root)));
    } catch (e) { info.replaceChildren(h('p', { class: 'err' }, e.message)); }
  } }, 'Check backup');
  const open = h('button', { class: 'btn primary big', onclick: async () => {
    open.disabled = true;
    try {
      const r = await api.post('/api/backups/open', { path: path.value.trim(), password: pw.value || null,
        case: { case_number: ci.num.value.trim(), exhibit: ci.ex.value.trim(), examiner: ci.who.value.trim() } });
      ACQ.job = r.job; renderJob();
    } catch (e) { toast(e.message, true); open.disabled = false; }
  } }, 'Open and parse');
  body.append(h('div', { class: 'split' },
    h('div', { class: 'panel' }, h('h2', null, 'Backup'),
      h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Orchard reads the backup where it is and never writes into it. Work from a verified copy where you can.'),
      field('Backup folder', path), h('div', { style: 'margin-top:12px' }, field('Backup password', pw)),
      h('div', { class: 'row', style: 'margin-top:14px' }, insp), info),
    h('div', { class: 'panel' }, h('h2', null, 'Case details'),
      h('div', { class: 'grid2' }, field('Case number', ci.num), field('Exhibit', ci.ex)),
      h('div', { style: 'margin-top:12px' }, field('Examiner', ci.who)),
      h('div', { class: 'row', style: 'margin-top:18px' }, open))));
}

async function renderCasesTab(body) {
  const r = await api.get('/api/cases');
  if (!r.cases.length) { body.append(h('div', { class: 'panel empty' }, h('h2', null, 'No cases yet'), h('p', null, 'Cases you acquire or open appear here.'))); return; }
  body.append(h('div', { class: 'panel' }, sortable(h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'Case'), h('th', null, 'Exhibit'), h('th', null, 'Device'), h('th', null, 'Examiner'), h('th', null, 'Created'), h('th', null, ''))),
    h('tbody', null, r.cases.map(c => {
      const dev = (c.meta.evidence && c.meta.evidence.device) || {};
      return h('tr', { class: 'clickable', onclick: async () => { await api.post('/api/cases/open', { folder: c.folder }); await refreshStatus(); go('/overview'); } },
        h('td', null, h('strong', null, c.meta.case_number || c.name)), h('td', null, c.meta.exhibit || '—'),
        h('td', null, `${dev.device_name || ''} ${dev.ios_version ? '· iOS ' + dev.ios_version : ''}`),
        h('td', null, c.meta.examiner || '—'), h('td', { 'data-sort': c.meta.created ? Date.parse(c.meta.created) / 1000 : '' }, c.meta.created ? fmtFull(Date.parse(c.meta.created) / 1000) : '—'),
        h('td', null, c.indexed ? h('span', { class: 'badge ok' }, 'Ready') : h('span', { class: 'badge dim' }, 'Not indexed')));
    }))))));
}

// ---------------------------------------------------------------- overview
ROUTES.overview = async () => {
  await refreshStatus();
  const ov = S.ov, c = ov.counts, d = devOf(ov), m = ov.case || {};
  const page = h('div', { class: 'page' });
  const oc = outcomeOf(ov);
  page.append(h('div', { class: 'page-head' }, h('div', null,
    h('h1', null, `${modelName(d.product_type)} · ${d.device_name || 'iPhone'}`),
    h('p', { class: 'lede' }, `Case ${m.case_number || '—'}${m.exhibit ? ', exhibit ' + m.exhibit : ''}. ` + ((ov.reindex || {}).needed ? 'Backup acquired, not indexed yet.' : `Backup from ${fmtFull(d.last_backup)}, ${d.encrypted ? 'encrypted' : 'not encrypted'}.`),
      ov.case && ov.case.evidence && ov.case.evidence.demo ? ' This case uses simulated demo data.' : '')),
    h('button', { class: 'btn', onclick: () => go('/bookmarks') }, 'Report')));
  if (oc && (oc.warnings || []).length) page.append(h('div', { class: 'warn-box', style: 'margin:0 0 16px' },
    h('h3', null, 'The iPhone was not put back as it was'), oc.warnings.map(w => h('p', { style: 'margin:6px 0 0' }, w))));
  for (const art of (ov.artifacts || []).filter(x => /^whatsapp/.test(x.id))) {
    if (art.status === 'parsed' && art.records > 0) continue;
    if (/not installed/.test(art.note || '')) continue;
    page.append(h('div', { class: 'warn-box', style: 'margin:0 0 16px;border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
      h('h3', { style: 'color:var(--amber)' }, `${art.label}: no chats could be read from this backup`),
      h('p', { style: 'margin:4px 0 0' }, art.note || 'The chat database was not found.'),
      /not in this backup/.test(art.note || '') ? updateBackupBlock() : null));
  }
  const rx = ov.reindex || {};
  if (rx.needed) page.append(reindexCard(rx));
  if (oc && !oc.ok && !(rx.needed && Object.entries(oc.steps || {}).every(([k, v]) => v.ok || k === 'index'))) {
    const failed = Object.entries(oc.steps || {}).filter(([, v]) => !v.ok);
    page.append(h('div', { class: 'warn-box', style: 'margin:0 0 16px' },
      h('h3', null, 'This acquisition did not complete'),
      h('ul', null, failed.map(([k, v]) => h('li', null, h('strong', null, STEP_LABEL[k] || k), ' — ', v.error || 'failed'))),
      [...new Set(failed.map(([, v]) => v.hint).filter(Boolean))].map(t => h('p', { style: 'margin:8px 0 0' }, h('strong', null, 'What to do: '), t)),
      h('p', { style: 'margin:8px 0 0', class: 'muted' }, 'Everything that did finish is kept and hashed in this case. For a text summary to share, run: python -m orchard why'),
      h('button', { class: 'btn primary', style: 'margin-top:10px', onclick: () => { ACQ.tab = 'device'; go('/acquire'); } }, 'Acquire again')));
  }
  const stat = (v, l, to) => h('button', { class: 'stat', onclick: () => go(to) }, h('div', { class: 'v' }, Number(v).toLocaleString()), h('div', { class: 'l' }, l));
  page.append(h('div', { class: 'stats' }, stat(c.messages, `messages in ${c.conversations} chats`, '/chats'), stat(c.calls, 'calls', '/calls'),
    stat(c.contacts, 'contacts', '/contacts'), stat(c.media, 'messages with media', '/chats'), stat(c.files, `files, ${size(c.bytes)}`, '/files')));

  const grid = h('div', { class: 'ov-grid', style: 'margin-top:16px' });
  // coverage: what is in, what is not
  const inItems = [], outItems = [];
  for (const s of ov.system) (s.status === 'present' ? inItems : outItems).push({ l: s.label, n: s.status === 'present' ? `${s.files} file${s.files === 1 ? '' : 's'}` : s.note, cls: s.status === 'present' ? 'ok' : s.status === 'needs_encrypted' ? 'warn' : 'bad' });
  for (const a of ov.apps) {
    if (a.verdict === 'present') inItems.push({ l: a.name, n: `${a.user_files} user files${a.parsed ? `, ${Number(a.chat_records).toLocaleString()} messages parsed` : (a.chat_status && a.chat_status !== 'parsed' ? ', chats not in this backup' : ', browse in Files')}`, cls: a.chat_status && !a.parsed ? 'warn' : 'ok' });
    else outItems.push({ l: a.name, n: [a.note, a.alt ? 'Other sources: ' + a.alt : ''].filter(Boolean).join(' '), cls: a.verdict === 'excluded' ? 'bad' : 'warn' });
  }
  const covItem = x => h('div', { class: 'cov-item' }, h('span', { class: 'dot ' + x.cls }), h('div', null, h('div', { class: 'ci-l' }, x.l), h('div', { class: 'ci-n' }, x.n)));
  grid.append(h('div', { class: 'panel span-7' }, h('h2', null, 'What this extraction contains'),
    h('div', { class: 'cov' }, h('div', { class: 'cov-col' }, h('h3', null, `In it (${inItems.length})`), inItems.length ? inItems.map(covItem) : h('p', { class: 'muted' }, 'None of the parts Orchard reads were found in this backup.')),
      h('div', { class: 'cov-col' }, h('h3', null, `Not in it (${outItems.length})`), outItems.map(covItem)))));
  // device + integrity
  grid.append(h('div', { class: 'panel span-5' }, h('h2', null, 'Device'),
    h('dl', { class: 'kv' }, h('dt', null, 'Model'), h('dd', null, `${modelName(d.product_type)} (${d.product_type || '?'})`),
      h('dt', null, 'iOS'), h('dd', null, `${d.ios_version || '?'} (${d.build || '?'})`), h('dt', null, 'Serial'), h('dd', { class: 'mono' }, d.serial || '—'),
      h('dt', null, 'IMEI'), h('dd', { class: 'mono' }, d.imei || '—'), h('dt', null, 'Phone number'), h('dd', null, d.phone_number || '—'),
      h('dt', null, 'UDID'), h('dd', { class: 'mono' }, d.udid || '—'), h('dt', null, 'Passcode set'), h('dd', null, d.passcode_set ? 'Yes' : d.passcode_set === false ? 'No' : '—')),
    h('h2', { style: 'margin-top:18px' }, 'Integrity'),
    h('dl', { class: 'kv' }, h('dt', null, 'Evidence'), h('dd', null, ov.meta.evidence_files ? `${Number(ov.meta.evidence_files).toLocaleString()} files hashed (MD5, SHA-256)` : 'Hashing…'),
      h('dt', null, 'Hash list'), h('dd', { class: 'mono' }, (ov.meta.evidence_digest || '—').slice(0, 32) + (ov.meta.evidence_digest ? '…' : '')),
      h('dt', null, 'Audit log'), h('dd', null, ov.audit.ok ? h('span', { class: 'badge ok' }, `${ov.audit.entries} entries, chain intact`) : h('span', { class: 'badge bad' }, 'Chain broken')))));
  // activity
  const act = h('div', { class: 'panel span-7' }, h('div', { class: 'row' }, h('h2', { class: 'grow', style: 'margin:0' }, 'Activity by day'),
    h('div', { class: 'legend' }, h('span', null, h('i', { style: 'background:var(--amber)' }), 'Messages'), h('span', null, h('i', { style: 'background:var(--blue)' }), 'Calls'))));
  act.append(activityChart(ov.days, ov.call_days));
  grid.append(act);
  grid.append(h('div', { class: 'panel span-5' }, h('h2', null, 'Busiest chats'), ov.top.map(t => h('div', { class: 'convrow', onclick: () => go(`/chats/${t.id}`) },
    avatar(t.title, true), h('div', { class: 'grow' }, h('div', { class: 'cr-t', style: 'font-weight:600' }, t.title), h('div', { class: 'muted', style: 'font-size:12.5px' }, `${t.app} · last ${fmtShort(t.last_ts)}`)),
    t.flagged_count ? h('span', { class: 'badge warn', title: 'Deleted, unsent, edited or recovered messages' }, `${t.flagged_count} flagged`) : null,
    h('span', { class: 'num muted' }, t.msg_count)))));
  grid.append(h('div', { class: 'panel span-12' }, h('h2', null, 'Parsed artifacts'), h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'Artifact'), h('th', null, 'Status'), h('th', { class: 'num' }, 'Records'), h('th', null, 'Note'))),
    h('tbody', null, ov.artifacts.map(a => h('tr', null, h('td', null, a.label), h('td', null, statusBadge(a.status)), h('td', { class: 'num' }, a.records), h('td', { class: 'muted' }, a.note || '')))))));
  page.append(grid);
  mount(page);
};
const STEP_LABEL = { device_info: 'Device details and app list', device_profile: 'Device profile', backup: 'Encrypted backup',
  media: 'Media folder', crash_logs: 'Crash and diagnostic logs', shared_docs: 'Files shared by apps', unified_logs: 'System logs',
  sysdiagnose: 'Sysdiagnose', hash: 'Hashing', index: 'Parse and index' };
function statusBadge(s) {
  const map = { parsed: ['ok', 'Parsed'], present: ['ok', 'Present'], needs_encrypted: ['warn', 'Needs encrypted backup'], missing: ['bad', 'Not present'], error: ['bad', 'Parser error'],
    excluded: ['bad', 'Not in backup by design'], settings_only: ['warn', 'Settings only'], none: ['warn', 'Nothing backed up'],
    unsupported: ['warn', 'Not read yet'] };
  const [c, l] = map[s] || ['dim', s];
  return h('span', { class: 'badge ' + c }, l);
}
function activityChart(days, callDays) {
  const all = new Map();
  for (const d of days) all.set(d.day, { m: d.n, c: 0 });
  for (const d of callDays) { const x = all.get(d.day) || { m: 0, c: 0 }; x.c = d.n; all.set(d.day, x); }
  const keys = [...all.keys()].sort();
  if (!keys.length) return h('p', { class: 'muted' }, 'No dated activity.');
  // fill gaps between first and last day
  const start = new Date(keys[0] + 'T00:00:00Z'), end = new Date(keys[keys.length - 1] + 'T00:00:00Z');
  const series = [];
  for (let t = start; t <= end && series.length < 400; t = new Date(t.getTime() + 86400000)) {
    const k = t.toISOString().slice(0, 10); series.push([k, all.get(k) || { m: 0, c: 0 }]);
  }
  const W = 700, H = 120, P = 16, n = series.length, bw = Math.max(2, Math.min(18, (W - P * 2) / n - 2));
  const max = Math.max(1, ...series.map(s => s[1].m + s[1].c));
  const ns = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(ns, 'svg'); s.setAttribute('viewBox', `0 0 ${W} ${H}`); s.setAttribute('class', 'activity'); s.setAttribute('role', 'img');
  s.setAttribute('aria-label', `Messages and calls per day from ${keys[0]} to ${keys[keys.length - 1]}`);
  series.forEach(([k, v], i) => {
    const x = P + i * ((W - P * 2) / n), hm = (v.m / max) * (H - 30), hc = (v.c / max) * (H - 30);
    const mk = (cls, y, hh) => { if (hh <= 0) return; const r = document.createElementNS(ns, 'rect'); r.setAttribute('class', cls); r.setAttribute('x', x); r.setAttribute('y', y); r.setAttribute('width', bw); r.setAttribute('height', Math.max(1.5, hh)); r.setAttribute('rx', 1.5);
      const t = document.createElementNS(ns, 'title'); t.textContent = `${k}: ${v.m} messages, ${v.c} calls`; r.append(t); s.append(r); };
    mk('b', H - 18 - hm, hm); mk('c', H - 18 - hm - hc - (hc ? 1.5 : 0), hc);
  });
  const lab = (txt, x, anchor) => { const t = document.createElementNS(ns, 'text'); t.setAttribute('x', x); t.setAttribute('y', H - 3); t.setAttribute('text-anchor', anchor); t.textContent = txt; s.append(t); };
  lab(keys[0], P, 'start'); lab(keys[keys.length - 1], W - P, 'end');
  return s;
}

// ------------------------------------------------------------------- chats
ROUTES.chats = async (parts, params) => {
  const convId = parts[0] ? Number(parts[0]) : null;
  const around = params.get('m') ? Number(params.get('m')) : null;
  if (!S.chat) S.chat = { app: '', q: '', convs: [], conv: null, items: [], hasBefore: false, hasAfter: false, sel: null };
  const C = S.chat;
  const listBody = h('div', { class: 'clist-body' });
  const q = h('input', { class: 'input', placeholder: 'Filter chats by name or number', value: C.q, 'aria-label': 'Filter chats' });
  const apps = ['', ...new Set((S.ov.by_app || []).map(a => a.app))];
  const chips = h('div', { class: 'chips' }, apps.map(a => h('button', { class: 'chip', 'aria-pressed': C.app === a ? 'true' : 'false', onclick: async (e) => {
    C.app = a; for (const b of chips.children) b.setAttribute('aria-pressed', b === e.currentTarget ? 'true' : 'false'); await loadConvs(); } }, a || 'All')));
  const thread = h('div', { class: 'thread' });
  const insp = h('aside', { class: 'inspector', 'aria-label': 'Message details' });
  const root = h('div', { class: 'chats' }, h('div', { class: 'clist' }, h('div', { class: 'clist-head' }, q, chips), listBody), thread, insp);
  view().replaceChildren(root);
  let qt;
  q.addEventListener('input', () => { clearTimeout(qt); qt = setTimeout(() => { C.q = q.value.trim(); loadConvs(); }, 150); });

  async function loadConvs() {
    const r = await api.get(`/api/case/conversations?app=${enc(C.app)}&q=${enc(C.q)}`);
    C.convs = r.items;
    listBody.replaceChildren(...C.convs.map(c => h('button', { class: 'conv', 'aria-current': C.conv === c.id ? 'true' : 'false', dataset: { id: c.id }, onclick: () => go(`/chats/${c.id}`) },
      avatar(c.title),
      h('div', { style: 'min-width:0' }, h('div', { class: 'cv-t' }, c.title), h('div', { class: 'cv-p' }, c.preview_out ? 'You: ' : '', c.preview || '')),
      h('div', { class: 'cv-m' }, h('span', null, fmtShort(c.last_ts)), h('span', { class: 'app-pill ' + c.app.replace(/\s/g, '.') }, c.app)))));
    if (!C.convs.length) listBody.replaceChildren(h('p', { class: 'empty' }, 'No chats match.'));
  }
  await loadConvs();
  const target = convId || (C.convs[0] && C.convs[0].id);
  if (!target) { thread.append(h('div', { class: 'empty' }, h('h2', null, 'No chats'), h('p', null, 'This backup has no parsed conversations.'))); return; }
  C.conv = target;
  for (const b of listBody.querySelectorAll('.conv')) b.setAttribute('aria-current', Number(b.dataset.id) === target ? 'true' : 'false');
  const conv = C.convs.find(x => x.id === target) || (await api.get(`/api/case/conversations`)).items.find(x => x.id === target);
  if (!conv) { thread.append(h('div', { class: 'empty' }, h('h2', null, 'Chat not found'), h('p', null, 'This case has no chat with that number. Pick one from the list.'))); return; }
  renderThread(thread, insp, root, conv, around);
};

async function renderThread(thread, insp, root, conv, around) {
  const C = S.chat;
  const body = h('div', { class: 'thread-body' });
  const parts = (conv.participants || []).filter(Boolean);
  thread.replaceChildren(h('div', { class: 'thread-head' }, avatar(conv.title),
    h('div', { class: 'grow' }, h('div', { class: 'th-t' }, conv.title),
      h('div', { class: 'th-s' }, `${conv.app} · ${conv.msg_count.toLocaleString()} messages · ${fmtShort(conv.first_ts)} – ${fmtShort(conv.last_ts)}`,
        conv.is_group ? ` · ${parts.length} members` : (conv.ident && conv.ident !== conv.title ? ` · ${conv.ident}` : ''))),
    conv.extra && conv.extra.removed ? h('span', { class: 'badge bad' }, 'Chat removed by user') : null), body);
  insp.replaceChildren(h('div', { class: 'ins-pad' }, h('h2', null, 'Message details'), h('p', { class: 'muted' }, 'Select a message to see where it came from: source file, table, row and hashes.')));
  const url = `/api/case/messages?conv=${conv.id}` + (around ? `&around=${around}` : '');
  const r = await api.get(url);
  C.items = r.items; C.hasBefore = r.has_before; C.hasAfter = r.has_after;
  const draw = () => {
    const frag = [];
    if (C.hasBefore) frag.push(h('div', { class: 'load-more' }, h('button', { class: 'btn small', onclick: loadBefore }, 'Load earlier messages')));
    let lastDay = null;
    for (const m of C.items) {
      const k = dayKey(m.ts);
      if (k !== lastDay) { frag.push(h('div', { class: 'day' }, h('span', null, fmtDay(m.ts)))); lastDay = k; }
      frag.push(msgEl(m, conv, insp, root));
    }
    if (!C.items.length) frag.push(h('div', { class: 'empty' }, 'No messages.'));
    if (C.hasAfter) frag.push(h('div', { class: 'load-more' }, h('button', { class: 'btn small', onclick: loadAfter }, 'Load later messages')));
    body.replaceChildren(...frag);
  };
  const loadBefore = async () => {
    const f = C.items[0]; if (!f) return;
    const prevH = body.scrollHeight, prevT = body.scrollTop;
    const r2 = await api.get(`/api/case/messages?conv=${conv.id}&before=${f.ts}:${f.id}`);
    C.items = r2.items.concat(C.items); C.hasBefore = r2.has_before; draw();
    body.scrollTop = body.scrollHeight - prevH + prevT;
  };
  const loadAfter = async () => {
    const l = C.items[C.items.length - 1]; if (!l) return;
    const r2 = await api.get(`/api/case/messages?conv=${conv.id}&after=${l.ts}:${l.id}`);
    C.items = C.items.concat(r2.items); C.hasAfter = r2.has_after; const t = body.scrollTop; draw(); body.scrollTop = t;
  };
  let busy = false;
  body.addEventListener('scroll', async () => {
    if (busy) return;
    if (C.hasAfter && body.scrollTop + body.clientHeight > body.scrollHeight - 300) { busy = true; await loadAfter(); busy = false; }
    else if (C.hasBefore && body.scrollTop < 120) { busy = true; await loadBefore(); busy = false; }
  });
  draw();
  if (around) {
    const el = body.querySelector(`[data-mid="${around}"]`);
    if (el) { el.scrollIntoView({ block: 'center' }); el.classList.add('hit'); selectMsg(around, insp, root, el); }
  }
}

function msgEl(m, conv, insp, root) {
  const cls = m.direction === 'out' ? 'out' : m.direction === 'system' ? 'system' : 'in';
  const b = h('button', { class: 'bubble', dataset: { mid: m.id }, 'aria-label': `Message from ${m.sender_name || 'unknown'} at ${fmtTime(m.ts)}` });
  if (m.bookmarked) b.append(h('span', { class: 'bm', title: 'Bookmarked' }));
  if (conv.is_group && cls === 'in') b.append(h('div', { class: 'sender', style: `color:${avColor(m.sender_name || m.sender)}` }, m.sender_name || m.sender || 'Unknown'));
  for (const a of m.attachments || []) b.append(attEl(a, m));
  if (m.extra && m.extra.location) {
    const L = m.extra.location;
    b.append(h('div', { class: 'loc' }, h('span', { class: 'pin' }), h('div', null, h('div', null, L.title || 'Shared location'), h('div', { class: 'mono faint' }, `${(+L.lat).toFixed(5)}, ${(+L.lon).toFixed(5)}`))));
  }
  if (m.kind === 'deleted') b.append(h('div', { class: 'body deleted' }, 'This message was deleted (WhatsApp type 14). The original text is not stored on the device.'));
  else if (m.kind === 'reaction') b.append(h('div', { class: 'body deleted' }, `${m.extra.reaction || 'Reacted'} a message`));
  else if (m.body && !(m.extra && m.extra.location && m.body === m.extra.location.title) && !(m.attachments || []).some(a => a.name === m.body)) b.append(h('div', { class: 'body' }, m.body));
  else if (!m.attachments.length && !(m.extra && m.extra.location)) b.append(h('div', { class: 'body deleted' }, `[${m.kind}]`));
  const flags = (m.flags || []).filter(f => f !== 'deleted');
  if (flags.length) b.append(h('div', { class: 'flagrow' }, flags.map(f => h('span', { class: 'badge ' + (f === 'wal' ? 'warn' : 'bad'), title: f === 'wal' ? 'Recovered from the database write-ahead log: recent and not yet merged into the main file' : '' },
    f === 'wal' ? 'From WAL' : f === 'unsent' ? 'Unsent' : f === 'edited' ? 'Edited'
      : f === 'recoverable' ? `Recently deleted${m.extra && m.extra.deleted_ts ? ' ' + fmtShort(m.extra.deleted_ts) + ' ' + fmtTime(m.extra.deleted_ts) : ''}` : f))));
  b.append(h('div', { class: 'meta' }, m.status === 'read' && cls === 'out' ? 'Read' : null, fmtTime(m.ts)));
  b.addEventListener('click', () => selectMsg(m.id, insp, root, b));
  return h('div', { class: 'msg ' + cls }, b);
}

function attEl(a, m) {
  const name = a.name || (a.path || '').split('/').pop() || 'attachment';
  const ext = (name.split('.').pop() || '').toLowerCase();
  if (a.file_id && ['png', 'jpg', 'jpeg', 'gif', 'webp'].includes(ext)) {
    return h('div', { class: 'att' }, h('img', { src: `/api/raw/${a.file_id}`, alt: `Image ${name}`, loading: 'lazy' }));
  }
  if (a.file_id && ['opus', 'ogg', 'm4a', 'mp3', 'aac', 'wav'].includes(ext)) {
    return h('div', { class: 'att' }, h('audio', { controls: true, preload: 'none', src: `/api/raw/${a.file_id}` }),
      h('div', { class: 'muted', style: 'font-size:11.5px' }, `Voice message${a.duration ? ' · ' + dur(a.duration) : ''}`));
  }
  return h('div', { class: 'att' }, h('div', { class: 'att-file' }, h('span', { class: 'fi' }, ext.slice(0, 4).toUpperCase() || 'FILE'),
    h('div', { class: 'grow' }, h('div', { class: 'fn' }, name), h('div', { class: 'fs' }, [size(a.size), a.in_backup ? 'in backup' : 'not in backup'].join(' · '))),
    a.file_id ? h('a', { class: 'btn small', href: `/api/raw/${a.file_id}?download=1`, onclick: e => e.stopPropagation(), title: 'Export a copy (logged)' }, svg(ICON.down)) : null));
}

async function selectMsg(id, insp, root, el) {
  for (const x of document.querySelectorAll('.bubble.selected')) x.classList.remove('selected');
  if (el) el.classList.add('selected');
  root.classList.add('show-inspector');
  insp.replaceChildren(h('div', { class: 'ins-pad' }, spinner()));
  const d = await api.get(`/api/case/message/${id}`);
  const src = d.source || {};
  const note = h('textarea', { class: 'input', placeholder: 'Why this matters (goes into the report)', 'aria-label': 'Bookmark note' });
  const tagSel = typeof TAGS !== 'undefined' ? h('select', { class: 'input bm-tag', 'aria-label': 'Tag', style: 'margin-top:8px' }, h('option', { value: '' }, 'No tag'), TAGS.map(t => h('option', { value: t }, t))) : null;
  const bmBtn = h('button', { class: 'btn ' + (d.bookmarked ? '' : 'primary'), onclick: async () => {
    if (d.bookmarked) { await api.del(`/api/case/bookmarks/message/${id}`); toast('Bookmark removed'); }
    else { await api.post('/api/case/bookmarks', { kind: 'message', ref: id, note: note.value, tag: (tagSel && tagSel.value) || null }); toast('Bookmarked for the report'); }
    d.bookmarked = !d.bookmarked;
    const m = S.chat.items.find(x => x.id === id); if (m) m.bookmarked = d.bookmarked;
    if (el) { const bm = el.querySelector('.bm'); if (d.bookmarked && !bm) el.prepend(h('span', { class: 'bm' })); if (!d.bookmarked && bm) bm.remove(); }
    refreshStatus();
    selectMsg(id, insp, root, el);
  } }, d.bookmarked ? 'Remove bookmark' : 'Bookmark for report');
  insp.replaceChildren(h('div', { class: 'ins-pad' },
    h('h2', null, 'Message details'),
    h('dl', { class: 'kv' },
      h('dt', null, 'App'), h('dd', null, d.app),
      h('dt', null, 'Chat'), h('dd', null, d.conversation ? d.conversation.title : '—'),
      h('dt', null, 'From'), h('dd', null, d.direction === 'out' ? 'Device owner' : (d.sender_name || '—')),
      d.sender && d.direction !== 'out' ? [h('dt', null, 'Identifier'), h('dd', { class: 'mono' }, d.sender)] : null,
      h('dt', null, 'Sent'), h('dd', null, fmtFull(d.ts)),
      d.delivered_ts ? [h('dt', null, 'Delivered'), h('dd', null, fmtFull(d.delivered_ts))] : null,
      d.read_ts ? [h('dt', null, 'Read'), h('dd', null, fmtFull(d.read_ts))] : null,
      h('dt', null, 'Type'), h('dd', null, d.kind),
      d.extra && d.extra.deleted_ts ? [h('dt', null, 'Deleted'), h('dd', null, fmtFull(d.extra.deleted_ts), h('div', { class: 'muted', style: 'font-size:12px' }, 'In Recently Deleted on the iPhone (iOS 16 and later)'))] : null,
      d.flags.length ? [h('dt', null, 'Flags'), h('dd', null, d.flags.map(f => f === 'recoverable' ? 'recently deleted' : f).join(', '))] : null),
    h('h3', null, 'Source'),
    h('div', { class: 'prov' }, h('dl', { class: 'kv' },
      h('dt', null, 'Domain'), h('dd', { class: 'mono' }, src.domain || '—'),
      h('dt', null, 'File'), h('dd', { class: 'mono' }, src.path || '—'),
      h('dt', null, 'Table'), h('dd', { class: 'mono' }, d.src_table || '—'),
      h('dt', null, 'Row'), h('dd', { class: 'mono' }, d.src_rowid != null ? String(d.src_rowid) : '—'),
      h('dt', null, 'SHA-256'), h('dd', { class: 'mono', title: 'Hash of the working copy Orchard parsed' }, src.working_sha256 || '—')),
      src.file_id ? h('button', { class: 'btn small', style: 'margin-top:8px', onclick: () => go(`/files/${enc(src.domain)}/${enc(src.path.split('/').slice(0, -1).join('/'))}?f=${src.file_id}`) }, svg(ICON.files), 'Open database') : null),
    h('h3', null, 'Bookmark'), d.bookmarked ? null : [note, tagSel], h('div', { style: 'margin-top:8px' }, bmBtn),
    h('h3', null, 'Raw values'), h('div', { class: 'raw' }, JSON.stringify({ body: d.body, attachments: d.attachments, extra: d.extra }, null, 2))));
}

// -------------------------------------------------------------- calls etc.
ROUTES.calls = async (_p, params) => {
  const dir = params.get('d') || '';
  const r = await api.get(`/api/case/calls?direction=${enc(dir)}`);
  const art = (S.ov.artifacts || []).find(a => a.id === 'calls');
  const tbody = h('tbody');
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Calls'),
    h('p', { class: 'lede' }, 'Phone, FaceTime and app calls (WhatsApp and others that use the iPhone call screen).'))),
    h('div', { class: 'chips', style: 'margin-bottom:14px' }, [['', 'All'], ['in', 'Incoming'], ['out', 'Outgoing'], ['missed', 'Missed']].map(([v, l]) =>
      h('button', { class: 'chip', 'aria-pressed': dir === v ? 'true' : 'false', onclick: () => go('/calls' + (v ? '?d=' + v : '')) }, l))));
  if (!r.items.length) {
    page.append(h('div', { class: 'panel empty' }, h('h2', null, 'No calls'), h('p', null, art && art.note ? art.note : 'No call records in this backup.')));
  } else {
    page.append(h('div', { class: 'panel', style: 'padding:6px 8px' }, sortable(h('table', { class: 'table' },
      h('thead', null, h('tr', null, h('th', { class: 'num' }, 'When'), h('th', null, 'Direction'), h('th', null, 'Who'), h('th', null, 'Via'), h('th', null, 'Type'), h('th', { class: 'num' }, 'Duration'), h('th', null, ''))),
      tbody))));
  }
  mount(page);
  if (r.items.length) fillRows(tbody, r.items, c => h('tr', null,
        h('td', { class: 'num', 'data-sort': c.ts == null ? '' : c.ts }, fmtFull(c.ts)),
        h('td', null, c.direction === 'missed' ? h('span', { class: 'badge bad' }, 'Missed') : c.direction === 'out' ? 'Outgoing' : 'Incoming'),
        h('td', null, h('div', null, c.name || c.address || 'Unknown'), c.name ? h('div', { class: 'mono faint' }, c.address) : null),
        h('td', null, c.app), h('td', { class: 'muted' }, c.call_type), h('td', { class: 'num', 'data-sort': c.duration || 0 }, dur(c.duration)),
        h('td', null, h('button', { class: 'btn small ghost', title: 'Bookmark for report', onclick: async () => { await api.post('/api/case/bookmarks', { kind: 'call', ref: c.id }); toast('Call bookmarked'); refreshStatus(); } }, svg(ICON.bookmarks)))));
};

ROUTES.contacts = async () => {
  const q = h('input', { class: 'input', placeholder: 'Filter by name, number, email or company', 'aria-label': 'Filter contacts', style: 'max-width:420px' });
  const tbody = h('tbody');
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Contacts'),
    h('p', { class: 'lede' }, 'Names here are used across Orchard to label chats and calls.')), q),
    h('div', { class: 'panel', style: 'padding:6px 8px' }, sortable(h('table', { class: 'table' },
      h('thead', null, h('tr', null, h('th', null, 'Name'), h('th', null, 'Phone'), h('th', null, 'Email'), h('th', { class: 'num' }, 'Messages'), h('th', { class: 'num' }, 'Calls'), h('th', null, 'Modified'))), tbody))));
  mount(page);
  let seq = 0;
  const load = async () => {
    const my = ++seq;
    const r = await api.get('/api/case/contacts?q=' + enc(q.value.trim()));
    if (my !== seq) return; // an older answer arriving after a newer one
    fillRows(tbody, r.items, c => h('tr', null,
      h('td', null, h('div', { class: 'row' }, avatar(c.name, true), h('div', null, h('div', { style: 'font-weight:550' }, c.name), c.org ? h('div', { class: 'muted', style: 'font-size:12.5px' }, c.org) : null))),
      h('td', null, c.phones.map(p => h('div', { class: 'mono' }, p.value, p.label ? h('span', { class: 'faint' }, ` ${p.label}`) : null))),
      h('td', null, c.emails.map(p => h('div', null, p.value))),
      h('td', { class: 'num' }, c.message_count || '—'), h('td', { class: 'num' }, c.call_count || '—'),
      h('td', { class: 'muted', 'data-sort': c.modified == null ? '' : c.modified }, fmtShort(c.modified))));
    unsorted(tbody.parentNode);
    if (!r.items.length) tbody.replaceChildren(h('tr', null, h('td', { colspan: 6, class: 'empty' }, q.value.trim() ? 'No contacts match.' : 'This backup has no contacts.')));
  };
  let t; q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(load, 150); });
  load();
};

ROUTES.apps = async () => {
  const r = await api.get('/api/case/apps');
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Apps and coverage'),
    h('p', { class: 'lede' }, 'For each installed app: what it actually left in this backup, measured file by file. Use it to explain gaps before anyone else finds them.'))));
  page.append(h('div', { class: 'panel', style: 'padding:6px 8px' }, sortable(h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'App'), h('th', null, 'Version'), h('th', null, 'In this backup'), h('th', { class: 'num' }, 'User files'), h('th', { class: 'num' }, 'Size'), h('th', null, 'What it means'))),
    h('tbody', null, r.items.map(a => h('tr', { class: a.files ? 'clickable' : '', onclick: a.files ? () => go(`/files/${enc(a.domains[0])}/`) : null },
      h('td', null, h('div', { style: 'font-weight:550' }, a.name), h('div', { class: 'mono faint' }, a.bundle_id)),
      h('td', null, a.version || '—'),
      h('td', null, statusBadge(a.verdict), a.parsed ? h('span', { class: 'badge ok', style: 'margin-left:6px' }, `${Number(a.chat_records).toLocaleString()} messages parsed`)
        : a.chat_status && a.chat_status !== 'parsed' ? h('span', { class: 'badge warn', style: 'margin-left:6px' }, 'Chats not in backup') : null),
      h('td', { class: 'num' }, a.user_files), h('td', { class: 'num', 'data-sort': a.bytes || 0 }, size(a.bytes)),
      h('td', null, h('div', null, a.chat_note && !a.parsed ? a.chat_note : (a.note || '')), a.alt ? h('div', { class: 'muted', style: 'font-size:12.5px' }, 'Other sources: ' + a.alt) : null))))))));
  mount(page);
};

// ------------------------------------------------------------------- files
ROUTES.files = async (parts, params) => {
  if (!S.files) S.files = { domains: null };
  const F = S.files;
  if (!F.domains) F.domains = (await api.get('/api/case/domains')).items;
  const domain = parts[0] || (F.domains.find(d => d.domain === 'HomeDomain') || F.domains[0] || {}).domain;
  const parent = parts[1] || '';
  const fsel = params.get('f');
  const dl = h('nav', { class: 'dlist', 'aria-label': 'Backup domains' });
  let lastGroup = null;
  const findIn = h('input', { class: 'input', placeholder: 'Find a file anywhere', 'aria-label': 'Find a file anywhere in the backup', style: 'margin:12px 14px 4px;width:calc(100% - 28px)' });
  dl.append(findIn);
  for (const d of F.domains) {
    if (d.group !== lastGroup) { dl.append(h('div', { class: 'dgroup' }, d.group)); lastGroup = d.group; }
    dl.append(h('button', { class: 'dom', 'aria-current': d.domain === domain ? 'true' : 'false', title: d.domain, onclick: () => go(`/files/${enc(d.domain)}/`) },
      h('span', { class: 'dn' }, d.domain.replace(/^AppDomain(Group|Plugin)?-/, '')), h('span', { class: 'dc' }, d.files)));
  }
  const list = h('div', { class: 'flist' });
  const prev = h('aside', { class: 'fpreview', 'aria-label': 'File preview' }, h('div', { class: 'ins-pad' }, h('p', { class: 'muted' }, 'Select a file to preview it. Databases open as tables, property lists as readable trees.')));
  view().replaceChildren(h('div', { class: 'files' }, dl, list, prev));
  const renderList = (items, title) => {
    const crumbs = h('div', { class: 'crumbs' });
    if (title) crumbs.append(h('span', null, title));
    else {
      crumbs.append(h('button', { onclick: () => go(`/files/${enc(domain)}/`) }, domain));
      const segs = parent ? parent.split('/') : [];
      segs.forEach((s, i) => { crumbs.append(h('span', { class: 'sep' }, '/'), h('button', { onclick: () => go(`/files/${enc(domain)}/${enc(segs.slice(0, i + 1).join('/'))}`) }, s)); });
    }
    if (!items.length) { list.replaceChildren(crumbs, h('p', { class: 'empty' }, title ? 'No files match.' : 'Empty folder.')); return; }
    list.replaceChildren(crumbs, h('table', { class: 'table' }, h('thead', null, h('tr', null, h('th', null, 'Name'), h('th', { class: 'num' }, 'Size'), h('th', null, 'Modified'))),
      h('tbody', null, items.map(f => {
        const isDir = f.flags === 2;
        return h('tr', { class: 'clickable', dataset: { fid: f.file_id || '' }, onclick: () => isDir ? go(`/files/${enc(f.domain || domain)}/${enc(f.path)}`) : preview(f.file_id, prev, list) },
          h('td', null, svg(isDir ? ICON.dir : ICON.file, isDir ? 'icon-dir' : 'icon-file'), title ? `${f.domain} / ${f.path}` : f.name),
          h('td', { class: 'num' }, isDir ? (f.child_files != null ? `${f.child_files} files` : '') : size(f.size)),
          h('td', { class: 'num muted' }, f.mtime ? fmtFull(f.mtime) : ''));
      }))));
  };
  const r = await api.get(`/api/case/files?domain=${enc(domain)}&parent=${enc(parent)}`);
  renderList(r.items);
  const named = params.get('n') && r.items.find(f => f.name === params.get('n') && f.file_id);  // opened from the Timeline
  if (named && !fsel) preview(named.file_id, prev, list);
  let t; findIn.addEventListener('input', () => { clearTimeout(t); t = setTimeout(async () => {
    const v = findIn.value.trim(); if (!v) return renderList(r.items);
    const x = await api.get(`/api/case/files?find=${enc(v)}`); renderList(x.items, `Files matching “${v}”`);
  }, 200); });
  if (fsel) preview(fsel, prev, list);
};

async function preview(fid, prev, list, opts = {}) {
  for (const tr of list.querySelectorAll('tr[data-fid]')) tr.style.boxShadow = tr.dataset.fid === fid ? 'inset 3px 0 0 var(--amber)' : '';
  prev.replaceChildren(h('div', { class: 'ins-pad' }, spinner()));
  let f;
  try { f = await api.get(`/api/case/file/${fid}`); } catch (e) { prev.replaceChildren(h('div', { class: 'ins-pad' }, h('p', { class: 'err' }, e.message))); return; }
  const name = f.path.split('/').pop();
  const pad = h('div', { class: 'ins-pad' },
    h('h2', { style: 'overflow-wrap:anywhere' }, name),
    h('dl', { class: 'kv' }, h('dt', null, 'Domain'), h('dd', { class: 'mono' }, f.domain), h('dt', null, 'Path'), h('dd', { class: 'mono' }, f.path),
      h('dt', null, 'Size'), h('dd', null, `${size(f.size)} (${Number(f.size).toLocaleString()} bytes)`),
      h('dt', null, 'Modified'), h('dd', null, fmtFull(f.mtime)), h('dt', null, 'Created'), h('dd', null, fmtFull(f.btime)),
      h('dt', null, 'Changed'), h('dd', null, fmtFull(f.ctime)), h('dt', null, 'Protection class'), h('dd', null, f.protection_class ?? '—'),
      h('dt', null, 'Backup file ID'), h('dd', { class: 'mono' }, f.file_id),
      f.in_messages ? [h('dt', null, 'Used in'), h('dd', null, `${f.in_messages} message attachment${f.in_messages > 1 ? 's' : ''}`)] : null),
    h('div', { class: 'row', style: 'margin:12px 0 4px' }, h('a', { class: 'btn small', href: `/api/raw/${fid}?download=1`, title: 'Export a decrypted copy (logged in the audit trail)' }, svg(ICON.down), 'Export copy')));
  const content = h('div', { style: 'margin-top:12px' });
  pad.append(content);
  prev.replaceChildren(pad);
  if (f.kind === 'image') content.append(h('img', { src: `/api/raw/${fid}`, alt: name }));
  else if (f.kind === 'pdf') content.append(h('iframe', { src: `/api/raw/${fid}`, title: name }));
  else if (f.kind === 'video') content.append(h('video', { src: `/api/raw/${fid}`, controls: true }));
  else if (f.kind === 'audio') content.append(h('audio', { src: `/api/raw/${fid}`, controls: true }));
  else if (f.kind === 'text') content.append(h('pre', { class: 'raw', style: 'max-height:520px' }, f.text, f.truncated ? '\n…' : ''));
  else if (f.kind === 'plist') content.append(h('h3', null, f.unarchived ? 'Decoded archive' : 'Property list'), h('pre', { class: 'raw', style: 'max-height:520px' }, JSON.stringify(f.unarchived || f.value, null, 2)));
  else if (f.kind === 'sqlite') {
    const grid = h('div', { style: 'margin-top:10px' });
    content.append(h('h3', null, `SQLite database · ${f.tables.length} tables`),
      h('div', { class: 'chips' }, f.tables.map(t => h('button', { class: 'chip', onclick: async (e) => {
        for (const c of e.currentTarget.parentNode.children) c.setAttribute('aria-pressed', c === e.currentTarget ? 'true' : 'false');
        await sqliteGrid(fid, t.name, 0, grid);
      } }, `${t.name} `, h('span', { class: 'faint' }, t.rows ?? '?')))), grid);
    const first = (opts.table && f.tables.find(t => t.name === opts.table)) || f.tables.slice().sort((a, b) => (b.rows || 0) - (a.rows || 0))[0];
    if (first) { const i = f.tables.indexOf(first); content.querySelectorAll('.chip')[i].setAttribute('aria-pressed', 'true'); sqliteGrid(fid, first.name, 0, grid, first.name === opts.table ? opts.row : null); }
  } else if (f.hex) content.append(h('h3', null, f.kind === 'heic' ? 'HEIC image (export to view)' : 'First 4 KB'), h('pre', { class: 'hex' }, f.hex));
  if (f.error) content.append(h('p', { class: 'err' }, f.error));
}

async function sqliteGrid(fid, table, offset, grid, focus) {
  grid.replaceChildren(spinner());
  const r = await api.get(`/api/case/file/${fid}/sqlite?table=${enc(table)}&offset=${offset}&limit=100` + (focus != null ? `&row=${focus}` : ''));
  offset = r.offset;
  const cell = v => v && typeof v === 'object' ? h('span', { class: 'faint', title: v.hex }, v.plist ? `bplist ${v.$bytes} B` : `${v.$bytes} bytes`) : (v === null ? h('span', { class: 'faint' }, 'NULL') : String(v));
  grid.replaceChildren(h('div', { class: 'tablewrap' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, r.columns.map(c => h('th', null, c === '__rowid' ? 'rowid' : c)))),
    h('tbody', null, r.rows.map(row => h('tr', { class: focus != null && row[0] === focus ? 'focus-row' : null }, row.map(v => h('td', { title: v && typeof v !== 'object' ? String(v) : '' }, cell(v)))))))),
  h('div', { class: 'row', style: 'margin-top:8px' }, h('span', { class: 'muted grow' }, `Rows ${r.total ? offset + 1 : 0}–${Math.min(offset + 100, r.total)} of ${r.total}`),
    offset > 0 ? h('button', { class: 'btn small', onclick: () => sqliteGrid(fid, table, Math.max(0, offset - 100), grid) }, 'Previous') : null,
    offset + 100 < r.total ? h('button', { class: 'btn small', onclick: () => sqliteGrid(fid, table, offset + 100, grid) }, 'Next') : null));
  const fr = focus != null && grid.querySelector('.focus-row');
  if (fr) fr.scrollIntoView({ block: 'center' });
}

// ---------------------------------------------------------------- timeline
ROUTES.timeline = async (_p, params) => {
  const kinds = new Set((params.get('k') || 'message,call').split(','));
  const r = await api.get(`/api/case/timeline?kinds=${[...kinds].join(',')}&limit=3000`);
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Timeline'),
    h('p', { class: 'lede' }, 'Messages, calls, file changes and other records in one sequence. Select a message to open it in its chat.')),
    h('div', { class: 'chips' }, [['message', 'Messages'], ['call', 'Calls'], ['item', 'Safari, notes, photos and more'], ['file', 'File changes']].map(([k, l]) => h('button', { class: 'chip', 'aria-pressed': kinds.has(k) ? 'true' : 'false', onclick: () => {
      kinds.has(k) ? kinds.delete(k) : kinds.add(k); go('/timeline?k=' + [...kinds].join(','));
    } }, l)))));
  let day = null, box = null;
  for (const it of r.items) {
    const k = dayKey(it.ts);
    if (k !== day) { day = k; box = h('div', { class: 'tl-day' }, h('h3', null, fmtDay(it.ts))); page.append(box); }
    const ak = it.kind === 'item' && typeof AKIND !== 'undefined' ? AKIND[it.app] : null;
    box.append(h('div', { class: 'tl-item ' + it.kind, onclick: () => { if (it.kind === 'message') go(`/chats/${it.conv_id}?m=${it.ref}`); else if (it.kind === 'call') go('/calls'); else if (ak) go(`/${ak[1]}?id=${it.ref}`);
      else if (it.kind === 'file') { const cut = it.detail.lastIndexOf('/'); go(`/files/${enc(it.app)}/${enc(cut > 0 ? it.detail.slice(0, cut) : '')}?n=${enc(it.detail.slice(cut + 1))}`); } } },
      h('span', { class: 'tt' }, fmtTime(it.ts, true)), h('span', { class: 'ta' }, it.action), h('span', { class: 'tw' }, `${ak ? ak[0] : it.app} · ${it.who}`), h('span', { class: 'td' }, it.detail)));
  }
  if (!r.items.length) page.append(h('div', { class: 'panel empty' }, 'Nothing to show for these filters.'));
  if (r.items.length >= 3000) page.append(h('p', { class: 'muted' }, 'Showing the first 3,000 events.'));
  mount(page);
};

// --------------------------------------------------------------- bookmarks
ROUTES.bookmarks = async () => {
  const r = await api.get('/api/case/bookmarks');
  const all = h('input', { type: 'checkbox', id: 'rep-all' });
  const out = h('div');
  const gen = h('button', { class: 'btn primary', onclick: async () => {
    gen.disabled = true;
    try {
      const x = await api.post('/api/case/report', { include_all: all.checked });
      out.replaceChildren(h('p', null, 'Report saved in the case folder as ', h('span', { class: 'mono' }, x.name), '. ', h('a', { href: x.url, target: '_blank', rel: 'noopener' }, 'Open the report')));
      window.open(x.url, '_blank', 'noopener');
    } catch (e) { toast(e.message, true); }
    gen.disabled = false;
  } }, 'Generate report');
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Bookmarks and report'),
    h('p', { class: 'lede' }, 'The report includes the case and device details, hashes, what the extraction contains and misses, every bookmarked item with its source, and the audit log. Print it to PDF from the browser.'))));
  page.append(h('div', { class: 'panel' }, h('div', { class: 'row' }, gen, h('label', { class: 'row', for: 'rep-all', style: 'gap:8px' }, all, 'Also include every conversation in full')), out));
  const list = h('div', { class: 'panel' }, h('h2', null, `Bookmarked (${r.items.length})`));
  if (!r.items.length) list.append(h('p', { class: 'muted' }, 'Bookmark messages from Chats, calls from Calls, or records from Safari, Notes, Photos and the other pages. They appear here and in the report.'));
  // grouped by tag, "Key evidence" first, as in the report (tags: review.js)
  const tagRank = t => { const i = typeof TAGS !== 'undefined' ? TAGS.indexOf(t) : -1; return i < 0 ? 99 : i; };
  r.items.sort((x, y) => tagRank(x.tag) - tagRank(y.tag));
  let group;
  for (const b of r.items) {
    if (r.items.some(x => x.tag) && b.tag !== group) { group = b.tag; list.append(h('h3', null, group || 'No tag')); }
    const it = b.item || {};
    if (b.kind === 'item') {
      const ak = (typeof AKIND !== 'undefined' && AKIND[it.kind]) || [it.kind || 'Record', null];
      list.append(h('div', { class: 'convrow', onclick: () => { if (ak[1]) go(`/${ak[1]}?id=${b.ref}`); } },
        h('span', { class: 'badge dim' }, ak[0]),
        h('div', { class: 'grow' }, h('div', null, it.title || it.url || '(no title)'),
          h('div', { class: 'muted', style: 'font-size:12.5px' }, it.ts != null ? `${it.ts_label || 'Time'} ${fmtFull(it.ts)}` : 'No time stored'),
          b.note ? h('div', { style: 'font-size:12.5px;color:var(--amber)' }, b.note) : null),
        typeof bmTagControls === 'function' ? bmTagControls(b) : null,
        h('button', { class: 'btn small ghost', onclick: async (e) => { e.stopPropagation(); await api.del(`/api/case/bookmarks/${b.kind}/${b.ref}`); refreshStatus(); ROUTES.bookmarks(); } }, 'Remove')));
      continue;
    }
    list.append(h('div', { class: 'convrow', onclick: () => b.kind === 'message' ? go(`/chats/${it.conv_id}?m=${it.id}`) : go('/calls') },
      h('span', { class: 'badge ' + (b.kind === 'message' ? 'warn' : 'dim') }, b.kind === 'message' ? it.app : 'Call'),
      h('div', { class: 'grow' }, h('div', null, b.kind === 'message' ? (it.body || `[${it.kind}]`) : `${it.direction} call with ${it.name || it.address}`),
        h('div', { class: 'muted', style: 'font-size:12.5px' }, `${b.kind === 'message' ? (it.conv_title || '') + ' · ' + (it.sender_name || '') + ' · ' : ''}${fmtFull(it.ts)}`),
        b.note ? h('div', { style: 'font-size:12.5px;color:var(--amber)' }, b.note) : null),
      typeof bmTagControls === 'function' ? bmTagControls(b) : null,
      h('button', { class: 'btn small ghost', onclick: async (e) => { e.stopPropagation(); await api.del(`/api/case/bookmarks/${b.kind}/${b.ref}`); refreshStatus(); ROUTES.bookmarks(); } }, 'Remove')));
  }
  page.append(list);
  mount(page);
};

// --------------------------------------------------------------- integrity
ROUTES.integrity = async () => {
  const r = await api.get('/api/case/audit');
  const ev = r.evidence || {};
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Integrity'),
    h('p', { class: 'lede' }, 'Every evidence file is hashed with MD5 and SHA-256. Every action is written to an append-only audit log in which each entry carries the hash of the one before it.'))));
  page.append(h('div', { class: 'split' },
    h('div', { class: 'panel' }, h('h2', null, 'Evidence'), h('dl', { class: 'kv' },
      h('dt', null, 'Files hashed'), h('dd', null, ev.evidence_files ? Number(ev.evidence_files).toLocaleString() : '—'),
      h('dt', null, 'Total size'), h('dd', null, size(ev.evidence_bytes ? Number(ev.evidence_bytes) : null)),
      h('dt', null, 'Hash list'), h('dd', { class: 'mono' }, 'evidence_hashes.csv'),
      h('dt', null, 'Its SHA-256'), h('dd', { class: 'mono' }, ev.evidence_digest || '—'),
      h('dt', null, 'Case folder'), h('dd', { class: 'mono' }, r.folder))),
    h('div', { class: 'panel' }, h('h2', null, 'Audit log'), h('dl', { class: 'kv' },
      h('dt', null, 'Status'), h('dd', null, r.verify.ok ? h('span', { class: 'badge ok' }, 'Chain intact') : h('span', { class: 'badge bad' }, `Broken at entry ${r.verify.broken_at}`)),
      h('dt', null, 'Entries'), h('dd', null, r.verify.entries),
      h('dt', null, 'Latest hash'), h('dd', { class: 'mono' }, r.verify.head || '—')))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Audit entries'), sortable(h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', { class: 'num' }, '#'), h('th', null, 'Time (UTC)'), h('th', null, 'By'), h('th', null, 'Action'), h('th', null, 'Details'))),
    h('tbody', null, r.entries.slice().reverse().map(e => h('tr', null, h('td', { class: 'num' }, e.seq), h('td', { class: 'num' }, e.ts.replace('T', ' ').replace('Z', '')),
      h('td', null, e.actor), h('td', { class: 'mono' }, e.action), h('td', { class: 'mono faint', style: 'max-width:520px;overflow-wrap:anywhere' }, JSON.stringify(e.details)))))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Parsed source files'), h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Hash of the working copy Orchard read for each artifact (decrypted for encrypted backups).'), sortable(h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'Artifact'), h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, 'SHA-256'))),
    h('tbody', null, r.sources.map(s => h('tr', null, h('td', null, s.artifact), h('td', { class: 'mono' }, `${s.domain}/${s.path}`), h('td', { class: 'num', 'data-sort': s.size || 0 }, size(s.size)), h('td', { class: 'mono faint' }, s.working_sha256))),
      r.sources.length ? null : h('tr', null, h('td', { colspan: 4, class: 'empty' }, 'No artifact databases were parsed from this backup.')))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, `Evidence hashes (first ${r.hashes.length})`), sortable(h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, 'SHA-256'))),
    h('tbody', null, r.hashes.map(x => h('tr', null, h('td', { class: 'mono' }, x.path), h('td', { class: 'num' }, x.size.toLocaleString()), h('td', { class: 'mono faint' }, x.sha256))))))));
  mount(page);
};

// ------------------------------------------------------------------ search
function openSearch(initial) {
  if (!hasCase()) { toast('Open a case first'); return; }
  const ov = $('#overlay');
  const input = h('input', { placeholder: 'Search messages, contacts, calls, notes, Safari and more', 'aria-label': 'Search', value: initial || '' });
  const res = h('div', { class: 'palette-res', role: 'listbox' });
  const pal = h('div', { class: 'palette', role: 'dialog', 'aria-label': 'Search' },
    h('div', { class: 'palette-in' }, svg('<circle cx="8.5" cy="8.5" r="5.5" fill="none" stroke="currentColor" stroke-width="1.8"/><path d="M13 13l4 4" stroke="currentColor" stroke-width="1.8"/>'), input, h('kbd', null, 'Esc')),
    res, h('div', { class: 'palette-foot' }, h('span', null, '↑ ↓ to move'), h('span', null, 'Enter to open'), h('span', null, 'Searches the whole case, including words inside messages')));
  const back = document.activeElement;
  ov.replaceChildren(pal); ov.hidden = false;
  input.focus();
  let items = [], active = 0, t;
  const close = (e) => {  // after Esc or a click outside, the focus goes back; after moving to another page it starts there
    if (ov.hidden) return;
    ov.hidden = true; ov.replaceChildren(); window.removeEventListener('hashchange', close);
    if (!(e && e.type === 'hashchange')) (back && back.isConnected && back !== document.body ? back : $('#search-trigger')).focus();
  };
  window.addEventListener('hashchange', close);
  pal.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    else if (e.key === 'Tab') {  // keep the focus inside the search box while it is open
      const f = [...pal.querySelectorAll('input, button')];
      const i = f.indexOf(document.activeElement);
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
      else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
    }
  });
  ov.onclick = e => { if (e.target === ov) close(); };
  const setActive = i => { active = Math.max(0, Math.min(items.length - 1, i)); items.forEach((el, j) => el.classList.toggle('active', j === active)); if (items[active]) items[active].scrollIntoView({ block: 'nearest' }); };
  const run = async () => {
    const q = input.value.trim();
    if (!q) { res.replaceChildren(h('p', { class: 'empty' }, 'Type a word, a name or a number.')); items = []; return; }
    const isHash = typeof looksLikeHash === 'function' && looksLikeHash(q);
    const [r, hr] = await Promise.all([api.get('/api/case/search?q=' + enc(q)), isHash ? api.get('/api/case/hashsearch?q=' + enc(q)).catch(() => null) : null]);
    if (input.value.trim() !== q) return;  // a newer query is on its way
    const frag = [];
    items = [];
    const add = (el) => { items.push(el); frag.push(el); };
    if (hr && hr.is_hash) {
      const ix = (hr.index && hr.index.whatsapp) || {};
      frag.push(h('div', { class: 'pgroup' }, `${({ md5: 'MD5', sha1: 'SHA-1', sha256: 'SHA-256' })[hr.algo]} hash: ${hr.files.length} file${hr.files.length === 1 ? '' : 's'}, ${hr.messages.length} WhatsApp message${hr.messages.length === 1 ? '' : 's'}`));
      for (const f of hr.files) add(h('button', { class: 'pres', onclick: () => { close(); const parent = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : '';
        go(/whatsapp/i.test(f.domain) ? `/wa/files?f=${f.file_id}` : `/files/${enc(f.domain)}/${enc(parent)}?f=${f.file_id}`); } },
        h('span', { class: 'app-pill' }, 'File'), h('div', null, h('div', { class: 'pr-t' }, f.name || f.path), h('div', { class: 'pr-s' }, `${f.domain} / ${f.path}`)), h('span', { class: 'faint', style: 'font-size:12px' }, size(f.size))));
      for (const m of hr.messages) add(h('button', { class: 'pres', onclick: () => { close(); waGoChat(m.chat, m.pk); } },
        h('span', { class: 'app-pill WhatsApp' }, 'WhatsApp'), h('div', null, h('div', { class: 'pr-t' }, m.chat_name || 'Unknown chat'), h('div', { class: 'pr-s' }, `${m.from_me ? 'You' : (m.sender || '')} · ${m.role}`)),
        h('span', { class: 'faint', style: 'font-size:12px' }, fmtShort(m.ts))));
      add(h('button', { class: 'pres', onclick: () => { close(); go('/wa/search?q=' + enc(q)); } }, h('span', { class: 'app-pill' }, 'Hash'),
        h('div', null, h('div', { class: 'pr-t' }, 'Open the full hash search'), h('div', { class: 'pr-s' }, ix.complete ? 'MD5, SHA-1 and SHA-256 of every match' : `Only ${(ix.hashed || 0).toLocaleString()} of ${(ix.total || 0).toLocaleString()} WhatsApp files are hashed so far: hash the rest from there`)), h('span')));
    }
    if (r.messages.length) frag.push(h('div', { class: 'pgroup' }, `Messages (${r.messages.length}${r.messages.length >= 200 ? '+' : ''})`));
    for (const m of r.messages) add(h('button', { class: 'pres', onclick: () => { close(); go(`/chats/${m.conv_id}?m=${m.id}`); } },
      h('span', { class: 'app-pill ' + m.app.replace(/\s/g, '.') }, m.app),
      h('div', null, h('div', { class: 'pr-t' }, [m.conv_title, m.direction === 'out' ? 'Device owner' : (m.sender_name && m.sender_name !== m.conv_title ? m.sender_name : null)].filter(Boolean).join(' · ')), h('div', { class: 'pr-s' }, snippet(m.snippet))),
      h('span', { class: 'faint', style: 'font-size:12px' }, fmtShort(m.ts))));
    if (r.contacts.length) frag.push(h('div', { class: 'pgroup' }, 'Contacts'));
    for (const c of r.contacts) add(h('button', { class: 'pres', onclick: () => { close(); go('/contacts'); } }, avatar(c.name, true),
      h('div', null, h('div', { class: 'pr-t' }, c.name), h('div', { class: 'pr-s' }, [...c.phones, ...c.emails].map(x => x.value).join(' · '))), h('span')));
    if (r.calls.length) frag.push(h('div', { class: 'pgroup' }, 'Calls'));
    for (const c of r.calls) add(h('button', { class: 'pres', onclick: () => { close(); go('/calls'); } }, h('span', { class: 'app-pill' }, c.app),
      h('div', null, h('div', { class: 'pr-t' }, `${c.direction === 'out' ? 'Outgoing' : c.direction === 'in' ? 'Incoming' : 'Missed'} · ${c.name || c.address}`), h('div', { class: 'pr-s' }, `${dur(c.duration)} · ${c.call_type}`)),
      h('span', { class: 'faint', style: 'font-size:12px' }, fmtShort(c.ts))));
    const its = r.items || [];
    if (its.length) frag.push(h('div', { class: 'pgroup' }, `Safari, notes, photos and more (${its.length}${its.length >= 50 ? '+' : ''})`));
    for (const x of its) {
      const ak = (typeof AKIND !== 'undefined' && AKIND[x.kind]) || [x.kind, null];
      add(h('button', { class: 'pres', onclick: () => { close(); if (ak[1]) go(`/${ak[1]}?id=${x.id}`); } }, h('span', { class: 'app-pill' }, ak[0]),
        h('div', null, h('div', { class: 'pr-t' }, x.title || x.url || '(no title)'), h('div', { class: 'pr-s' }, snippet(x.snippet))),
        h('span', { class: 'faint', style: 'font-size:12px' }, fmtShort(x.ts))));
    }
    if (!items.length) frag.push(h('p', { class: 'empty' }, `Nothing matches “${q}”.`));
    res.replaceChildren(...frag);
    setActive(0);
  };
  input.addEventListener('input', () => { clearTimeout(t); t = setTimeout(run, 120); });
  input.addEventListener('keydown', e => {
    if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active - 1); }
    else if (e.key === 'Enter' && items[active]) items[active].click();
  });
  run();
}

// ------------------------------------------------------------------- boot
document.addEventListener('keydown', e => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); openSearch(); }
  if (e.key === '/' && !['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName) && $('#overlay').hidden) { e.preventDefault(); openSearch(); }
  if (e.key === 'Escape' && !e.defaultPrevented && $('#overlay').hidden) {  // Esc closes the details panel of Chats and the record pages
    const open = document.querySelector('.show-inspector');
    if (open) { const ins = open.querySelector('.inspector'); open.classList.remove('show-inspector');
      if (ins && ins.contains(document.activeElement)) { const row = open.querySelector('.sel, .selected'); if (row && row.tabIndex >= 0) row.focus(); } }
  }
  if ((e.key === 'Enter' || e.key === ' ') && e.target.tabIndex === 0 && e.target.matches('.clickable, .convrow, .tl-item')) { e.preventDefault(); e.target.click(); }
});
$('#search-trigger').addEventListener('click', () => openSearch());
$('#clock-toggle').addEventListener('click', () => {
  S.utc = !S.utc; try { localStorage.setItem('orchard.utc', S.utc ? '1' : '0'); } catch { /* ignore */ }
  renderClock(); route();
});
window.addEventListener('hashchange', route);
(async () => {
  renderClock();
  try { await refreshStatus(); } catch (e) { mount(h('div', { class: 'page' }, h('div', { class: 'panel' }, h('h2', null, 'Orchard is not responding'), h('p', { class: 'err' }, e.message)))); return; }
  route();
  // keep the seal current while evidence hashing runs in the background
  setInterval(async () => { if (hasCase() && !(S.ov.meta && S.ov.meta.evidence_digest)) { await refreshStatus(); } }, 3000);
})();
