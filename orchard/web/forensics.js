'use strict';
/* Spyware checks, keychain summary, recovered SQLite records, backup comparison and sysdiagnose pages.
   Uses the helpers of app.js (h, api, mount, ROUTES, NAV, ICON, fmtFull, size, toast).
   Evidence text is inserted as text nodes only. Web addresses are shown as text, never as links. */

Object.assign(ICON, {
  checks: '<path d="M10 2.5l6 2.5v4.5c0 3.8-2.6 6.6-6 8-3.4-1.4-6-4.2-6-8V5z"/><circle cx="9.5" cy="9.5" r="2.3"/><path d="M11.2 11.2l2 2"/>',
  keychain: '<circle cx="7" cy="10" r="3.5"/><path d="M10.5 10h7M15 10v3M17.5 10v2"/>',
  recovered: '<path d="M4 6h12l-1 11H5z"/><path d="M3 6h14M8 6V4h4v2"/><path d="M8 11.5l2-2 2 2M10 9.5V15"/>',
  compare: '<rect x="2.5" y="4" width="6" height="12" rx="1.2"/><rect x="11.5" y="4" width="6" height="12" rx="1.2"/><path d="M9 8h2M9 12h2"/>',
  sysdiag: '<rect x="3" y="3.5" width="14" height="13" rx="2"/><path d="M6 8l2.5 2L6 12M10.5 12.5h4"/>',
});
(function addNav() {
  const i = NAV.findIndex(x => x && x[0] === 'bookmarks');
  const at = i > 0 && NAV[i - 1] === null ? i - 1 : (i >= 0 ? i : NAV.length);
  NAV.splice(at, 0, null, ['checks', 'Spyware checks'], ['keychain', 'Keychain'], ['recovered', 'Recovered records'],
    ['compare', 'Compare backups'], ['sysdiag', 'Sysdiagnose']);
})();

const fxN = (n, one, many) => `${Number(n || 0).toLocaleString()} ${n === 1 ? one : (many || one + 's')}`;
const fxHash = x => x ? `${x.slice(0, 12)}…` : '—';
const fxSev = { critical: ['Indicator match', 'bad'], high: ['Signs of tampering', 'bad'], medium: ['Lead to review', 'warn'], info: ['For the record', 'dim'] };
function fxHead(title, lede, ...actions) {
  return h('div', { class: 'page-head' }, h('div', null, h('h1', null, title), h('p', { class: 'lede' }, lede)),
    actions.length ? h('div', { class: 'row', style: 'gap:8px;flex-wrap:wrap' }, actions) : null);
}
function fxTable(head, rows, empty, grid) {  // grid: the scrolling one-line-per-row layout of the SQLite viewer
  if (!rows.length) return h('p', { class: 'empty small' }, empty || 'Nothing to show.');
  const t = h('table', { class: 'table' },
    h('thead', null, h('tr', null, head.map(([t, c]) => h('th', { class: c || null }, t)))),
    h('tbody', null, rows));
  return grid ? h('div', { class: 'tablewrap' }, t) : h('div', { style: 'overflow-x:auto' }, t);
}
function fxB64(buf) {
  const b = new Uint8Array(buf); let s = '';
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return btoa(s);
}
async function fxJob(id, status) {
  for (;;) {
    let j;
    try { j = await api.get(`/api/jobs/${id}`); } catch (e) { status.textContent = e.message; return null; }
    status.textContent = `${j.message || ''}${j.status === 'running' ? ` (${Math.round((j.progress || 0) * 100)}%)` : ''}`;
    if (j.status === 'error') { status.textContent = j.error || 'It did not finish.'; toast(j.error || 'Failed', true); return null; }
    if (j.status !== 'running') return j;
    await new Promise(r => setTimeout(r, 400));
  }
}
function fxRunButton(label, start, after, secondary) {
  const st = h('span', { class: 'muted', style: 'font-size:13px' });
  const b = h('button', { class: secondary ? 'btn' : 'btn primary', onclick: async () => {
    b.disabled = true;
    try { const r = await start(); const j = await fxJob(r.job, st); if (j) { toast(j.message || 'Done'); after(); } }
    catch (e) { toast(e.message, true); st.textContent = e.message; }
    finally { b.disabled = false; }
  } }, label);
  return [b, st];
}
const fxVal = v => v === null || v === undefined ? h('span', { class: 'faint' }, 'NULL')
  : (typeof v === 'object' && v.blob !== undefined) ? h('span', { class: 'mono faint', title: v.hex }, `blob, ${v.blob} bytes`)
  : String(v);

// ------------------------------------------------------------- spyware checks
ROUTES.checks = async () => {
  const r = await api.get('/api/case/ioc');
  const run = r.last_run;
  const file = h('input', { type: 'file', accept: '.stix2,.json,application/json', hidden: true });
  const imp = h('button', { class: 'btn', onclick: () => file.click() }, 'Import indicators (STIX 2)');
  file.addEventListener('change', async () => {
    const f = file.files[0]; if (!f) return;
    imp.disabled = true;
    try { const x = await api.post('/api/case/ioc/import', { name: f.name, data: fxB64(await f.arrayBuffer()) });
      toast(x.duplicate ? 'This file is already in the case' : `Imported ${fxN(x.indicators, 'indicator')}. Run the checks again.`); ROUTES.checks(); }
    catch (e) { toast(e.message, true); } finally { imp.disabled = false; file.value = ''; }
  });
  const [btn, st] = fxRunButton(run ? 'Run the checks again' : 'Run the checks', () => api.post('/api/case/ioc/run'), () => ROUTES.checks());
  const page = h('div', { class: 'page' }, fxHead('Spyware checks',
    'Compares this backup with published indicators of spyware and stalkerware: domains, process names, file paths, e-mail addresses, app IDs and configuration profiles. A match is a lead for an expert, not proof; no match does not mean the phone is clean. Orchard never goes online for this.',
    imp, btn, st), file);
  const files = r.files || [];
  const have = files.filter(f => f.present);
  if (!have.length) page.append(h('div', { class: 'warn-box', style: 'margin-bottom:12px' },
    h('b', null, 'No indicator files are installed yet. '),
    'Run ', h('span', { class: 'mono' }, 'python tools\\fetch_iocs.py'), ' once to download the pinned snapshot (MVT, Amnesty International, Echap), or import STIX 2 files for this case. The checks that need no indicators (tampering signs, calendar, shutdown log, profiles, Lockdown Mode) run anyway.'));
  if (run) {
    const c = run.counts || {};
    page.append(h('div', { class: 'stats', style: 'margin-bottom:14px' },
      ['critical', 'high', 'medium', 'info'].map(s => h('div', { class: 'stat' }, h('div', { class: 'v' }, (c[s] || 0).toLocaleString()), h('div', { class: 'l' }, fxSev[s][0]))),
      h('div', { class: 'stat' }, h('div', { class: 'v' }, (run.indicators || 0).toLocaleString()), h('div', { class: 'l' }, 'Indicators compared'))));
    page.append(h('p', { class: 'muted', style: 'margin:-4px 0 12px' }, `Last run ${fmtFull(Date.parse(run.finished) / 1000)}. SHA-256 over the indicator files used: `, h('span', { class: 'mono' }, run.snapshot_sha256 || 'none (no indicator files)'), '. Recorded in the audit log.'));
  }
  const fs = r.findings || [];
  page.append(h('div', { class: 'panel' }, h('h2', null, run ? `Findings (${fs.length})` : 'Findings'),
    run ? fxTable([['Severity'], ['What was found'], ['Matched indicator'], ['Where'], ['Value'], ['Time', 'num']], fs.map(f => h('tr', null,
      h('td', null, h('span', { class: 'badge ' + fxSev[f.severity][1] }, fxSev[f.severity][0])),
      h('td', null, h('div', { class: 'tcell-t' }, f.title), f.detail ? h('div', { class: 'tcell-s' }, f.detail) : null),
      h('td', null, f.ioc_value ? h('div', null, h('div', { class: 'mono' }, f.ioc_value), h('div', { class: 'tcell-s' }, [f.ioc_name, f.ioc_file].filter(Boolean).join(' · '))) : h('span', { class: 'faint' }, '—')),
      h('td', null, h('div', null, f.artifact || ''), h('div', { class: 'tcell-s mono' }, [f.domain && f.path ? `${f.domain}/${f.path}` : f.path, f.src_table ? `${f.src_table} row ${f.src_rowid ?? '?'}` : null].filter(Boolean).join(' · '))),
      h('td', { class: 'mono', style: 'min-width:160px;max-width:360px;overflow-wrap:anywhere;font-size:12px' }, f.value || '—'),
      h('td', { class: 'num', style: 'font-size:12px;min-width:120px;white-space:normal' }, f.ts ? fmtFull(f.ts) : '—'))), 'Nothing matched.')
      : h('p', { class: 'empty small' }, 'The checks have not been run for this case yet.')));
  if (run) page.append(h('div', { class: 'panel' }, h('h2', null, 'What was checked'), fxTable([['Check'], ['Result'], ['Records examined', 'num'], ['Findings', 'num']],
    run.checks.map(c => h('tr', null, h('td', null, c.label),
      h('td', null, h('span', { class: 'badge ' + ({ checked: 'ok', error: 'bad', no_indicators: 'warn' }[c.status] || 'dim') },
        ({ checked: 'Checked', not_in_backup: 'Not in this backup', not_acquired: 'Not acquired', unavailable: 'Not available', error: 'Could not be read', no_indicators: 'No indicators' }[c.status] || c.status)),
        c.note ? h('div', { class: 'tcell-s' }, c.note) : null),
      h('td', { class: 'num' }, c.examined != null ? c.examined.toLocaleString() : '—'), h('td', { class: 'num' }, c.findings))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Indicator files'), fxTable([['File'], ['Source and licence'], ['State'], ['Indicators', 'num'], ['SHA-256']],
    files.map(f => h('tr', null, h('td', { class: 'mono' }, f.path),
      h('td', null, f.origin === 'imported' ? 'Imported into this case' : `${f.publisher || ''} · ${f.licence || ''}`),
      h('td', null, h('span', { class: 'badge ' + ({ verified: 'ok', imported: 'ok', updated: 'warn', changed: 'bad', missing: 'dim' }[f.state] || 'dim') },
        ({ verified: 'Matches pinned hash', imported: 'Imported', updated: 'Newer version (recorded)', changed: 'Differs from pinned hash', missing: 'Not downloaded' }[f.state] || f.state)),
        f.origin === 'imported' ? h('button', { class: 'btn small ghost', style: 'margin-left:6px', onclick: async () => {
          try { await api.del(`/api/case/ioc/import/${enc(f.path)}`); toast('Removed from the case (kept in iocs/removed)'); ROUTES.checks(); } catch (e) { toast(e.message, true); } } }, 'Remove') : null),
      h('td', { class: 'num' }, (((run && run.files) || []).find(x => x.path === f.path) || {}).indicators ?? '—'),
      h('td', { class: 'mono faint' }, fxHash(f.sha256 || f.pinned_sha256))))),
    h('p', { class: 'muted', style: 'margin-top:8px' }, 'Licences and attribution: orchard/iocs/README.md. The checks are Orchard’s own code; no MVT code is used.')));
  mount(page);
};

// ------------------------------------------------------------------ keychain
ROUTES.keychain = async () => {
  const r = await api.get('/api/case/keychain?first=1');
  const page = h('div', { class: 'page' }, fxHead('Keychain',
    'Passwords and keys the iPhone put in its encrypted backup. Only names are shown; a password is shown only when you ask for it, and each time is written to the audit log. Items locked to this phone’s hardware cannot be opened from a backup.'));
  const why = { not_encrypted: 'This backup is not encrypted. Apple only puts the keychain in encrypted backups.', locked: 'The backup is still locked. Open the case with its password.',
    not_in_backup: 'There is no keychain-backup.plist in this backup.', unavailable: 'The backup for this case is not available (moved, or still locked).' };
  if (r.status !== 'ok') { page.append(h('div', { class: 'panel' }, h('p', { class: 'empty' }, why[r.status] || r.status))); mount(page); return; }
  page.append(h('div', { class: 'stats', style: 'margin-bottom:14px' },
    [[r.total, 'Items in the backup'], [r.not_recoverable.length, 'Locked to this phone'], [r.groups.length, 'Apps and services (access groups)'], [r.wifi.length, 'Wi-Fi networks'], [r.web.length, 'Website accounts']]
      .map(([n, l]) => h('div', { class: 'stat' }, h('div', { class: 'v' }, Number(n).toLocaleString()), h('div', { class: 'l' }, l)))));
  const reveal = it => {
    const out = h('span');
    const b = h('button', { class: 'btn small', onclick: async () => {
      if (!b.dataset.armed) { b.dataset.armed = '1'; b.textContent = 'Show it (logged)'; b.classList.add('primary'); return; }
      b.disabled = true;
      try { const x = await api.post('/api/case/keychain/reveal', { ref: it.ref });
        out.replaceChildren(h('span', { class: 'mono' }, x.secret_text ?? (x.secret_base64 ? `base64 ${x.secret_base64}` : '(empty)'))); b.remove(); }
      catch (e) { toast(e.message, true); b.disabled = false; }
    } }, 'Show password');
    return h('td', null, it.has_secret ? [b, out] : h('span', { class: 'faint' }, 'No secret stored'));
  };
  const flags = it => it.deleted ? h('span', { class: 'badge warn' }, 'Deleted') : '';
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Wi-Fi networks'), fxTable([['Network'], ['Created', 'num'], ['Changed', 'num'], ['Password'], ['']],
    r.wifi.map(it => h('tr', null, h('td', null, it.account || '—'), h('td', { class: 'num' }, it.created ? fmtFull(it.created) : '—'), h('td', { class: 'num' }, it.modified ? fmtFull(it.modified) : '—'), reveal(it), h('td', null, flags(it)))),
    'No Wi-Fi passwords in the keychain.')));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Website and internet accounts'), fxTable([['Site'], ['Account'], ['Saved by'], ['Changed', 'num'], ['Password'], ['']],
    r.web.map(it => h('tr', null, h('td', { class: 'mono' }, it.server || '—'), h('td', null, it.account || '—'), h('td', { class: 'mono faint' }, it.agrp), h('td', { class: 'num' }, it.modified ? fmtFull(it.modified) : '—'), reveal(it), h('td', null, flags(it)))),
    'No internet passwords in the keychain.')));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Which apps keep secrets'), h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Count of items per access group. The group names the app or Apple service that stored them.'),
    fxTable([['Access group'], ['Items', 'num'], ['Passwords', 'num'], ['Internet passwords', 'num'], ['Keys', 'num']],
      r.groups.map(g => h('tr', null, h('td', { class: 'mono' }, g.agrp), h('td', { class: 'num' }, g.items), h('td', { class: 'num' }, g.passwords), h('td', { class: 'num' }, g.internet), h('td', { class: 'num' }, g.keys))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Other app passwords and tokens'), fxTable([['Access group'], ['Service'], ['Account'], ['Changed', 'num'], ['Value']],
    r.other.map(it => h('tr', null, h('td', { class: 'mono faint' }, it.agrp), h('td', { class: 'mono' }, it.service || '—'), h('td', null, it.account || '—'), h('td', { class: 'num' }, it.modified ? fmtFull(it.modified) : '—'), reveal(it))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, `Locked to this phone (${r.not_recoverable.length})`),
    h('p', { class: 'muted', style: 'margin-top:-6px' }, 'These items use a “this device only” protection class, or their key could not be unwrapped. Only an extraction from the phone itself can open them.'),
    fxTable([['Item'], ['Kind'], ['Protection class'], ['Reason']], r.not_recoverable.map(x => h('tr', null, h('td', { class: 'mono' }, x.ref), h('td', null, x.kind), h('td', null, x.class), h('td', { class: 'muted' }, x.why))), 'Every item could be opened.')));
  page.append(h('p', { class: 'muted' }, 'Decryption method after iLEAPP’s keychain module (MIT licence).'));
  mount(page);
};

// ---------------------------------------------------------- recovered records
const FX_STATUS = { deleted: ['Deleted', 'bad'], 'older version': ['Older version', 'warn'], 'deleted (row number not recovered)': ['Deleted, row number lost', 'bad'] };
ROUTES.recovered = async (parts, params) => {
  parts = parts || []; params = params || new URLSearchParams();
  const r = await api.get('/api/case/recovered');
  const [btn, st] = fxRunButton('Recover from the usual databases', () => api.post('/api/case/recovered', {}), () => ROUTES.recovered([]));
  if (!r.backup_available) btn.disabled = true;
  const sel = h('select', { class: 'input', 'aria-label': 'Choose another database', style: 'max-width:420px' }, h('option', { value: '' }, 'Choose another database…'),
    (r.candidates || []).map(c => h('option', { value: c.file_id }, `${c.domain} / ${c.path} (${size(c.size)})`)));
  const [btn2, st2] = fxRunButton('Recover from this database', () => {
    if (!sel.value) throw new Error('Choose a database first.');
    return api.post('/api/case/recovered', { file_ids: [sel.value] });
  }, () => ROUTES.recovered([]), true);
  const page = h('div', { class: 'page' }, fxHead('Recovered records',
    'Rows that are no longer in a database but whose bytes survive: in WAL frames SQLite has not applied, in pages the WAL replaces, in free blocks, in unallocated space and on freelist pages. Each row keeps the page, byte offset and frame it came from. Values are shown as stored. Only the decrypted working copies are read.',
    btn, st), h('div', { class: 'row', style: 'gap:8px;margin:-6px 0 14px;flex-wrap:wrap' }, sel, btn2, st2));
  if (r.defaults && r.defaults.length) page.append(h('p', { class: 'muted', style: 'margin:-6px 0 12px' }, 'The usual databases in this backup: ' + r.defaults.map(d => d.label).join(', ') + '.'));
  const files = r.files || [];
  if (!files.length) { page.append(h('div', { class: 'panel' }, h('p', { class: 'empty' }, 'Nothing recovered yet. Start with the usual databases.'))); mount(page); return; }
  const best = files.slice().sort((a, b) => b.records - a.records)[0];
  const fid = Number(parts[0] || best.id);
  const cur = files.find(f => f.id === fid) || files[0];
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Databases read'), fxTable([['Database'], ['Recovered', 'num'], ['WAL frames (applied)', 'num'], ['Freelist pages', 'num'], ['Pages', 'num'], ['Working copy SHA-256'], ['']],
    files.map(f => h('tr', { class: 'clickable' + (f.id === cur.id ? ' selected' : ''), onclick: () => go(`/recovered/${f.id}`) },
      h('td', null, h('div', { class: 'tcell-t' }, f.label), h('div', { class: 'tcell-s mono' }, `${f.domain}/${f.path}`), f.note ? h('div', { class: 'tcell-s' }, f.note) : null),
      h('td', { class: 'num' }, f.records.toLocaleString()), h('td', { class: 'num' }, `${f.wal_frames} (${f.wal_valid})`), h('td', { class: 'num' }, f.freelist_pages),
      h('td', { class: 'num' }, f.pages.toLocaleString()), h('td', { class: 'mono faint' }, fxHash(f.working_sha256)), h('td', { class: 'faint', style: 'white-space:nowrap' }, f.built_at ? fmtFull(Date.parse(f.built_at) / 1000) : '—'))))));
  const table = params.get('table') || (cur.tables[0] || {}).tbl;
  page.append(h('div', { class: 'chips', style: 'margin:4px 0 10px' }, cur.tables.map(t => h('button', { class: 'chip', 'aria-pressed': t.tbl === table ? 'true' : 'false',
    onclick: () => go(`/recovered/${cur.id}?table=${enc(t.tbl)}`) }, `${t.tbl} · ${t.n}`))));
  const grid = h('div', { class: 'panel' });
  page.append(grid);
  mount(page);
  if (!table) { grid.append(h('p', { class: 'empty small' }, 'No records were recovered from this database.')); return; }
  let offset = 0;
  const load = async () => {
    const x = await api.get(`/api/case/recovered/records?file=${cur.id}&table=${enc(table)}&offset=${offset}&limit=100`);
    const cols = (x.rows[0] || {}).columns || [];
    grid.replaceChildren(h('h2', null, `${table}: ${fxN(x.total, 'record')}`),
      h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Deleted: the row number is gone from the live table. Older version: the row exists with different values now. Partial: some bytes were overwritten.'),
      fxTable([['Status'], ['Row', 'num'], ['From'], ...cols.map(c => [c])], x.rows.map(rw => h('tr', null,
        h('td', null, h('span', { class: 'badge ' + (FX_STATUS[rw.status] || ['', 'dim'])[1] }, (FX_STATUS[rw.status] || [rw.status])[0]), rw.partial ? h('span', { class: 'badge warn', style: 'margin-left:4px', title: rw.note || '' }, 'Partial') : null),
        h('td', { class: 'num' }, rw.rowid ?? '—'),
        h('td', { class: 'tcell-s', style: 'white-space:nowrap' }, h('div', null, rw.source), h('div', { class: 'mono' }, `page ${rw.page}, offset ${rw.offset}${rw.frame ? `, frame ${rw.frame}` : ''}`)),
        ...rw.vals.map(v => h('td', { class: 'mono', title: typeof v === 'string' ? v : null }, fxVal(v))))), null, true),
      h('div', { class: 'pager' },
        offset > 0 ? h('button', { class: 'btn small', onclick: () => { offset = Math.max(0, offset - 100); load(); } }, 'Previous') : '',
        h('span', { class: 'muted' }, ` ${offset + 1}–${Math.min(offset + 100, x.total)} of ${x.total.toLocaleString()} `),
        offset + 100 < x.total ? h('button', { class: 'btn small', onclick: () => { offset += 100; load(); } }, 'Next') : ''));
  };
  await load();
};

// ------------------------------------------------------------ compare backups
ROUTES.compare = async () => {
  const r = await api.get('/api/case/compare');
  const page = h('div', { class: 'page' }, fxHead('Compare backups',
    'Two backups of the same iPhone, side by side: files added, removed and changed, and the messages, WhatsApp messages and calls that were in the older backup but are gone from the newer one. Each comparison is saved in the case folder and written to the audit log.'));
  const start = async (body, st) => {
    try { const x = await api.post('/api/case/compare', body); const j = await fxJob(x.job, st); if (j) { toast('Comparison finished'); ROUTES.compare(); } }
    catch (e) { toast(e.message, true); st.textContent = e.message; }
  };
  const cases = r.cases || [];
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Other cases of this phone'), h('p', { class: 'muted', style: 'margin-top:-6px' }, `UDID ${r.udid || 'unknown'}.`),
    fxTable([['Case'], ['Backup made', 'num'], ['']], cases.map(c => {
      const st = h('span', { class: 'muted' });
      return h('tr', null, h('td', null, h('div', { class: 'tcell-t' }, c.case_number || c.name), h('div', { class: 'tcell-s mono' }, c.folder)),
        h('td', { class: 'num' }, c.last_backup ? fmtFull(c.last_backup) : '—'),
        h('td', null, h('button', { class: 'btn small', disabled: !r.backup_available || !c.backup_root, onclick: e => { e.target.disabled = true; start({ folder: c.folder }, st); } }, 'Compare'), ' ', st));
    }), 'No other Orchard case of this phone was found in the case folders.')));
  const path = h('input', { class: 'input', placeholder: 'Backup folder (named after the UDID)', 'aria-label': 'Older backup folder (named after the UDID)' });
  const pw = h('input', { class: 'input', type: 'password', placeholder: 'Backup password, if encrypted', 'aria-label': 'Older backup password, if encrypted', autocomplete: 'off' });
  const st2 = h('span', { class: 'muted' });
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Or a backup folder'), h('div', { style: 'display:grid;grid-template-columns:minmax(260px,2fr) minmax(200px,1fr) auto auto;gap:8px;align-items:center' }, path, pw,
    h('button', { class: 'btn', disabled: !r.backup_available, onclick: () => { if (path.value.trim()) start({ backup_path: path.value.trim(), password: pw.value }, st2); } }, 'Compare'), st2)));
  const L = r.latest;
  if (L) {
    const roleOf = x => x.role === 'older' ? 'Older' : 'Newer';
    page.append(h('div', { class: 'panel' }, h('h2', null, 'Latest comparison'),
      h('dl', { class: 'kv' },
        h('dt', null, `${roleOf(L.this)} backup`), h('dd', null, `This case · ${L.this.last_backup ? fmtFull(L.this.last_backup) : '—'}`),
        h('dt', null, `${roleOf(L.other)} backup`), h('dd', null, `${L.other.label} · ${L.other.last_backup ? fmtFull(L.other.last_backup) : '—'}`),
        h('dt', null, 'Saved as'), h('dd', { class: 'mono' }, `compare/${L.file}`), h('dt', null, 'SHA-256'), h('dd', { class: 'mono' }, L.sha256)),
      h('div', { class: 'stats', style: 'margin-top:12px' },
        [[L.files.added, 'Files added'], [L.files.removed, 'Files removed'], [L.files.changed, 'Files changed'],
         ...L.databases.map(d => [d.missing ?? '—', `${d.label}: gone from the newer backup`])].map(([n, l]) => h('div', { class: 'stat' }, h('div', { class: 'v' }, typeof n === 'number' ? n.toLocaleString() : n), h('div', { class: 'l' }, l))))));
    for (const d of L.databases) {
      if (d.error) { page.append(h('div', { class: 'panel' }, h('h2', null, d.label), h('p', { class: 'empty small' }, d.error))); continue; }
      const keys = Object.keys(((d.missing_list[0] || d.changed_list[0] || {}).values) || ((d.changed_list[0] || {}).older || {}).values || {});
      page.append(h('div', { class: 'panel' }, h('h2', null, `${d.label}: ${fxN(d.missing, 'row')} gone, ${fxN(d.changed, 'row')} changed, ${fxN(d.added, 'row')} new`),
        h('p', { class: 'muted', style: 'margin-top:-6px' }, `${d.table} in ${d.older_path}. ${d.time_note}`),
        fxTable([[d.pk, 'num'], ['Time', 'num'], ...keys.map(k => [k])], d.missing_list.slice(0, 500).map(x => h('tr', null,
          h('td', { class: 'num' }, x.pk), h('td', { class: 'num' }, x.ts ? fmtFull(x.ts) : '—'), ...keys.map(k => h('td', { class: 'mono', style: 'max-width:340px;overflow-wrap:anywhere' }, fxVal(x.values[k]))))),
          'No rows are missing from the newer backup.'),
        d.changed_list.length ? h('details', null, h('summary', null, `Changed rows (${d.changed_list.length})`), fxTable([[d.pk, 'num'], ['Older'], ['Newer']],
          d.changed_list.slice(0, 300).map(x => h('tr', null, h('td', { class: 'num' }, x.pk), h('td', { class: 'mono' }, JSON.stringify(x.older.values)), h('td', { class: 'mono' }, JSON.stringify(x.newer.values)))))) : null));
    }
    const flist = (title, rows, cols) => h('details', { class: 'panel' }, h('summary', null, `${title} (${rows.length.toLocaleString()}${rows.length >= 5000 ? '+' : ''})`),
      fxTable(cols.map(c => [c[0], c[2]]), rows.slice(0, 1000).map(x => h('tr', null, cols.map(c => h('td', { class: c[2] || 'mono' }, c[1](x)))))));
    page.append(flist('Files removed since the older backup', L.files.removed_list, [['File', x => `${x.domain}/${x.path}`], ['Size', x => size(x.size), 'num']]));
    page.append(flist('Files added', L.files.added_list, [['File', x => `${x.domain}/${x.path}`], ['Size', x => size(x.size), 'num']]));
    page.append(flist('Files changed', L.files.changed_list, [['File', x => `${x.domain}/${x.path}`], ['Older size', x => size(x.older_size), 'num'], ['Newer size', x => size(x.newer_size), 'num']]));
    page.append(h('p', { class: 'muted' }, L.files.note));
  }
  mount(page);
};

// ---------------------------------------------------------------- sysdiagnose
ROUTES.sysdiag = async () => {
  const r = await api.get('/api/case/sysdiag');
  const found = r.archives_found || [];
  const [btn, st] = fxRunButton(r.summary ? 'Read again' : 'Read the sysdiagnose', () => api.post('/api/case/sysdiag'), () => ROUTES.sysdiag());
  if (!found.length) { btn.disabled = true; btn.title = 'No sysdiagnose was acquired for this case'; }
  const page = h('div', { class: 'page' }, fxHead('Sysdiagnose',
    'App installs and removals from mobile_installation.log, the shutdown log Kaspersky’s iShutdown method reads, and the tables of the power log. The archive is only read; times in the install log are written by the phone without a time zone and are shown exactly as written.',
    btn, st));
  if (!found.length) { page.append(h('div', { class: 'panel' }, h('p', { class: 'empty' }, 'No sysdiagnose was acquired for this case. Choose “Sysdiagnose” on the Acquire page; it needs button presses on the iPhone.'))); mount(page); return; }
  if (!r.summary) { page.append(h('div', { class: 'panel' }, h('p', { class: 'empty' }, `${fxN(found.length, 'archive')} acquired. Read it to see the results.`))); mount(page); return; }
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Archives'), fxTable([['File'], ['Size', 'num'], ['Install logs', 'num'], ['Shutdown logs', 'num'], ['Power logs', 'num']],
    r.summary.archives.map(a => h('tr', null, h('td', { class: 'mono' }, a.file, a.error ? h('div', { class: 'err' }, a.error) : null), h('td', { class: 'num' }, size(a.size)),
      h('td', { class: 'num' }, a.install_logs), h('td', { class: 'num' }, a.shutdown_logs), h('td', { class: 'num' }, a.powerlogs))))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Apps installed and removed'), fxTable([['App'], ['Installs', 'num'], ['Removals', 'num'], ['Updates', 'num'], ['First seen'], ['Last seen'], ['Last event']],
    r.apps.map(a => h('tr', null, h('td', { class: 'mono' }, a.bundle), h('td', { class: 'num' }, a.installs), h('td', { class: 'num' }, a.uninstalls), h('td', { class: 'num' }, a.updates),
      h('td', { class: 'mono' }, a.first || '—'), h('td', { class: 'mono' }, a.last || '—'),
      h('td', null, a.last_kind ? h('span', { class: 'badge ' + (a.last_kind === 'uninstall' ? 'warn' : 'ok') }, a.last_kind === 'uninstall' ? 'Removed' : 'Installed') : '—'))),
    'No install events in the log.')));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Shutdowns (shutdown.log)'),
    h('p', { class: 'muted', style: 'margin-top:-6px' }, 'Processes that were still running and delayed each shutdown. Kaspersky reports two or three delay notices on ordinary phones; processes under /private/var/db or /private/var/tmp deserve a look. The Spyware checks page compares these with the indicators.'),
    fxTable([['#', 'num'], ['Shut down at', 'num'], ['Delay notices', 'num'], ['Processes still running']], r.reboots.map(b => h('tr', null, h('td', { class: 'num' }, b.n),
      h('td', { class: 'num' }, b.ts ? fmtFull(b.ts) : 'No time (log ends here)'), h('td', { class: 'num' }, b.delays > 4 ? h('span', { class: 'badge warn' }, b.delays) : b.delays),
      h('td', { class: 'mono', style: 'overflow-wrap:anywhere' }, b.clients.map(([pid, p]) => h('div', { class: /^\/private\/var\/(db|tmp)\//.test(p) ? 'err' : null }, `${pid}  ${p}`))))), 'No shutdown entries.')));
  page.append(h('div', { class: 'panel' }, h('h2', null, `Install log events (${r.events.length.toLocaleString()})`), fxTable([['Time as written'], ['Event'], ['App'], ['Detail'], ['Source']],
    r.events.slice().sort((a, b) => String(b.ts_text).localeCompare(String(a.ts_text))).slice(0, 2000).map(e => h('tr', null, h('td', { class: 'mono' }, e.ts_text || '—'),
      h('td', null, { install: 'Installed', uninstall: 'Removal requested', destroy: 'Container removed', update: 'Update started', installing: 'Installing', container: 'Data container made live', reboot: 'Reboot detected' }[e.kind] || e.kind),
      h('td', { class: 'mono' }, e.bundle || '—'), h('td', { class: 'mono faint', style: 'max-width:360px;overflow-wrap:anywhere' }, e.detail || ''), h('td', { class: 'faint' }, `${e.member.split('/').pop()}:${e.line_no}`))))));
  for (const p of r.summary.powerlog || []) page.append(h('details', { class: 'panel' }, h('summary', null, `Power log ${p.member.split('/').pop()}: ${fxN(p.tables.length, 'table')}`),
    p.error ? h('p', { class: 'err' }, p.error) : fxTable([['Table'], ['Rows', 'num']], p.tables.map(([t, n]) => h('tr', null, h('td', { class: 'mono' }, t), h('td', { class: 'num' }, n == null ? '—' : n.toLocaleString()))))));
  mount(page);
};
