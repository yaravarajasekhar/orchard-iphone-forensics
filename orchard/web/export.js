'use strict';
/* Export centre: choose what to export (whole case, apps, dates, bookmarks, chats) and the formats; follow the job;
   list earlier exports with their SHA-256, check them again, open or download them.
   Uses the helpers of app.js (h, api, mount, ROUTES, NAV, ICON, svg, toast, size, enc). Evidence text goes in as text. */

Object.assign(ICON, {
  export: '<path d="M10 12.5V3M6.5 6.5L10 3l3.5 3.5"/><path d="M4 10.5v5A1.5 1.5 0 0 0 5.5 17h9a1.5 1.5 0 0 0 1.5-1.5v-5"/>',
});
(function addNav() {
  const i = NAV.findIndex(x => x && x[0] === 'bookmarks');
  NAV.splice(i >= 0 ? i + 1 : NAV.length, 0, ['export', 'Export']);
})();

const XC = { mode: 'whole', scopes: new Set(), formats: new Set(['html', 'wa_chats', 'csv', 'xlsx', 'kml', 'ics', 'vcf']),
  since: '', until: '', tagged: false, tags: new Set(), chatMode: 'all', chats: new Set(), media: true, tz: null, name: '',
  job: null, result: null, opts: null };
const XC_TZ = [-720, -660, -600, -570, -540, -480, -420, -360, -300, -240, -210, -180, -120, -60, 0, 60, 120, 180, 210, 240,
  270, 300, 330, 345, 360, 390, 420, 480, 525, 540, 570, 600, 630, 660, 720, 765, 780, 840];
const XC_FMT_NOTE = {
  html: 'One folder with index.html: case and device details, hash checks, contents, every part as a table, pictures. Print it to PDF from any browser.',
  wa_chats: 'Each chat as it looked in WhatsApp, in WhatsApp’s own text format, as CSV and as JSON, with the media.',
  csv: 'One CSV per part. Opens in Excel with every script shown correctly. Each time in UTC and in the chosen time zone.',
  json: 'One file for programs, with a schema name and version.',
  xlsx: 'One workbook, a sheet per part, with real dates, bold frozen headers and filters.',
  kml: 'Locations for Google Earth.', ics: 'Calendar events and reminders for calendar programs.', vcf: 'Contacts for address books.',
  package: 'Everything above in one ZIP with manifest.csv, the audit log and a README. Its SHA-256 goes in the audit log.',
};
const XC_NEEDS = { wa_chats: 'whatsapp', kml: 'locations', ics: 'calendar', vcf: 'contacts' };
const XC_TAGS = ['Key evidence', 'Relevant', 'Review'];

function xcTzLabel(m) {
  const s = m >= 0 ? '+' : '-', a = Math.abs(m);
  return `UTC${s}${String(Math.floor(a / 60)).padStart(2, '0')}:${String(a % 60).padStart(2, '0')}${m === 330 ? ' (IST, India)' : m === 0 ? ' (GMT)' : ''}`;
}
function xcPath(rel) { return '/api/export/f/' + String(rel).split('/').map(enc).join('/'); }
function xcWhen(name, t) {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})/.exec(name || '');
  if (m) return fmtFull(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]) / 1000);
  return t ? fmtFull(t) : '—';
}
function xcShort(x) { return x ? `${x.slice(0, 16)}…` : '—'; }
function xcCheck(checked, onchange, disabled) {
  const c = h('input', { type: 'checkbox', onchange: e => onchange(e.target.checked) });
  c.checked = !!checked; c.disabled = !!disabled;
  return c;
}

ROUTES.export = async () => {
  const page = h('div', { class: 'page xc' });
  const openAll = h('button', { class: 'btn', onclick: () => api.post('/api/case/exports/open', {}).then(r => toast(`Opened ${r.path}`)).catch(e => toast(e.message, true)) },
    svg(ICON.files), 'Open exports folder');
  page.append(h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Export'),
    h('p', { class: 'lede' }, 'Export the whole case or any part of it for a report, a colleague or the court. Each export goes into its own new folder in the case’s exports folder, with the SHA-256 of every file in manifest.csv and in the audit log. Nothing is overwritten and the evidence is never written to.')),
  openAll));
  const body = h('div', { class: 'xc-body' }, h('p', { class: 'muted' }, spinner(), ' Loading…'));
  const past = h('div', { class: 'panel xc-past' });
  page.append(body, past);
  mount(page);
  let o;
  try { o = await api.get('/api/case/export/options'); } catch (e) { body.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  XC.opts = o;
  if (XC.tz === null) XC.tz = o.tz;
  if (!XC.scopes.size) for (const s of o.scopes) if (s.count) XC.scopes.add(s.id);
  if (XC.job) xcProgress(body, XC.job); else xcForm(body);
  xcPast(past);
};

function xcForm(body) {
  const o = XC.opts;
  const scopeOn = id => XC.mode === 'whole' || XC.scopes.has(id);
  const sum = h('p', { class: 'xc-sum' });
  const go = h('button', { class: 'btn primary big', onclick: () => xcStart(body) }, svg(ICON.export), 'Export');
  const refresh = () => {
    // formats that need a part the examiner left out are off and say why
    for (const el of fmtList.querySelectorAll('[data-fmt]')) {
      const id = el.dataset.fmt, need = XC_NEEDS[id];
      const off = (need && !scopeOn(need)) || (id === 'wa_chats' && !o.whatsapp);
      el.classList.toggle('xc-off', !!off);
      el.querySelector('input').disabled = !!off;
      el.querySelector('.xc-why').textContent = off ? (id === 'wa_chats' && !o.whatsapp ? 'This case has no WhatsApp chat database.' : `Needs “${(o.scopes.find(s => s.id === need) || {}).label}” in the export.`) : '';
    }
    for (const el of scopeList.querySelectorAll('[data-scope]')) {
      const inp = el.querySelector('input'); inp.checked = scopeOn(el.dataset.scope); inp.disabled = XC.mode === 'whole';
    }
    tagRow.hidden = !XC.tagged;
    chatBox.hidden = XC.chatMode !== 'pick';
    const fm = [...XC.formats].filter(f => { const n = XC_NEEDS[f]; return !(n && !scopeOn(n)) && !(f === 'wa_chats' && !o.whatsapp); });
    const parts = XC.mode === 'whole' ? 'The whole case' : `${XC.scopes.size} part${XC.scopes.size === 1 ? '' : 's'}`;
    const lim = [XC.since || XC.until ? `${XC.since || 'start'} to ${XC.until || 'end'}` : null, XC.tagged ? 'bookmarked items only' : null,
      XC.chatMode === 'pick' ? `${XC.chats.size} chat${XC.chats.size === 1 ? '' : 's'}` : null].filter(Boolean);
    sum.textContent = `${parts} · ${fm.filter(f => f !== 'package').length} format${fm.length === 1 ? '' : 's'}${XC.formats.has('package') ? ' · in one evidence package' : ''}${lim.length ? ' · ' + lim.join(' · ') : ''} · times in ${xcTzLabel(XC.tz)}`;
    go.disabled = (XC.mode !== 'whole' && !XC.scopes.size) || !fm.filter(f => f !== 'package').length || (XC.chatMode === 'pick' && !XC.chats.size);
  };

  // ------------------------------------------------------------ what
  const modeBtn = (id, label) => h('button', { class: 'chip', 'aria-pressed': XC.mode === id ? 'true' : 'false', onclick: e => {
    XC.mode = id; for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-pressed', b === e.currentTarget ? 'true' : 'false'); refresh(); } }, label);
  const scopeList = h('div', { class: 'xc-grid' }, o.scopes.map(s => h('label', { class: 'xc-opt' + (s.count ? '' : ' xc-zero'), 'data-scope': s.id },
    xcCheck(scopeOn(s.id), on => { on ? XC.scopes.add(s.id) : XC.scopes.delete(s.id); refresh(); }),
    h('span', { class: 'xc-l' }, s.label), h('span', { class: 'xc-n' }, Number(s.count || 0).toLocaleString()))));
  const what = h('section', { class: 'panel' }, h('h2', null, 'What to export'),
    h('div', { class: 'chips xc-mode' }, modeBtn('whole', 'Whole case'), modeBtn('pick', 'Choose parts')), scopeList);

  // ------------------------------------------------------------ limits
  const dFrom = h('input', { class: 'input', type: 'date', value: XC.since, 'aria-label': 'From date', onchange: e => { XC.since = e.target.value; refresh(); } });
  const dTo = h('input', { class: 'input', type: 'date', value: XC.until, 'aria-label': 'To date', onchange: e => { XC.until = e.target.value; refresh(); } });
  const tagRow = h('div', { class: 'chips xc-tags' }, [...XC_TAGS, ''].map(t => {
    const b = h('button', { class: 'chip', 'aria-pressed': XC.tags.has(t) ? 'true' : 'false', onclick: () => {
      XC.tags.has(t) ? XC.tags.delete(t) : XC.tags.add(t); b.setAttribute('aria-pressed', XC.tags.has(t) ? 'true' : 'false'); refresh(); } }, t || 'No tag');
    return b;
  }), h('span', { class: 'faint xc-hint' }, 'None chosen: every bookmark.'));
  const chatFind = h('input', { class: 'input', type: 'search', placeholder: 'Find a chat', 'aria-label': 'Find a chat' });
  const chatList = h('div', { class: 'xc-chats', role: 'list' });
  const drawChats = () => {
    const q = chatFind.value.trim().toLowerCase();
    const rows = o.chats.filter(c => !q || `${c.title} ${c.ident} ${c.app}`.toLowerCase().includes(q));
    chatList.replaceChildren(...(rows.length ? rows.map(c => h('label', { class: 'xc-chat', role: 'listitem' },
      xcCheck(XC.chats.has(c.id), on => { on ? XC.chats.add(c.id) : XC.chats.delete(c.id); chatCount.textContent = `${XC.chats.size} chosen`; refresh(); }),
      h('span', { class: 'app-pill ' + String(c.app || '').replace(/\s/g, '.') }, c.app || ''),
      h('span', { class: 'xc-l' }, c.title || c.ident || 'Chat'), h('span', { class: 'xc-n' }, Number(c.messages || 0).toLocaleString()))) : [h('p', { class: 'muted' }, 'No chats match.')]));
  };
  chatFind.addEventListener('input', drawChats);
  const chatCount = h('span', { class: 'faint' }, `${XC.chats.size} chosen`);
  const chatBox = h('div', { class: 'xc-chatbox' }, h('div', { class: 'row' }, chatFind, chatCount), chatList);
  drawChats();
  const chatMode = (id, label) => h('button', { class: 'chip', 'aria-pressed': XC.chatMode === id ? 'true' : 'false', onclick: e => {
    XC.chatMode = id; for (const b of e.currentTarget.parentNode.children) b.setAttribute('aria-pressed', b === e.currentTarget ? 'true' : 'false'); refresh(); } }, label);
  const limits = h('section', { class: 'panel' }, h('h2', null, 'Limit to'),
    h('div', { class: 'xc-field' }, h('span', { class: 'xc-k' }, 'Dates'), h('div', { class: 'row xc-dates' }, dFrom, h('span', { class: 'muted' }, 'to'), dTo,
      h('button', { class: 'btn small ghost', onclick: () => { XC.since = XC.until = ''; dFrom.value = dTo.value = ''; refresh(); } }, 'Clear'))),
    h('p', { class: 'faint xc-hint' }, 'Whole days in the chosen time zone. Records without a time are left out when dates are set.'),
    h('div', { class: 'xc-field' }, h('span', { class: 'xc-k' }, 'Bookmarks'),
      h('label', { class: 'row xc-inline' }, xcCheck(XC.tagged, on => { XC.tagged = on; refresh(); }), 'Only bookmarked items')),
    tagRow,
    h('div', { class: 'xc-field' }, h('span', { class: 'xc-k' }, 'Chats'), h('div', { class: 'chips' }, chatMode('all', 'All chats'), chatMode('pick', 'Choose chats'))),
    chatBox);

  // ------------------------------------------------------------ formats and options
  const fmtList = h('div', { class: 'xc-fmts' }, o.formats.map(f => h('label', { class: 'xc-fmt' + (f.id === 'package' ? ' xc-pkg' : ''), 'data-fmt': f.id },
    xcCheck(XC.formats.has(f.id), on => { on ? XC.formats.add(f.id) : XC.formats.delete(f.id); refresh(); }),
    h('span', null, h('span', { class: 'xc-l' }, f.label), h('span', { class: 'xc-d' }, XC_FMT_NOTE[f.id] || ''), h('span', { class: 'xc-why' })))));
  const tz = h('select', { class: 'input', 'aria-label': 'Time zone', onchange: e => { XC.tz = Number(e.target.value); refresh(); } },
    [...new Set([...XC_TZ, XC.tz])].sort((x, y) => x - y).map(m => { const op = h('option', { value: String(m) }, xcTzLabel(m)); if (m === XC.tz) op.selected = true; return op; }));
  const nm = h('input', { class: 'input', type: 'text', maxlength: '40', value: XC.name, placeholder: 'Optional, e.g. for-court', 'aria-label': 'Export name',
    oninput: e => { XC.name = e.target.value; } });
  const formats = h('section', { class: 'panel' }, h('h2', null, 'Formats'), fmtList,
    h('div', { class: 'xc-optrow' },
      h('div', { class: 'field' }, h('label', null, 'Second time zone (UTC is always given)'), tz),
      h('div', { class: 'field' }, h('label', null, 'Name of the export folder'), nm)),
    h('label', { class: 'row xc-inline' }, xcCheck(XC.media && o.backup, on => { XC.media = on; }, !o.backup),
      o.backup ? 'Include WhatsApp photos, videos, voice notes and documents' : 'WhatsApp media cannot be included: the backup is not available (moved or locked).'),
    h('div', { class: 'xc-go' }, sum, go));

  body.replaceChildren(h('div', { class: 'xc-cols' }, h('div', { class: 'xc-col' }, what, limits), h('div', { class: 'xc-col' }, formats)));
  refresh();
}

async function xcStart(body) {
  const o = XC.opts;
  const req = { scope_mode: XC.mode, scopes: XC.mode === 'whole' ? [] : [...XC.scopes], formats: [...XC.formats],
    since_date: XC.since || null, until_date: XC.until || null, tagged_only: XC.tagged, tags: XC.tagged ? [...XC.tags] : [],
    chats: XC.chatMode === 'pick' ? [...XC.chats] : [], media: XC.media && o.backup, tz_minutes: XC.tz, name: XC.name.trim() };
  try {
    const r = await api.post('/api/case/export', req);
    XC.job = r.job;
    xcProgress(body, r.job);
  } catch (e) { toast(e.message, true); }
}

async function xcProgress(body, id) {
  const bar = h('i', { style: 'width:0%' });
  const msg = h('p', { class: 'muted' }, 'Starting…');
  const cancel = h('button', { class: 'btn', onclick: () => { cancel.disabled = true; cancel.textContent = 'Cancelling…'; api.post(`/api/jobs/${id}/cancel`, {}).catch(() => {}); } }, 'Cancel');
  body.replaceChildren(h('section', { class: 'panel xc-run' }, h('h2', null, 'Exporting'), h('div', { class: 'bar big' }, bar), msg,
    h('div', { class: 'row', style: 'justify-content:flex-end' }, cancel)));
  for (;;) {
    let j;
    try { j = await api.get(`/api/jobs/${id}`); } catch (e) { msg.textContent = e.message; XC.job = null; return; }
    bar.style.width = `${Math.round((j.progress || 0) * 100)}%`;
    msg.textContent = j.message || '';
    if (j.status !== 'running') {
      XC.job = null;
      if (S.route !== 'export') return;
      if (j.status === 'done') { XC.result = j.result; xcDone(body, j.result); } else xcFailed(body, j.error);
      const past = $('.xc-past'); if (past) xcPast(past);
      return;
    }
    if (S.route !== 'export' || !document.body.contains(bar)) return;  // left the page: the job goes on, the page picks it up again
    await new Promise(r => setTimeout(r, 400));
  }
}

function xcFailed(body, err) {
  const cancelled = /cancel/i.test(err || '');
  body.replaceChildren(h('section', { class: 'panel xc-run' }, h('h2', null, cancelled ? 'Export cancelled' : 'Export failed'),
    h('p', { class: cancelled ? 'muted' : 'err' }, err || 'It did not finish.'),
    h('div', { class: 'row' }, h('button', { class: 'btn primary', onclick: () => xcForm(body) }, 'Back to the choices'))));
}

function xcDone(body, r) {
  const actions = [];
  if (r.open) actions.push(h('a', { class: 'btn primary', href: xcPath(r.open), target: '_blank', rel: 'noopener' }, svg(ICON.open), 'Open the report'));
  if (r.package) actions.push(h('a', { class: 'btn primary', href: xcPath(`${r.folder}/${r.package.file}`) + '?download=1', download: r.package.file }, svg(ICON.down), 'Download the evidence package'));
  actions.push(h('button', { class: 'btn', onclick: () => api.post('/api/case/exports/open', { name: r.folder }).catch(e => toast(e.message, true)) }, svg(ICON.files), 'Show in folder'));
  actions.push(h('button', { class: 'btn', onclick: () => xcForm(body) }, 'New export'));
  const rec = Object.entries(r.records || {}).filter(([, n]) => n).map(([k, n]) => `${k} ${Number(n).toLocaleString()}`).join(' · ');
  body.replaceChildren(h('section', { class: 'panel xc-run' }, h('h2', null, 'Export ready'),
    h('dl', { class: 'kv' },
      h('dt', null, 'Folder'), h('dd', { class: 'mono' }, `exports/${r.folder}`),
      h('dt', null, 'Files'), h('dd', null, `${Number(r.files).toLocaleString()} (${size(r.bytes)}), made in ${r.seconds} s`),
      h('dt', null, 'manifest.csv SHA-256'), h('dd', { class: 'mono' }, r.manifest_sha256 || '—'),
      r.package ? [h('dt', null, 'Evidence package'), h('dd', { class: 'mono' }, r.package.file)] : null,
      r.package ? [h('dt', null, 'Its SHA-256'), h('dd', { class: 'mono' }, r.package.sha256)] : null,
      h('dt', null, 'Records'), h('dd', null, rec || 'No records matched the limits.'),
      r.whatsapp_chats ? [h('dt', null, 'WhatsApp chats'), h('dd', null, Number(r.whatsapp_chats).toLocaleString())] : null),
    h('p', { class: 'faint' }, 'The export, the SHA-256 of every file and of the manifest are recorded in the case audit log.'),
    h('div', { class: 'row xc-actions' }, actions)));
}

async function xcPast(el) {
  el.replaceChildren(h('h2', null, 'Earlier exports'), h('p', { class: 'muted' }, spinner(), ' Loading…'));
  let r;
  try { r = await api.get('/api/case/exports'); } catch (e) { el.replaceChildren(h('h2', null, 'Earlier exports'), h('p', { class: 'err' }, e.message)); return; }
  const items = r.items || [];
  const head = h('div', { class: 'xc-pasthead' }, h('h2', null, `Earlier exports (${items.length.toLocaleString()})`),
    h('span', { class: 'faint mono xc-folder' }, r.folder || ''));
  if (!items.length) { el.replaceChildren(head, h('p', { class: 'muted' }, 'Nothing has been exported from this case yet.')); return; }
  const tb = h('tbody');
  for (const x of items) {
    const files = h('tr', { class: 'xc-files', hidden: true });
    const verifyOut = h('span', { class: 'xc-vres' });
    const acts = [];
    if (x.folder && x.report) acts.push(h('a', { class: 'btn small', href: xcPath(`${x.name}/${x.report}`), target: '_blank', rel: 'noopener' }, 'Open report'));
    if (x.folder && x.package) acts.push(h('a', { class: 'btn small', href: xcPath(`${x.name}/${x.package}`) + '?download=1', download: x.package.split('/').pop() }, svg(ICON.down), 'ZIP'));
    if (!x.folder) acts.push(h('a', { class: 'btn small', href: xcPath(x.name) + '?download=1', download: x.name }, svg(ICON.down), 'Download'));
    if (x.folder) {
      acts.push(h('button', { class: 'btn small ghost', 'aria-expanded': 'false', onclick: e => {
        files.hidden = !files.hidden; e.currentTarget.setAttribute('aria-expanded', files.hidden ? 'false' : 'true'); } }, 'Files'));
      const vb = h('button', { class: 'btn small ghost', title: 'Hash every file again and compare with manifest.csv and the audit log', onclick: async () => {
        vb.disabled = true; verifyOut.replaceChildren(spinner());
        try {
          const v = await api.post('/api/case/exports/verify', { name: x.name });
          verifyOut.replaceChildren(v.ok ? h('span', { class: 'badge ok' }, `Unchanged (${v.checked} files)`)
            : h('span', { class: 'badge bad', title: [...v.changed, ...v.missing].join(', ') },
              v.changed.length || v.missing.length ? `${v.changed.length} changed, ${v.missing.length} missing` : (!v.manifest_ok ? 'Manifest differs from the audit log' : 'Package differs from the audit log')));
        } catch (e) { verifyOut.replaceChildren(h('span', { class: 'badge bad' }, e.message)); }
        vb.disabled = false;
      } }, 'Check');
      acts.push(vb);
      acts.push(h('button', { class: 'btn small ghost', onclick: () => api.post('/api/case/exports/open', { name: x.name }).catch(e => toast(e.message, true)) }, 'Folder'));
      files.append(h('td', { colspan: '6' }, h('div', { class: 'xc-flist' }, h('table', { class: 'table' },
        h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, 'SHA-256'))),
        h('tbody', null, (x.list || []).map(f => h('tr', null,
          h('td', { class: 'mono' }, h('a', { href: xcPath(`${x.name}/${f.path}`) + '?download=1', download: f.path.split('/').pop() }, f.path)),
          h('td', { class: 'num' }, size(f.size)), h('td', { class: 'mono faint' }, f.sha256 || 'not recorded')))))),
        x.files > (x.list || []).length ? h('p', { class: 'faint' }, `First ${(x.list || []).length} of ${x.files.toLocaleString()} files; manifest.csv in the folder lists all.`) : null));
    }
    const hash = x.folder ? x.manifest_sha256 : x.sha256;
    tb.append(h('tr', null,
      h('td', { class: 'xc-when' }, xcWhen(x.name, x.time)),
      h('td', { class: 'xc-name' }, h('div', { class: 'mono' }, x.name), h('div', { class: 'faint' }, x.folder ? (x.package ? 'Evidence package' : 'Export folder') : 'Single file')),
      h('td', { class: 'num' }, Number(x.files || 0).toLocaleString()),
      h('td', { class: 'num' }, size(x.bytes)),
      h('td', { class: 'mono faint', title: hash || '' }, hash ? h('span', null, x.folder ? 'manifest ' : '', xcShort(hash)) : 'not recorded'),
      h('td', { class: 'xc-acts' }, h('div', { class: 'row' }, acts, verifyOut))), files);
  }
  el.replaceChildren(head, h('div', { class: 'xc-tablewrap' }, h('table', { class: 'table xc-table' },
    h('thead', null, h('tr', null, h('th', null, 'Exported'), h('th', null, 'Name'), h('th', { class: 'num' }, 'Files'), h('th', { class: 'num' }, 'Size'), h('th', null, 'SHA-256'), h('th', null, ''))),
    tb)));
}
