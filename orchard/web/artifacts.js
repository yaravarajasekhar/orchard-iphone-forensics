'use strict';
/* Pages for the other iOS artifacts: Safari, Notes, Photos, Calendar and reminders, Voicemail and voice memos,
   People activity, Maps, Health and Device (apps, accounts, Wi-Fi, Bluetooth, SIM, permissions, data use ...).
   One list + detail layout for all of them; records come from /api/case/items (case.db `items`).
   Evidence text is inserted as text nodes only. Web addresses are shown as text, never as links. */

const AICON = {
  safari: '<circle cx="10" cy="10" r="7"/><path d="M12.8 7.2l-1.6 4-4 1.6 1.6-4z"/>',
  notes: '<rect x="4" y="2.5" width="12" height="15" rx="2"/><path d="M7 6.5h6M7 9.5h6M7 12.5h4"/>',
  photos: '<rect x="2.5" y="4" width="15" height="12" rx="2"/><circle cx="7.5" cy="8.5" r="1.5"/><path d="M17.5 13l-4-4-7 7"/>',
  calendar: '<rect x="3" y="4" width="14" height="13" rx="2"/><path d="M3 8h14M7 2.5v3M13 2.5v3"/>',
  voicemail: '<circle cx="6" cy="11" r="3"/><circle cx="14" cy="11" r="3"/><path d="M6 14h8"/>',
  people: '<circle cx="7.5" cy="7.5" r="2.6"/><path d="M2.8 15.5a4.7 4.7 0 0 1 9.4 0"/><circle cx="14" cy="8" r="2.1"/><path d="M13.2 12a4 4 0 0 1 4.3 3.5"/>',
  maps: '<path d="M10 17.5s5.5-5 5.5-9.5a5.5 5.5 0 0 0-11 0c0 4.5 5.5 9.5 5.5 9.5z"/><circle cx="10" cy="8" r="2"/>',
  health: '<path d="M10 16.5s-6.5-3.8-6.5-8.3A3.6 3.6 0 0 1 10 6a3.6 3.6 0 0 1 6.5 2.2c0 4.5-6.5 8.3-6.5 8.3z"/>',
  device: '<rect x="6" y="2.5" width="8" height="15" rx="2"/><path d="M9 14.5h2"/>',
};

// kind -> [plain-language name (matches queries.ITEM_KINDS), page it lives on]
const AKIND = {
  safari_history: ['Safari history', 'safari'], safari_bookmark: ['Safari bookmark', 'safari'], safari_tab: ['Safari tab', 'safari'],
  note: ['Note', 'notes'], photo: ['Photo or video', 'photos'], calendar_event: ['Calendar event', 'calendar'],
  reminder: ['Reminder', 'calendar'], voicemail: ['Voicemail', 'voicemail'], voice_memo: ['Voice memo', 'voicemail'],
  interaction: ['Interaction', 'people'], recent: ['Recent address', 'people'], maps_history: ['Maps history', 'maps'],
  health_steps: ['Steps', 'health'], health_workout: ['Workout', 'health'],
  app_installed: ['Installed app', 'device'], account: ['Account', 'device'], wifi_network: ['Wi-Fi network', 'device'],
  bluetooth_device: ['Bluetooth device', 'device'], sim: ['SIM record', 'device'], permission: ['App permission', 'device'],
  data_usage: ['Network data use', 'device'], text_replacement: ['Text replacement', 'device'], setting: ['Device setting', 'device'],
};
const IMG_EXT = /\.(png|jpe?g|gif|webp)$/i;

const tcell = (t, s, mono) => h('div', null, h('div', { class: 'tcell-t' }, t || '(no title)'), s ? h('div', { class: 'tcell-s' + (mono ? ' mono' : '') }, s) : null);
const when = it => h('span', { class: 'num', 'data-sort': it.ts == null ? '' : it.ts }, it.ts == null ? '—' : fmtFull(it.ts));
const D = (it, k) => (it.data || {})[k];
const flagBadges = (it, labels) => h('div', { class: 'chips' }, (it.flags || []).filter(f => labels[f]).map(f =>
  h('span', { class: 'badge ' + (['hidden', 'trashed', 'deleted', 'locked', 'private'].includes(f) ? 'warn' : 'dim') }, labels[f])));

const mono = v => v != null && v !== '' ? h('span', { class: 'mono' }, String(v)) : '—';
const asStored = v => v == null ? '—' : h('span', { class: 'mono' }, typeof v === 'object' ? JSON.stringify(v) : String(v));
const timeOf = k => it => D(it, k) ? h('span', { class: 'num', 'data-sort': D(it, k) }, fmtFull(D(it, k))) : '—';
const bytes = k => it => D(it, k) != null ? size(D(it, k)) : '—';

const APAGES = {
  safari: { title: 'Safari', lede: 'Web pages visited, bookmarks and open tabs, read from Safari’s own databases. Addresses are shown as text and are never opened.',
    tabs: [
      { kind: 'safari_history', art: 'safari_history', label: 'History', flags: {}, cols: [
        ['When', when, 'num'], ['Page', it => tcell(it.title, it.url, true)], ['Visits of this address', it => D(it, 'visit_count') ?? '—', 'num']] },
      { kind: 'safari_bookmark', art: 'safari_bookmarks', label: 'Bookmarks and reading list', flags: {}, cols: [
        ['Bookmark', it => tcell(it.title, it.url, true)], ['Folder', it => D(it, 'folder') || '—'], ['Changed', when, 'num']] },
      { kind: 'safari_tab', art: 'safari_tabs', label: 'Tabs', flags: { closed: 'Closed', private: 'Private', icloud: 'On other devices' }, cols: [
        ['Last viewed', when, 'num'], ['Tab', it => tcell(it.title, it.url, true)],
        ['Where', it => D(it, 'device') || D(it, 'group') || D(it, 'store') || '—'], ['', it => flagBadges(it, { closed: 'Closed', private: 'Private', icloud: 'Other device' })]] },
    ] },
  notes: { title: 'Notes', lede: 'Apple Notes with their text, folder and account. Locked notes are listed and marked; Orchard does not try to open them.',
    tabs: [{ kind: 'note', art: 'notes', flags: { locked: 'Locked', deleted: 'Marked for deletion', pinned: 'Pinned' }, cols: [
      ['Last modified', when, 'num'], ['Note', it => tcell(it.title, it.body ? it.body.split('\n').filter(Boolean).slice(0, 2).join(' · ') : D(it, 'body_note'))],
      ['Folder', it => D(it, 'folder') || '—'], ['Attachments', it => (D(it, 'attachments') || []).length || '—', 'num'],
      ['', it => flagBadges(it, { locked: 'Locked', deleted: 'Marked for deletion', pinned: 'Pinned' })]] }] },
  photos: { title: 'Photos', lede: 'Every photo and video the Photos library lists, including hidden ones and those in Recently Deleted, with the place it was taken where stored. Many are in iCloud only and not in the backup.',
    tabs: [{ kind: 'photo', art: 'photos', flags: { hidden: 'Hidden', trashed: 'In Recently Deleted', favorite: 'Favourites', located: 'With location', video: 'Videos' }, cols: [
      ['', it => it.file_id && IMG_EXT.test(it.title || '') ? h('img', { class: 'art-thumb', src: `/api/raw/${it.file_id}`, alt: '', loading: 'lazy' })
        : h('span', { class: 'art-ph', title: it.file_id ? 'In the backup' : 'Not in this backup' }, ((it.title || '').split('.').pop() || '').slice(0, 4).toUpperCase() || '—')],
      ['File', it => tcell(it.title, D(it, 'original_filename') && D(it, 'original_filename') !== it.title ? `Originally ${D(it, 'original_filename')}` : null)],
      ['Created', when, 'num'], ['Type', it => D(it, 'kind') || '—'],
      ['Size', it => D(it, 'width') && D(it, 'height') ? `${D(it, 'width')} × ${D(it, 'height')}` : '—', 'num'],
      ['Location', it => D(it, 'latitude') != null ? h('span', { class: 'mono' }, `${(+D(it, 'latitude')).toFixed(5)}, ${(+D(it, 'longitude')).toFixed(5)}`) : '—'],
      ['In backup', it => it.file_id ? 'Yes' : h('span', { class: 'muted' }, 'No')],
      ['', it => flagBadges(it, { hidden: 'Hidden', trashed: 'Recently deleted', favorite: 'Favourite' })]] }] },
  calendar: { title: 'Calendar and reminders', nav: 'Calendar', lede: 'Calendar events with their place, organiser and invitees, and reminders with their lists and due dates. All-day events carry no time zone; their times are shown as stored.',
    tabs: [
      { kind: 'calendar_event', art: 'calendar', label: 'Events', flags: { all_day: 'All day' }, cols: [
        ['Starts', when, 'num'], ['Event', it => tcell(it.title, it.body)], ['Calendar', it => D(it, 'calendar') || '—'],
        ['Location', it => D(it, 'location') || '—'], ['', it => flagBadges(it, { all_day: 'All day' })]] },
      { kind: 'reminder', art: 'reminders', label: 'Reminders', flags: { completed: 'Completed', flagged: 'Flagged', deleted: 'Marked for deletion' }, cols: [
        ['Created', when, 'num'], ['Reminder', it => tcell(it.title, it.body)], ['List', it => D(it, 'list') || '—'],
        ['Due', timeOf('due'), 'num'], ['', it => flagBadges(it, { completed: 'Completed', flagged: 'Flagged', deleted: 'Marked for deletion' })]] },
    ] },
  voicemail: { title: 'Voicemail and voice memos', nav: 'Voicemail and memos', lede: 'Visual voicemail with transcripts where the iPhone made one, and Voice Memos recordings. Recordings that are in the backup can be exported.',
    tabs: [
      { kind: 'voicemail', art: 'voicemail', label: 'Voicemail', flags: { trashed: 'Deleted' }, cols: [
        ['Received', when, 'num'], ['From', it => tcell(it.title, D(it, 'sender') !== it.title ? D(it, 'sender') : null)],
        ['Duration', it => D(it, 'duration') != null ? dur(D(it, 'duration')) : '—', 'num'], ['Transcript', it => it.body || h('span', { class: 'muted' }, 'None')],
        ['Recording', it => it.file_id ? 'In backup' : h('span', { class: 'muted' }, 'Not in backup')], ['', it => flagBadges(it, { trashed: 'Deleted' })]] },
      { kind: 'voice_memo', art: 'voice_memos', label: 'Voice memos', flags: {}, cols: [
        ['Recorded', when, 'num'], ['Title', it => tcell(it.title)], ['Duration', it => D(it, 'duration') != null ? dur(D(it, 'duration')) : '—', 'num'],
        ['Recording', it => it.file_id ? 'In backup' : h('span', { class: 'muted' }, 'Not in backup')]] },
    ] },
  people: { title: 'People activity', lede: 'Who the iPhone’s owner interacted with, as recorded by iOS (CoreDuet interactions across apps, including apps whose own data is not in the backup) and the Recents list of addresses used in Mail and Messages.',
    tabs: [
      { kind: 'interaction', art: 'interactions', label: 'Interactions', flags: {}, cols: [
        ['Started', when, 'num'], ['Contact', it => tcell(it.title, D(it, 'contact_id') !== it.title ? D(it, 'contact_id') : null, true)],
        ['App', it => mono(D(it, 'bundle'))], ['Direction (as stored)', it => asStored(D(it, 'direction')), 'num']] },
      { kind: 'recent', art: 'recents', label: 'Recent addresses', flags: {}, cols: [
        ['Last used', when, 'num'], ['Address', it => tcell(it.title, D(it, 'address') !== it.title ? D(it, 'address') : null, true)],
        ['Kind (as stored)', it => asStored(D(it, 'kind'))], ['Times used', it => D(it, 'count') ?? '—', 'num']] },
    ] },
  maps: { title: 'Maps', lede: 'Apple Maps searches, places and directions kept in the Maps history.',
    tabs: [{ kind: 'maps_history', art: 'maps', flags: { located: 'With location' }, cols: [
      ['Created', when, 'num'], ['Entry', it => tcell(it.title, it.body && it.body !== it.title ? it.body : null)], ['Type', it => mono(D(it, 'entity'))],
      ['Location', it => D(it, 'latitude') != null ? h('span', { class: 'mono' }, `${(+D(it, 'latitude')).toFixed(5)}, ${(+D(it, 'longitude')).toFixed(5)}`) : '—']] }] },
  health: { title: 'Health', lede: 'Step counts and workouts from the Health database. Apple only puts Health data in encrypted backups.',
    tabs: [
      { kind: 'health_steps', art: 'health_steps', label: 'Steps', flags: {}, cols: [
        ['Start', when, 'num'], ['End', timeOf('end'), 'num'], ['Steps', it => D(it, 'steps') != null ? Math.round(D(it, 'steps')).toLocaleString() : '—', 'num'],
        ['Recorded by', it => mono(D(it, 'device'))]] },
      { kind: 'health_workout', art: 'health_workouts', label: 'Workouts', flags: {}, cols: [
        ['Start', when, 'num'], ['Activity', it => tcell(it.title)], ['Duration', it => D(it, 'duration') != null ? dur(D(it, 'duration')) : '—', 'num'],
        ['Distance (as stored)', it => D(it, 'distance') ?? '—', 'num']] },
    ] },
  device: { title: 'Device', lede: 'What the iPhone itself records: installed apps, accounts, networks, Bluetooth devices, SIM cards, app permissions, data use by app, keyboard shortcuts and settings.',
    tabs: [
      { kind: 'app_installed', art: 'apps_installed', label: 'Apps', flags: {}, cols: [
        ['App', it => tcell(it.title, it.body, true)], ['Version', it => D(it, 'version') || '—'], ['Snapshot last used', timeOf('last_used'), 'num'],
        ['Listed in', it => D(it, 'listed_in') || '—']] },
      { kind: 'account', art: 'accounts', label: 'Accounts', flags: {}, cols: [
        ['Account', it => tcell(it.title, D(it, 'description'))], ['Type', it => D(it, 'type') || '—'], ['App', it => mono(D(it, 'bundle'))],
        ['Date stored with it', when, 'num']] },
      { kind: 'wifi_network', art: 'wifi', label: 'Wi-Fi', flags: {}, cols: [
        ['Joined (or added)', when, 'num'], ['Network', it => tcell(it.title, D(it, 'bssid'), true)], ['Security', it => D(it, 'security') != null ? String(D(it, 'security')) : '—'],
        ['Added', timeOf('added'), 'num']] },
      { kind: 'bluetooth_device', art: 'bluetooth', label: 'Bluetooth', flags: { le: 'Paired Bluetooth LE' }, cols: [
        ['Last seen', when, 'num'], ['Device', it => tcell(it.title, D(it, 'address'), true)], ['Default name', it => D(it, 'default_name') || '—'],
        ['Read from', it => mono(D(it, 'file'))]] },
      { kind: 'sim', art: 'sim', label: 'SIM', flags: {}, cols: [
        ['Updated', when, 'num'], ['Number', it => mono(it.title)], ['subscriber_id / ICCI (as stored)', it => mono(it.body)], ['Read from', it => mono(D(it, 'file'))]] },
      { kind: 'permission', art: 'permissions', label: 'Permissions', flags: {}, cols: [
        ['Changed', when, 'num'], ['Permission', it => tcell(it.title)], ['App', it => mono(it.body)], ['auth_value (as stored)', it => asStored(D(it, 'auth_value')), 'num']] },
      { kind: 'data_usage', art: 'data_usage', label: 'Data use', flags: {}, cols: [
        ['Recorded', when, 'num'], ['App', it => tcell(it.title, it.body, true)], ['Wi-Fi in', bytes('wifi_in'), 'num'], ['Wi-Fi out', bytes('wifi_out'), 'num'],
        ['Mobile in', bytes('wwan_in'), 'num'], ['Mobile out', bytes('wwan_out'), 'num']] },
      { kind: 'text_replacement', art: 'text_replacements', label: 'Text replacements', flags: {}, cols: [
        ['Saved', when, 'num'], ['Shortcut', it => mono(it.title)], ['Phrase', it => it.body || '—']] },
      { kind: 'setting', art: 'device_settings', label: 'Settings', flags: {}, cols: [
        ['Setting', it => tcell(it.title)], ['Value', it => it.body || '—']] },
    ] },
};
const APAGE_IDS = Object.keys(APAGES);

/* Pages to list in the sidebar: those with parsed records. Called by renderNav in app.js. */
function artNavItems() {
  const arts = (S.ov && S.ov.artifacts) || [];
  const out = [];
  for (const id of APAGE_IDS) {
    const mine = APAGES[id].tabs.map(t => t.art);
    const n = arts.filter(a => mine.includes(a.id)).reduce((s, a) => s + (a.records || 0), 0);
    if (n) out.push([id, APAGES[id].nav || APAGES[id].title, n]);
  }
  return out;
}

const AST = {}; // per page: { tab, flag, q }

async function artPage(id, params) {
  const P = APAGES[id];
  const arts = ((S.ov && S.ov.artifacts) || []).filter(a => P.tabs.some(t => t.art === a.id));
  // a tab is shown when its artifact has records, or something worth saying (needs an encrypted backup, an error)
  const tabs = P.tabs.filter(t => arts.some(a => a.id === t.art && (a.records > 0 || !['missing', 'parsed'].includes(a.status))));
  if (!tabs.length) tabs.push(P.tabs[0]);
  const st = AST[id] || (AST[id] = { tab: tabs[0].kind, flag: '', q: '' });
  const want = Number(params.get('id'));
  let wantKind = params.get('t');
  if (want && !wantKind) { try { wantKind = (await api.get(`/api/case/item/${want}`)).kind; } catch { /* shown in the detail pane */ } }
  if (wantKind && P.tabs.some(t => t.kind === wantKind)) { st.tab = wantKind; if (!tabs.some(t => t.kind === wantKind)) tabs.push(P.tabs.find(t => t.kind === wantKind)); }
  const tab = tabs.find(t => t.kind === st.tab) || tabs[0];
  if (st.flag && !tab.flags[st.flag]) st.flag = '';
  const q = h('input', { class: 'input', placeholder: `Filter ${P.title.toLowerCase()} by words`, value: st.q, style: 'max-width:340px', 'aria-label': 'Filter' });
  const tbody = h('tbody');
  const pager = h('div', { class: 'pager' });
  const chips = h('div', { class: 'chips' });
  const insp = h('aside', { class: 'inspector', 'aria-label': 'Record details' },
    h('div', { class: 'ins-pad' }, h('h2', null, 'Details'), h('p', { class: 'muted' }, 'Select a row to see every stored value and the file, table and row it came from.')));
  const head = h('div', { class: 'page-head' }, h('div', null, h('h1', null, P.title), h('p', { class: 'lede' }, P.lede)), q);
  const page = h('div', { class: 'page' }, head);
  if (tabs.length > 1) page.append(h('div', { class: 'tabs', role: 'tablist' }, tabs.map(t => h('button', { class: 'tab', role: 'tab',
    'aria-selected': t.kind === tab.kind ? 'true' : 'false', onclick: () => { st.tab = t.kind; st.flag = ''; artPage(id, new URLSearchParams()); } }, t.label))));
  for (const a of arts.filter(a => a.id === tab.art && (a.status !== 'parsed' || a.note))) {
    page.append(h('div', { class: 'art-note' }, statusBadge(a.status), h('span', null, a.note || '')));
  }
  const thead = () => h('thead', null, h('tr', null, tab.cols.map(([l, , c]) => h('th', { class: c || null }, l))));
  const table = h('table', { class: 'table' }, thead(), tbody);
  page.append(chips, h('div', { class: 'panel', style: 'padding:6px 8px;margin-top:12px' }, table), pager);
  const root = h('div', { class: 'art' }, h('div', { class: 'art-main' }, page), insp);
  view().replaceChildren(root);
  let sel = null;
  const load = async (offset) => {
    const r = await api.get(`/api/case/items?kind=${enc(tab.kind)}&q=${enc(st.q)}&flag=${enc(st.flag)}&offset=${offset}&limit=200`);
    const flagChips = Object.entries(tab.flags).filter(([f]) => r.flags[f]);
    chips.replaceChildren(...(flagChips.length ? [['', `All (${r.all.toLocaleString()})`], ...flagChips.map(([f, l]) => [f, `${l} (${r.flags[f].toLocaleString()})`])] : []).map(([f, l]) =>
      h('button', { class: 'chip', 'aria-pressed': st.flag === f ? 'true' : 'false', onclick: () => { st.flag = f; load(0); } }, l)));
    tbody.replaceChildren(...r.items.map(it => {
      const tr = h('tr', { class: 'clickable' + (sel === it.id ? ' sel' : ''), dataset: { id: it.id }, onclick: () => { sel = it.id; markSel(); artDetail(it.id, insp, root); } },
        tab.cols.map(([, f, c]) => h('td', { class: c || null }, f(it))));
      return tr;
    }));
    if (!r.items.length) tbody.replaceChildren(h('tr', null, h('td', { colspan: tab.cols.length, class: 'muted', style: 'padding:24px;text-align:center' },
      st.q || st.flag ? 'Nothing matches this filter.' : 'No records of this kind in this backup.')));
    // headings sort only when every matching record is on this one page (longer lists stay newest first, page by page)
    table.tHead.replaceWith(thead());
    if (r.total <= r.limit) sortable(table);
    pager.replaceChildren(h('span', { class: 'muted grow' }, r.total ? `${(r.offset + 1).toLocaleString()}–${Math.min(r.offset + r.limit, r.total).toLocaleString()} of ${r.total.toLocaleString()}` : ''),
      r.offset > 0 ? h('button', { class: 'btn small', onclick: () => load(Math.max(0, r.offset - r.limit)) }, 'Previous') : '',
      r.offset + r.limit < r.total ? h('button', { class: 'btn small', onclick: () => load(r.offset + r.limit) }, 'Next') : '');
    root.querySelector('.art-main').scrollTop = 0;
  };
  const markSel = () => { for (const tr of tbody.querySelectorAll('tr[data-id]')) tr.classList.toggle('sel', Number(tr.dataset.id) === sel); };
  let t; q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => { st.q = q.value.trim(); load(0); }, 180); });
  await load(0);
  if (want) { sel = want; markSel(); artDetail(want, insp, root); }
}

function fieldValue(f) {
  const v = f.value;
  if (f.type === 'time') return fmtFull(v);
  if (f.type === 'list') return h('div', null, (v || []).map(x => h('div', null, String(x))));
  if (f.type === 'files') return h('div', null, (v || []).map(a => h('div', { style: 'margin-bottom:6px' },
    h('div', null, a.name || '(no file name)', h('span', { class: 'faint' }, ` ${a.type || ''}`)),
    a.file_id ? h('a', { class: 'btn small', style: 'margin-top:4px', href: `/api/raw/${a.file_id}?download=1`, title: 'Export a copy (logged)' }, svg(ICON.down), 'Export copy')
      : h('div', { class: 'muted', style: 'font-size:12px' }, 'File not found in this backup'))));
  if (v !== null && typeof v === 'object') return h('span', { class: 'mono' }, JSON.stringify(v));
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  return ['raw', 'mono', 'url'].includes(f.type) ? h('span', { class: 'mono' }, String(v)) : String(v);
}

async function artDetail(iid, insp, root) {
  root.classList.add('show-inspector');
  insp.replaceChildren(h('div', { class: 'ins-pad' }, spinner()));
  let d;
  try { d = await api.get(`/api/case/item/${iid}`); } catch (e) { insp.replaceChildren(h('div', { class: 'ins-pad' }, h('p', { class: 'err' }, e.message))); return; }
  const src = d.source || {};
  const note = h('textarea', { class: 'input', placeholder: 'Why this matters (goes into the report)', 'aria-label': 'Bookmark note' });
  const bmBtn = h('button', { class: 'btn ' + (d.bookmarked ? '' : 'primary'), onclick: async () => {
    if (d.bookmarked) { await api.del(`/api/case/bookmarks/item/${iid}`); toast('Bookmark removed'); }
    else { await api.post('/api/case/bookmarks', { kind: 'item', ref: iid, note: note.value }); toast('Bookmarked for the report'); }
    refreshStatus(); artDetail(iid, insp, root);
  } }, d.bookmarked ? 'Remove bookmark' : 'Bookmark for report');
  const isImg = d.file_id && IMG_EXT.test(d.title || '');
  const fileBtns = d.file_id ? h('div', { class: 'row', style: 'margin:10px 0 0;gap:8px' },
    h('a', { class: 'btn small', href: `/api/raw/${d.file_id}?download=1`, title: 'Export a decrypted copy (logged in the audit trail)' }, svg(ICON.down), 'Export copy'),
    h('button', { class: 'btn small', onclick: async () => { const f = await api.get(`/api/case/file/${d.file_id}`);
      go(`/files/${enc(f.domain)}/${enc(f.path.split('/').slice(0, -1).join('/'))}?f=${d.file_id}`); } }, svg(ICON.files), 'Show in Files')) : null;
  insp.replaceChildren(h('div', { class: 'ins-pad' },
    h('div', { class: 'row' }, h('h2', { class: 'grow', style: 'margin:0;overflow-wrap:anywhere' }, d.title || '(no title)'),
      h('button', { class: 'btn small ghost art-close', onclick: () => root.classList.remove('show-inspector') }, 'Close')),
    h('p', { class: 'muted', style: 'margin:4px 0 0' }, (AKIND[d.kind] || [d.kind])[0], d.ts != null ? ` · ${d.ts_label || 'Time'} ${fmtFull(d.ts)}` : ''),
    (d.flags || []).length ? h('div', { class: 'chips', style: 'margin-top:8px' }, d.flags.map(f => h('span', { class: 'badge dim' }, f.replace('_', ' ')))) : null,
    isImg ? h('img', { src: `/api/raw/${d.file_id}`, alt: d.title || 'Picture', style: 'margin-top:12px' }) : null,
    fileBtns,
    d.url ? h('div', { class: 'art-url mono' }, d.url) : null,
    d.body ? h('div', { class: 'art-body' }, d.body) : null,
    h('h3', null, 'Stored values'),
    h('dl', { class: 'kv' }, d.fields.map(f => [h('dt', null, f.label), h('dd', null, fieldValue(f))])),
    h('h3', null, 'Source'),
    h('div', { class: 'prov' }, h('dl', { class: 'kv' },
      h('dt', null, 'Domain'), h('dd', { class: 'mono' }, src.domain || '—'),
      h('dt', null, 'File'), h('dd', { class: 'mono' }, src.path || '—'),
      h('dt', null, 'Table'), h('dd', { class: 'mono' }, d.src_table || '—'),
      h('dt', null, 'Row'), h('dd', { class: 'mono' }, d.src_rowid != null ? String(d.src_rowid) : '—'),
      h('dt', null, 'SHA-256'), h('dd', { class: 'mono', title: 'Hash of the working copy Orchard parsed' }, src.working_sha256 || '—')),
      src.file_id ? h('button', { class: 'btn small', style: 'margin-top:8px', onclick: () => go(`/files/${enc(src.domain)}/${enc(src.path.split('/').slice(0, -1).join('/'))}?f=${src.file_id}`) },
        svg(ICON.files), src.path && /\.(plist)$/i.test(src.path) ? 'Open file' : 'Open database') : null),
    h('h3', null, 'Bookmark'), d.bookmarked ? null : note, h('div', { style: 'margin-top:8px' }, bmBtn),
    d.data && d.data.raw ? [h('h3', null, 'Raw values'), h('div', { class: 'raw' }, JSON.stringify(d.data.raw, null, 2))] : null));
}

for (const id of APAGE_IDS) ROUTES[id] = (_parts, params) => artPage(id, params);
