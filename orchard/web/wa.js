'use strict';
/* WhatsApp workspace for iOS ChatStorage.sqlite.
   Read-only. Every bubble opens the source rows it came from. Evidence text is inserted as text nodes only. */

const WA = { sum: null, chats: null, filter: 'all', q: '', chat: null, items: [], sel: null, more: { before: false, after: false },
  cur: { before: null, after: null }, busy: false, archived: false, info: true, mediaFilter: { kind: '', state: '', sort: 'new', direction: '' },
  listMode: 'names', listMore: '', listSort: 'recent', hits: null, panel: 'info', find: null, qstack: [], fs: null };
try { const f = Number(localStorage.getItem('orchard.wa.fs')); if (f >= 11 && f <= 22) WA.fs = f; } catch { /* storage may be unavailable */ }

const WI = {
  photo: '<rect x="2.5" y="4" width="15" height="12" rx="2"/><circle cx="7.5" cy="8.5" r="1.5"/><path d="M17.5 13l-4-4-7 7"/>',
  video: '<rect x="2.5" y="5" width="11" height="10" rx="2"/><path d="M13.5 9l4-2.5v7l-4-2.5"/>',
  mic: '<rect x="7.5" y="2.5" width="5" height="9" rx="2.5"/><path d="M4.5 9.5a5.5 5.5 0 0 0 11 0M10 15v2.5"/>',
  doc: '<path d="M5 2.5h6.5L15 6v11.5H5z"/><path d="M11.5 2.5V6H15M7.5 10h5M7.5 13h5"/>',
  pin: '<path d="M10 17.5s5.5-5 5.5-9.5a5.5 5.5 0 0 0-11 0c0 4.5 5.5 9.5 5.5 9.5z"/><circle cx="10" cy="8" r="2"/>',
  card: '<rect x="2.5" y="4" width="15" height="12" rx="2"/><circle cx="7.5" cy="9" r="2"/><path d="M4.5 14a3 3 0 0 1 6 0M12.5 8h3M12.5 11h3"/>',
  sticker: '<path d="M16.5 10A6.5 6.5 0 1 1 10 3.5h6.5z"/><path d="M10 3.5v3.5a3 3 0 0 0 3 3h3.5"/>',
  link: '<path d="M8.5 11.5a3 3 0 0 0 4.2 0l2.6-2.6a3 3 0 0 0-4.2-4.2l-.9.9M11.5 8.5a3 3 0 0 0-4.2 0l-2.6 2.6a3 3 0 0 0 4.2 4.2l.9-.9"/>',
  gone: '<circle cx="10" cy="10" r="7"/><path d="M5 5l10 10"/>',
  star: '<path d="M10 2.8l2.2 4.6 5 .7-3.6 3.5.9 5-4.5-2.4-4.5 2.4.9-5L2.8 8.1l5-.7z"/>',
  clock: '<circle cx="10" cy="10" r="6.5"/><path d="M10 6.5V10l2.2 1.6"/>',
  group: '<circle cx="7.5" cy="7.5" r="2.6"/><path d="M2.8 15.5a4.7 4.7 0 0 1 9.4 0"/><circle cx="14" cy="8" r="2.1"/><path d="M13.2 12a4 4 0 0 1 4.3 3.5"/>',
  archive: '<rect x="2.5" y="4" width="15" height="4" rx="1"/><path d="M4 8v7.5a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V8M8 11h4"/>',
  export: '<path d="M10 13V3M6 7l4-4 4 4M4 12v4.5h12V12"/>',
  info: '<circle cx="10" cy="10" r="7"/><path d="M10 9v5M10 6.3v.2"/>',
  search: '<circle cx="8.5" cy="8.5" r="5.5"/><path d="M13 13l4 4"/>',
  chat: '<path d="M10 3a7 7 0 0 0-6.1 10.5L3 17l3.6-.9A7 7 0 1 0 10 3z"/>',
  play: '<path d="M7 5l8 5-8 5z"/>',
  phone: '<path d="M5 3h3l1.5 4-2 1.2a9 9 0 0 0 4.3 4.3l1.2-2 4 1.5v3a1.5 1.5 0 0 1-1.6 1.5A14 14 0 0 1 3.5 4.6 1.5 1.5 0 0 1 5 3z"/>',
  poll: '<path d="M4 16V9M10 16V4M16 16v-5"/>',
  reply: '<path d="M8 5L3.5 9.5 8 14"/><path d="M4 9.5h7a5 5 0 0 1 5 5V16"/>',
  fwd: '<path d="M12 5l4.5 4.5L12 14"/><path d="M16 9.5H9a5 5 0 0 0-5 5V16"/>',
  eye: '<path d="M2.5 10s2.8-5 7.5-5 7.5 5 7.5 5-2.8 5-7.5 5-7.5-5-7.5-5z"/><circle cx="10" cy="10" r="2.2"/>',
  first: '<path d="M5 4v12M15 4l-7 6 7 6"/>',
  last: '<path d="M15 4v12M5 4l7 6-7 6"/>',
  unread: '<circle cx="10" cy="10" r="3.5"/><path d="M10 2.5v2M10 15.5v2"/>',
  cal: '<rect x="3" y="4.5" width="14" height="12.5" rx="2"/><path d="M3 8.5h14M7 2.5v4M13 2.5v4"/>',
};
const wicon = (k, cls) => svg(WI[k], 'wi' + (cls ? ' ' + cls : ''));
const KIND_ICON = { image: 'photo', video: 'video', gif: 'video', audio: 'mic', document: 'doc', location: 'pin', contact: 'card',
  sticker: 'sticker', link: 'link', deleted: 'gone', call: 'phone', poll: 'poll', album: 'photo', scheduled_event: 'cal', status_mention: 'chat' };
const KIND_LABEL = { image: 'Photo', video: 'Video', gif: 'GIF', audio: 'Audio', document: 'Document', location: 'Location',
  contact: 'Contact card', sticker: 'Sticker', link: 'Link', deleted: 'Deleted message', event: 'Group event', text: 'Text',
  system: 'System message', disappearing: 'Disappearing messages setting', poll: 'Poll', channel_event: 'Channel event',
  ai_feedback: 'Meta AI feedback', call: 'Call', scheduled_event: 'Event', album: 'Album', status_mention: 'Status mention',
  privacy_event: 'Chat privacy setting', other: 'Other message' };
const SYS_KINDS = new Set(['event', 'system', 'disappearing', 'channel_event', 'privacy_event', 'ai_feedback']);

function waTicks(level) {
  if (level == null) return null;
  if (level === 0) return h('span', { class: 'wa-tick pending', title: 'Waiting to send' }, wicon('clock'));
  const two = level >= 2;
  const el = h('span', { class: 'wa-tick' + (level === 3 ? ' read' : ''), title: level === 3 ? 'Read (status code)' : two ? 'Delivered' : 'Sent' });
  el.append(svg(two ? '<path d="M1.5 10.5l3.5 3.5 7.5-8M8.5 13l1 1 7.5-8"/>' : '<path d="M4 10.5l3.5 3.5 8.5-8.5"/>', 'wi'));
  return el;
}
function waAvatar(o, cls = '') {
  if (o.avatar) return h('img', { class: 'wa-av ' + cls, src: `/api/raw/${o.avatar}`, alt: '', loading: 'lazy' });
  return h('span', { class: 'wa-av ' + cls, style: `background:${o.color || avColor(o.name)}`, 'aria-hidden': 'true' },
    o.kind === 'group' ? wicon('group') : (o.initials || initials(o.name)));
}
function waWhen(ts) {
  if (ts == null) return '';
  const ref = WA.sum && WA.sum.last_ts;
  if (ref && dayKey(ts) === dayKey(ref)) return fmtTime(ts);
  const d = dt(ts), y = S.utc ? d.getUTCFullYear() : d.getFullYear(), ry = dt(ref || ts);
  return y === (S.utc ? ry.getUTCFullYear() : ry.getFullYear()) ? fmtShort(ts) : `${fmtShort(ts)} ${y}`;
}
function waSnippet(text) { // ⁣[ … ]⁣ mark FTS hits from the server
  const out = []; for (const p of String(text || '').split(/(⁣\[[^\]]*\]⁣)/)) out.push(p.startsWith('⁣[') ? h('mark', null, p.slice(2, -2)) : p);
  return out;
}
function waGoChat(id, pk) {
  const cur = location.hash.slice(1);
  // remember where the examiner came from (search, media, contacts…) so Back returns there
  WA.back = /^\/wa(\/chats|\/chat\/[^?]*)?(\?.*)?$/.test(cur) || !cur.startsWith('/wa') && !cur.startsWith('/') ? null : cur;
  go(`/wa/chat/${id}` + (pk ? `?m=${pk}` : ''));
}
function waBack() {
  if (WA.back) { const b = WA.back; WA.back = null; go(b); return; }
  if (WA.grid) { WA.grid.classList.add('list-open'); const f = WA.grid.querySelector('.wa-list input'); if (f) f.focus(); }
}

// ------------------------------------------------------------------ frame
ROUTES.wa = async (parts, params) => {
  if (!WA.sum || !WA.sum.available || WA.sumCase !== (S.status && S.status.case && S.status.case.folder)) {
    WA.sum = await api.get('/api/case/wa'); WA.sumCase = S.status && S.status.case && S.status.case.folder; WA.chats = null; WA.chat = null; WA.sel = null;
  }
  const tab = parts[0] || (WA.sum.available ? 'chats' : 'files');
  const nfiles = (WA.sum.files && WA.sum.files.total) || 0;
  if (!WA.sum.available && !nfiles) return mount(waUnavailable());
  if (!WA.sum.available && !['files', 'calls', 'search', 'chats'].includes(tab)) return go('/wa/files');
  if (tab === 'search') WA.lastQ = params.get('q') || '';
  WA.restore = null;
  if ((tab === 'chat' || tab === 'chats') && WA.scroll && document.body.contains(WA.scroll)) {
    const s = WA.scroll, a = [...s.querySelectorAll('.wa-msg')].find(el => el.offsetTop + el.offsetHeight > s.scrollTop);
    if (a) WA.restore = { chat: WA.chat, pk: Number(a.dataset.pk), off: a.offsetTop - s.scrollTop };
  }
  // a chat opened from the chat list updates in place, so the list keeps its scroll position and filters
  if (tab === 'chat' && WA.inPlace && WA.grid && document.body.contains(WA.grid)) {
    WA.inPlace = false;
    const id = Number(parts[1]);
    if (WA.chats && WA.chats.some(c => c.id === id)) return waOpenChat(id, params.get('m') ? Number(params.get('m')) : null, false);
  }
  WA.inPlace = false;
  const frame = waFrame({ chat: 'chats', compare: 'contacts', visual: 'media', person: 'contacts', events: 'groups', tagged: 'starred' }[tab] || tab);
  mount(frame.root);
  try { await waDispatch(tab, parts, params, frame); }
  catch (e) {
    frame.body.replaceChildren(h('div', { class: 'page wa-page' }, h('div', { class: 'warn-box', style: 'border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
      h('h3', { style: 'color:var(--amber)' }, 'This page could not be shown'), h('p', { style: 'margin:4px 0 0' }, e.message),
      h('p', { style: 'margin:8px 0 0' }, h('a', { href: '#/wa/chats' }, 'Back to the chats')))));
  }
};

async function waDispatch(tab, parts, params, frame) {
  if (tab === 'files') return waFiles(frame.body, params);
  if (tab === 'overview' && WA.sum.available) return waOverview(frame.body);
  if (tab === 'links' && WA.sum.available) return waLinks(frame.body, params);
  if (tab === 'places' && WA.sum.available) return waLocations(frame.body);
  if (tab === 'docs' && WA.sum.available) return waDocuments(frame.body, params);
  if (tab === 'calls') return waCalls(frame.body);
  if (tab === 'recover' && WA.sum.available) return waRecover(frame.body);
  if (tab === 'calendar' && WA.sum.available) return waCalendar(frame.body, params);
  if (tab === 'compare' && WA.sum.available) return waCompare(frame.body, params);
  if (tab === 'visual') return waVisual(frame.body, params);
  if (tab === 'person' && WA.sum.available) return waPerson(frame.body, params);
  if (tab === 'events' && WA.sum.available) return waEvents(frame.body, params);
  if (tab === 'tagged' && WA.sum.available) return waTagged(frame.body);
  if (!WA.sum.available && tab === 'chats') return frame.body.append(h('div', { class: 'page wa-page' }, waMissingBox()));
  if (tab === 'chats' || tab === 'chat') return waChats(frame.body, tab === 'chat' ? Number(parts[1]) : WA.chat, params.get('m'), tab === 'chats');
  if (tab === 'media') return waMedia(frame.body, params);
  if (tab === 'contacts') return waContacts(frame.body);
  if (tab === 'groups') return waGroups(frame.body, params);
  if (tab === 'deleted' || tab === 'starred') return waListing(frame.body, tab);
  if (tab === 'search') return waSearch(frame.body, params.get('q') || '', params);
  return waChats(frame.body, WA.chat);
}

function waMissingBox() {
  const art = ((S.ov && S.ov.artifacts) || []).find(a => /^whatsapp/.test(a.id));
  const n = (WA.sum.files && WA.sum.files.total) || 0;
  return h('div', { class: 'warn-box', style: 'border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
    h('h3', { style: 'color:var(--amber)' }, 'No WhatsApp chats in this case'),
    h('p', { style: 'margin:4px 0 0' }, (art && art.note) || WA.sum.reason),
    n ? h('div', { class: 'row', style: 'margin-top:10px;gap:8px' },
      h('a', { class: 'btn small', href: '#/wa/files' }, `Browse the ${n.toLocaleString()} WhatsApp files in the backup`),
      h('a', { class: 'btn small', href: '#/wa/calls' }, 'WhatsApp calls')) : null,
    art && /not in this backup/.test(art.note || '') ? updateBackupBlock() : null,
    h('p', { class: 'muted', style: 'margin:10px 0 0' }, 'To check the backup for certain, run: python -m orchard whatsapp "<case folder>" --password <backup password>'));
}

function waUnavailable() {
  return h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'WhatsApp'),
    h('p', { class: 'lede' }, 'Chats, media, contacts and groups from WhatsApp’s own database on the iPhone.'))), waMissingBox());
}

function waFrame(tab) {
  const s = WA.sum;
  const nf = (s.files && s.files.total) || 0;
  const tabs = s.available ? [['overview', 'Overview', null], ['chats', 'Chats', s.chats], ['media', 'Media', s.media], ['docs', 'Documents', null],
    ['links', 'Links', null], ['places', 'Locations', null], ['contacts', 'Contacts', null], ['groups', 'Groups', s.groups], ['calls', 'Calls', null],
    ['deleted', 'Deleted', s.deleted], ['starred', 'Starred', s.starred], ['calendar', 'Calendar', null], ['files', 'Files', nf], ['recover', 'Server media', null]]
    : [['chats', 'Chats', null], ['calls', 'Calls', null], ['files', 'Files', nf]];
  const ph = s.available ? 'Search messages and files' : 'Search WhatsApp files';
  const q = h('input', { class: 'input wa-search', type: 'search', placeholder: ph, value: tab === 'search' ? (WA.lastQ || '') : '',
    'aria-label': ph, onkeydown: e => { if (e.key === 'Enter' && q.value.trim()) { WA.lastQ = q.value.trim(); go('/wa/search?q=' + enc(WA.lastQ)); } } });
  const bar = h('div', { class: 'wa-bar' },
    h('div', { class: 'wa-title' }, h('h1', null, s.app || 'WhatsApp'),
      h('span', { class: 'muted' }, s.available
        ? `${s.messages.toLocaleString()} messages · ${s.chats.toLocaleString()} chats · this phone ${s.owner_display || 'unknown'}`
        : `Chat database not in this backup · ${nf.toLocaleString()} WhatsApp files`)),
    h('div', { class: 'wa-search-wrap' }, wicon('search'), q),
    s.available ? h('button', { class: 'btn small', title: 'Export one, several or all chats into one ZIP', onclick: () => waExportDialog(WA.chat) }, wicon('export'), 'Export chats') : null,
    !s.available ? null : h('details', { class: 'wa-src' }, h('summary', null, 'Source'),
      h('dl', { class: 'kv' }, h('dt', null, 'Database'), h('dd', { class: 'mono' }, s.source.path),
        h('dt', null, 'Domain'), h('dd', { class: 'mono' }, s.source.domain),
        h('dt', null, 'Backup file'), h('dd', { class: 'mono' }, s.source.file_id),
        h('dt', null, 'SHA-256'), h('dd', { class: 'mono' }, s.source.working_sha256 || '—'),
        h('dt', null, 'Covers'), h('dd', null, `${fmtFull(s.first_ts)} to ${fmtFull(s.last_ts)}`),
        h('dt', null, 'Read'), h('dd', null, 'Read-only copy in the case folder; the evidence is never opened for writing.'))),
    h('nav', { class: 'wa-tabs', 'aria-label': 'WhatsApp sections' }, tabs.map(([id, label, n]) =>
      h('a', { href: `#/wa/${id}`, class: 'wa-tab', 'aria-current': id === tab ? 'page' : null }, label, n ? h('span', { class: 'n' }, n.toLocaleString()) : null))));
  const body = h('div', { class: 'wa-body' });
  return { root: h('div', { class: 'wa' }, bar, body), body };
}

// ------------------------------------------------------------------ chats
async function waChats(body, chatId, jumpPk, listView) {
  const list = h('div', { class: 'wa-list' });
  const thread = h('section', { class: 'wa-thread', 'aria-label': 'Conversation' });
  const info = h('aside', { class: 'wa-info', 'aria-label': 'Forensic info' });
  const grid = h('div', { class: 'wa-chats' + (WA.info ? '' : ' no-info') }, list, thread, info);
  body.append(grid);
  WA.grid = grid; WA.thread = thread; WA.infoEl = info;
  // on a narrow screen the Chats tab shows the list; opening a chat shows the conversation
  if (listView || !chatId) grid.classList.add('list-open');
  await waRenderList(list);
  if (!chatId && WA.chats.length) chatId = (WA.chats.find(c => !c.archived) || WA.chats[0]).id;
  if (chatId && !WA.chats.some(c => c.id === chatId)) {
    toast('That chat is not in this case’s WhatsApp database. Showing the most recent chat instead.', true);
    if (WA.chat === chatId) WA.chat = null;
    chatId = (WA.chats.find(c => !c.archived) || WA.chats[0] || {}).id; jumpPk = null;
  }
  if (chatId) await waOpenChat(chatId, jumpPk ? Number(jumpPk) : null, listView);
  else { thread.append(h('div', { class: 'empty' }, h('h2', null, 'No chats'), h('p', null, 'This WhatsApp database has no conversations.'))); waInfoEmpty(); }
}

async function waRenderList(list) {
  if (!WA.chats) WA.chats = (await api.get('/api/case/wa/chats')).items;
  const prevRows = list.querySelector('.wa-rows'), keepTop = prevRows ? prevRows.scrollTop : 0;
  const search = h('input', { class: 'input', type: 'search', value: WA.q,
    placeholder: WA.listMode === 'messages' ? 'Search messages' : 'Search chats', title: 'Search chat names and numbers, or switch to Messages to search what was written', 'aria-label': 'Search chats' });
  const mode = h('select', { class: 'input wa-mode', 'aria-label': 'Search in', title: 'Search chat names, or the text of every message' },
    h('option', { value: 'names', selected: WA.listMode === 'names' }, 'Names'), h('option', { value: 'messages', selected: WA.listMode === 'messages' }, 'Messages'));
  const nCh = WA.chats.filter(c => c.kind === 'channel').length;
  const filters = [['all', 'All'], ['unread', 'Unread'], ['people', 'People'], ['groups', 'Groups']].concat(nCh ? [['channels', 'Channels']] : []);
  const base = WA.chats.filter(c => !c.archived);
  const fcount = { all: base.length, unread: base.filter(c => c.unread).length, people: base.filter(c => c.kind === 'individual').length,
    groups: base.filter(c => c.kind === 'group').length, channels: base.filter(c => c.kind === 'channel').length };
  const chips = h('div', { class: 'chips' }, filters.map(([id, l]) => h('button', { class: 'chip', 'aria-pressed': WA.filter === id && !WA.archived ? 'true' : 'false',
    onclick: () => { WA.filter = id; WA.archived = false; waRenderList(list); } }, l, h('span', { class: 'faint' }, ' ' + fcount[id].toLocaleString()))));
  const more = h('select', { class: 'input wa-more', 'aria-label': 'More filters' },
    [['', 'Any content'], ['media', 'Has photos or videos'], ['docs', 'Has documents'], ['links', 'Has links'], ['deleted', 'Has deleted messages'], ['starred', 'Has starred messages']]
      .concat(WA.chats.some(c => c.blocked) ? [['blocked', 'Blocked contacts']] : [], WA.chats.some(c => c.hidden) ? [['hidden', 'Hidden chats']] : [])
      .map(([v, l]) => h('option', { value: v, selected: WA.listMore === v }, l)));
  const sort = h('select', { class: 'input wa-more', 'aria-label': 'Sort chats' },
    [['recent', 'Most recent'], ['count', 'Most messages'], ['name', 'Name A–Z']].map(([v, l]) => h('option', { value: v, selected: WA.listSort === v }, l)));
  more.onchange = () => { WA.listMore = more.value; draw(); };
  sort.onchange = () => { WA.listSort = sort.value; draw(); };
  const info = h('div', { class: 'faint wa-list-info', 'aria-live': 'polite' });
  const rows = h('div', { class: 'wa-rows', role: 'list' });
  const draw = () => {
    const ql = search.value.trim().toLowerCase(); WA.q = search.value;
    const byMsg = WA.listMode === 'messages' && ql.length >= 2;
    let items = WA.chats.filter(c => WA.archived ? c.archived : (ql ? true : !c.archived));
    if (WA.filter === 'unread') items = items.filter(c => c.unread);
    if (WA.filter === 'groups') items = items.filter(c => c.kind === 'group');
    if (WA.filter === 'people') items = items.filter(c => c.kind === 'individual');
    if (WA.filter === 'channels') items = items.filter(c => c.kind === 'channel');
    const k = { media: 'n_media', docs: 'n_docs', links: 'n_links', deleted: 'n_deleted', starred: 'n_starred' }[WA.listMore];
    if (k) items = items.filter(c => c[k]);
    if (WA.listMore === 'blocked' || WA.listMore === 'hidden') items = items.filter(c => c[WA.listMore]);
    if (WA.active) items = items.filter(c => WA.active.chats[c.id]);
    if (byMsg) items = WA.hits ? items.filter(c => WA.hits[c.id]) : [];
    else if (ql) { const qd = ql.replace(/\s/g, ''); items = items.filter(c => (c.name || '').toLowerCase().includes(ql) || (c.jid || '').includes(qd) || (c.number || '').replace(/\s/g, '').includes(qd)); }
    if (WA.listSort === 'count') items = items.slice().sort((a, b) => (b.count || 0) - (a.count || 0));
    else if (WA.listSort === 'name') items = items.slice().sort((a, b) => (a.name || '').localeCompare(b.name || '', undefined, { sensitivity: 'base' }));
    else if (byMsg) items = items.slice().sort((a, b) => (WA.hits[b.id].ts || 0) - (WA.hits[a.id].ts || 0));
    rows.replaceChildren();
    const nArch = WA.chats.filter(c => c.archived).length;
    if (!ql && !WA.archived && nArch && WA.filter === 'all' && !k) rows.append(h('button', { class: 'wa-row wa-arch', onclick: () => { WA.archived = true; waRenderList(list); } },
      h('span', { class: 'wa-av ghost' }, wicon('archive')), h('span', { class: 'wa-row-main' }, h('span', { class: 'wa-name' }, 'Archived')), h('span', { class: 'wa-n' }, String(nArch))));
    if (WA.archived) rows.append(h('button', { class: 'wa-row wa-arch', onclick: () => { WA.archived = false; waRenderList(list); } },
      h('span', { class: 'wa-av ghost' }, '‹'), h('span', { class: 'wa-row-main' }, h('span', { class: 'wa-name' }, 'Back to chats'))));
    for (const c of items) rows.append(waChatRow(c, byMsg ? WA.hits[c.id] : null));
    if (byMsg && !WA.hits) rows.append(h('div', { class: 'empty small' }, spinner(), ' Searching messages…'));
    else if (!items.length) rows.append(h('div', { class: 'empty small' }, byMsg ? 'No message matches.' : 'No chats match.'));
    const hitsN = byMsg && WA.hits ? items.reduce((a, c) => a + WA.hits[c.id].n, 0) : 0;
    info.textContent = byMsg ? (WA.hits ? `${hitsN.toLocaleString()} message${hitsN === 1 ? '' : 's'} in ${items.length} chat${items.length === 1 ? '' : 's'}` : '')
      : `${items.length.toLocaleString()} chat${items.length === 1 ? '' : 's'}${WA.archived ? ' archived' : ''}${WA.active ? ` with messages ${WA.active.label}` : ''}`;
    WA.listItems = items;
    if (WA.chatTable && WA.thread && document.body.contains(WA.thread)) waChatTable();
  };
  let t, tok = 0;
  const runHits = () => {
    const q = search.value.trim();
    if (WA.listMode !== 'messages' || q.length < 2) { WA.hits = null; WA.hitsQ = null; draw(); return; }
    if (WA.hitsQ === q && WA.hits) { draw(); return; }
    const my = ++tok; WA.hits = null; draw();
    api.get('/api/case/wa/chathits?q=' + enc(q)).then(r => { if (my !== tok) return; WA.hits = r.hits; WA.hitsQ = q; draw(); })
      .catch(e => { if (my === tok) rows.replaceChildren(h('p', { class: 'err', style: 'padding:12px' }, e.message)); });
  };
  search.addEventListener('input', () => { if (WA.listMode === 'messages') { clearTimeout(t); t = setTimeout(runHits, 300); } else draw(); });
  search.addEventListener('keydown', e => { if (e.key === 'Escape' && search.value) { e.stopPropagation(); search.value = ''; WA.q = ''; runHits(); } });
  mode.onchange = () => { WA.listMode = mode.value; search.placeholder = WA.listMode === 'messages' ? 'Search messages' : 'Search chats'; runHits(); search.focus(); };
  // WAInsight's calendar filter on the conversation list: only chats with messages between two days
  const dFrom = h('input', { type: 'date', class: 'input', value: WA.activeF ? WA.activeF[0] : '', 'aria-label': 'Chats with messages from this day' });
  const dTo = h('input', { type: 'date', class: 'input', value: WA.activeF ? WA.activeF[1] : '', 'aria-label': 'Chats with messages up to this day' });
  const dApply = async () => {
    if (!dFrom.value && !dTo.value) { WA.active = null; WA.activeF = null; draw(); return; }
    WA.activeF = [dFrom.value, dTo.value];
    try {
      const r = await api.get('/api/case/wa/x/active?' + new URLSearchParams(Object.entries({ since: dFrom.value ? waDayTs(dFrom.value) : '', until: dTo.value ? waDayTs(dTo.value, true) : '' }).filter(([, v]) => v !== '')));
      WA.active = { chats: r.chats, label: `${dFrom.value ? 'from ' + dFrom.value : ''}${dFrom.value && dTo.value ? ' ' : ''}${dTo.value ? 'to ' + dTo.value : ''}` };
    } catch (e) { toast(e.message, true); }
    draw();
  };
  dFrom.onchange = dApply; dTo.onchange = dApply;
  const dates = h('div', { class: 'wa-sbox wa-ldates', hidden: !WA.activeF }, h('span', { class: 'faint' }, 'Active'), dFrom, h('span', { class: 'faint' }, 'to'), dTo,
    h('button', { class: 'btn small ghost icon-only', title: 'Clear the dates', 'aria-label': 'Clear the dates', onclick: () => { dFrom.value = dTo.value = ''; dApply(); } }, '×'));
  const calBtn = h('button', { class: 'btn small ghost icon-only' + (WA.activeF ? ' on' : ''), title: 'Only chats with messages between two days', 'aria-label': 'Filter by dates',
    onclick: () => { dates.hidden = !dates.hidden; calBtn.classList.toggle('on', !dates.hidden); if (!dates.hidden) dFrom.focus(); } }, wicon('cal'));
  const tblBtn = h('button', { class: 'btn small ghost icon-only' + (WA.chatTable ? ' on' : ''), title: 'Show these chats as a table', 'aria-label': 'Table view', 'aria-pressed': String(!!WA.chatTable),
    onclick: () => { WA.chatTable = !WA.chatTable; tblBtn.classList.toggle('on', WA.chatTable); tblBtn.setAttribute('aria-pressed', String(WA.chatTable)); if (WA.chatTable) { WA.grid.classList.remove('list-open'); waChatTable(); } else if (WA.chat) waOpenChat(WA.chat, null, false); } }, wicon('poll'));
  list.replaceChildren(h('div', { class: 'wa-list-head' }, h('div', { class: 'wa-sbox' }, search, mode), chips, h('div', { class: 'wa-sbox' }, more, sort, calBtn, tblBtn), dates, info), rows);
  if (WA.listMode === 'messages' && WA.q.trim().length >= 2) runHits(); else draw();
  rows.scrollTop = keepTop;
}

function waChatRow(c, hit) {
  const l = c.last || {};
  const line = hit ? h('span', { class: 'wa-line hitl' }, wicon('search', 'sm'), h('span', { class: 'wa-ptext' }, waSnippet(hit.snip)))
    : h('span', { class: 'wa-line' },
      l.from_me ? waTicks(l.tick) : null,
      l.sender && !l.from_me ? h('span', { class: 'wa-who' }, l.sender + ': ') : null,
      KIND_ICON[l.kind] ? wicon(KIND_ICON[l.kind], 'sm') : null,
      h('span', { class: 'wa-ptext' + (l.kind === 'deleted' ? ' gone' : ''), title: l.text || null }, l.text || (KIND_LABEL[l.kind] || '')));
  const kindBadge = c.kind === 'channel' ? 'channel' : c.kind === 'broadcast' ? 'broadcast' : c.kind === 'status' ? 'status' : null;
  return h('button', { class: 'wa-row' + (WA.chat === c.id ? ' on' : ''), role: 'listitem', 'data-id': c.id,
    title: `${c.name} · ${(c.count || 0).toLocaleString()} messages${c.first_ts ? ` · ${fmtShort(c.first_ts)} to ${fmtShort(c.last_ts)}` : ''}`,
    onclick: () => { WA.inPlace = true; if (hit) WA.pendingFind = WA.q.trim(); waGoChat(c.id, hit ? hit.pk : null); } },
    waAvatar(c),
    h('span', { class: 'wa-row-main' },
      h('span', { class: 'wa-row-top' }, h('span', { class: 'wa-name' }, c.name, kindBadge ? h('span', { class: 'badge dim wa-kb' }, kindBadge) : null),
        h('span', { class: 'wa-time' + (c.unread ? ' hot' : '') }, waWhen(c.last_ts))),
      h('span', { class: 'wa-row-bot' }, line,
        c.archived && !WA.archived ? h('span', { class: 'badge dim' }, 'archived') : null,
        c.blocked ? h('span', { class: 'badge bad', title: 'In ZWABLACKLISTITEM' }, 'blocked') : null,
        c.hidden ? h('span', { class: 'badge dim', title: 'ZWACHATSESSION.ZHIDDEN = 1' }, 'hidden') : null,
        hit ? h('span', { class: 'wa-cnt hit', title: `${hit.n} matching messages` }, `${hit.n} hit${hit.n === 1 ? '' : 's'}`)
          : h('span', { class: 'wa-cnt', title: `${(c.count || 0).toLocaleString()} messages in the database` }, waCompact(c.count)),
        c.unread ? h('span', { class: 'wa-unread', title: `${c.unread} unread when the backup was made` }, String(c.unread)) : null)));
}

const waNarrow = () => matchMedia('(max-width: 1100px)').matches;

async function waOpenChat(id, jumpPk, keepList) {
  const c = WA.chats.find(x => x.id === id);
  if (!c) {
    if (WA.chat === id) WA.chat = null;
    WA.thread.replaceChildren(h('div', { class: 'empty' }, h('h2', null, 'Chat not found'), h('p', null, 'This chat is not in the WhatsApp database of this case. Pick one from the list.')));
    return;
  }
  const changed = WA.chat !== id;
  if (changed) { WA.sel = null; WA.find = null; WA.findEl = null; WA.repliesEl = null; WA.infoPadEl = null; WA.qstack = []; WA.panel = 'info'; WA.tl = null; WA.tlSaved = null; WA.tlForm = null; WA.mediaEl = null; WA.serverEl = null; }
  WA.chatTable = false;
  const restore = !changed && !jumpPk && WA.restore && WA.restore.chat === id ? WA.restore : null;
  WA.restore = null;
  if (!changed && !jumpPk && !restore && WA.sel) jumpPk = WA.sel;   // re-render of the same chat (Back): keep the place
  WA.chat = id;
  if (WA.grid && !keepList) WA.grid.classList.remove('list-open');
  for (const r of document.querySelectorAll('.wa-row[data-id]')) r.classList.toggle('on', Number(r.dataset.id) === id);
  const onRow = document.querySelector('.wa-row.on'); if (onRow && changed) onRow.scrollIntoView({ block: 'nearest' });
  const scroll = h('div', { class: 'wa-scroll', tabindex: '0' });
  if (WA.fs) scroll.style.fontSize = WA.fs + 'px';
  const backLabel = WA.back ? (/\/wa\/search/.test(WA.back) ? 'Back to search' : 'Back') : 'Chats';
  const ib = (icon, title, onclick, label) => h('button', { class: 'btn small ghost' + (label ? '' : ' icon-only'), title, 'aria-label': title, onclick }, wicon(icon), label ? h('span', { class: 'lbl' }, label) : null);
  const dateIn = h('input', { type: 'date', class: 'input wa-date', title: 'Go to the first message on or after a date', 'aria-label': 'Go to a date',
    min: c.first_ts ? waDayStr(c.first_ts) : null, max: c.last_ts ? waDayStr(c.last_ts) : null, onchange: () => dateIn.value && waJumpDate(dateIn.value) });
  const facts = [c.kind === 'group' ? `Group · ${c.members || 0} members` : (c.number || c.jid || ''), `${(c.count || 0).toLocaleString()} message${c.count === 1 ? '' : 's'}`,
    c.n_media ? `${c.n_media.toLocaleString()} media` : null, c.n_docs ? `${c.n_docs.toLocaleString()} document${c.n_docs === 1 ? '' : 's'}` : null,
    c.n_deleted ? `${c.n_deleted.toLocaleString()} deleted` : null, c.n_starred ? `${c.n_starred.toLocaleString()} starred` : null].filter(Boolean).join(' · ');
  const infoBtn = h('button', { class: 'btn small ghost wa-info-btn', title: 'Show or hide the side panel (forensic info, find, replies)', onclick: () => waToggleInfo() }, wicon('info'), h('span', { class: 'lbl' }, 'Info'));
  const head = h('header', { class: 'wa-head' },
    h('button', { class: 'btn small ghost wa-back' + (WA.back ? ' always' : ''), title: WA.back ? 'Back to where you were (Esc)' : 'Back to the chat list (Esc)',
      'aria-label': backLabel, onclick: waBack }, h('span', { 'aria-hidden': 'true', class: 'wa-back-i' }, '‹'), h('span', { class: 'wa-back-l' }, backLabel)),
    waAvatar(c),
    h('div', { class: 'wa-head-t' }, c.kind === 'individual' || c.kind === 'group' ? h('button', { class: 'wa-name wa-name-btn', title: c.kind === 'group' ? 'Group info' : 'This person’s page',
      onclick: () => c.kind === 'group' ? go('/wa/groups?g=' + c.id) : go('/wa/person?j=' + enc(c.jid)) }, c.name) : h('div', { class: 'wa-name' }, c.name),
      h('div', { class: 'muted' }, facts, c.name_source && c.kind !== 'group' ? h('span', { class: 'faint' }, ` · name from ${c.name_source}`) : null)),
    h('div', { class: 'wa-head-actions' },
      h('div', { class: 'wa-tgroup' }, ib('first', 'First message (Ctrl+Home)', () => waEdge('first')), ib('last', 'Last message (Ctrl+End)', () => waEdge('last')),
        c.unread ? ib('unread', `First unread message (${c.unread} unread when the backup was made)`, waJumpUnread) : null,
        h('span', { class: 'wa-date-w' }, ib('cal', 'Go to a date', () => { try { dateIn.showPicker(); } catch { dateIn.focus(); } }), dateIn)),
      h('div', { class: 'wa-tgroup' }, ib('search', 'Find in this chat (Ctrl+F)', () => waFindOpen(), 'Find'),
        h('button', { class: 'btn small ghost' + (WA.tl ? ' on' : ''), title: 'Filter this chat by dates, sender, kind or missing media', onclick: e => waTlToggle(e.currentTarget) }, wicon('poll'), h('span', { class: 'lbl' }, 'Filter')),
        h('button', { class: 'btn small ghost icon-only', title: 'Smaller text', 'aria-label': 'Smaller text', onclick: () => waFont(-1) }, 'A−'),
        h('button', { class: 'btn small ghost icon-only', title: 'Larger text', 'aria-label': 'Larger text', onclick: () => waFont(1) }, 'A+')),
      h('div', { class: 'wa-tgroup' },
        h('a', { class: 'btn small ghost', href: `#/wa/media?chat=${id}`, title: 'All media in this chat' }, wicon('photo'), h('span', { class: 'lbl' }, 'Media')),
        h('a', { class: 'btn small ghost', href: `#/wa/calendar?chat=${id}`, title: 'Messages per day in this chat (calendar)' }, wicon('poll'), h('span', { class: 'lbl' }, 'Calendar')),
        c.kind !== 'orphan' ? h('button', { class: 'btn small ghost', title: 'A printable report on this person or group', onclick: () => waReportDialog(c.kind === 'group' ? { chat: c.id, name: c.name } : { jid: c.jid, name: c.name }) }, wicon('doc'), h('span', { class: 'lbl' }, 'Report')) : null,
        h('button', { class: 'btn small ghost', title: 'Export this chat, or choose more chats to export together', onclick: () => waExportDialog(c.id) }, wicon('export'), h('span', { class: 'lbl' }, 'Export')),
        infoBtn)));
  const strip = h('div', { class: 'wa-strip', 'aria-label': 'About this chat' });
  WA.stripEl = strip;
  WA.thread.replaceChildren(head, strip, scroll);
  if (WA.tl || WA.tlSaved) { WA.tlEl = waTlBar(); strip.after(WA.tlEl); } else WA.tlEl = null;
  WA.scroll = scroll;
  waPillWire(scroll);
  if (c.kind !== 'orphan') waStatsStrip(strip); else strip.remove();
  waSyncInfoBtn();
  scroll.append(h('div', { class: 'wa-loadmore' }, spinner(), ' Loading messages'));
  await waLoad(jumpPk || (restore && restore.pk));
  if (restore) {  // same chat drawn again (time zone switch): put every message back where it was
    const el = scroll.querySelector(`[data-pk="${restore.pk}"]`);
    if (el) { WA.pin = null; scroll.scrollTop = el.offsetTop - restore.off; }
    if (WA.sel) waSelect(WA.sel, { quiet: true });
  } else if (jumpPk) {
    const prop = WA.pendingProp === jumpPk; WA.pendingProp = null;
    const el = scroll.querySelector(`[data-pk="${jumpPk}"]`); if (el) { waSelect(jumpPk, { quiet: !prop, propagate: prop }); waPulse(el); }
  }
  else if (changed || !WA.infoPadEl) waInfoEmpty();
  else waPanelShow(WA.panel);
  if (WA.pendingFind) { const q = WA.pendingFind; WA.pendingFind = null; waFindOpen(q, true); }
  else if (!changed && WA.panel === 'find' && WA.findEl) waPanelShow('find');
  const unpin = () => { WA.pin = null; };
  for (const ev of ['wheel', 'touchstart', 'keydown', 'mousedown']) scroll.addEventListener(ev, unpin, { passive: true });
  scroll.addEventListener('load', e => { if (e.target.tagName === 'IMG') waRepin(); }, true);
  scroll.addEventListener('scroll', () => {
    if (WA.busy || WA.pin) return;
    if (scroll.scrollTop < 240 && WA.more.before) waPage('before');
    else if (scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 240 && WA.more.after) waPage('after');
  });
}

function waDayStr(ts) { const d = new Date(ts * 1000); return S.utc ? d.toISOString().slice(0, 10) : `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; }
function waDayTs(v, end) { const [y, m, d] = v.split('-').map(Number); return (S.utc ? Date.UTC(y, m - 1, d + (end ? 1 : 0)) : new Date(y, m - 1, d + (end ? 1 : 0)).getTime()) / 1000; }

/* Load the page of messages around one message, the first page, or the last page (the default). */
async function waLoad(jumpPk, opts = {}) {
  const q = jumpPk ? `&around=${jumpPk}` : opts.first ? '&after=' + enc('-1e12:0') : '';
  const r = await api.get(`/api/case/wa/messages?chat=${WA.chat}` + q + waTlQs());
  WA.items = r.items; WA.more = { before: r.more_before, after: r.more_after }; WA.cur = { before: r.before, after: r.after };
  WA.pos = { index: r.index || 0, total: r.total || 0 };
  if (opts.first) WA.more.before = false;
  WA.pin = jumpPk ? { pk: jumpPk } : opts.first ? { top: true } : { bottom: true };
  waRenderThread();
  waRepin();
}

function waRepin() {
  const s = WA.scroll, p = WA.pin;
  if (!s || !p) return;
  if (p.bottom) s.scrollTop = s.scrollHeight;
  else if (p.top) s.scrollTop = 0;
  else if (p.unread) { const el = s.querySelector('.wa-unread-div'); if (el) s.scrollTop = el.offsetTop - 12; }
  else { const el = s.querySelector(`[data-pk="${p.pk}"]`); if (el) s.scrollTop = el.offsetTop - Math.max(40, s.clientHeight / 3); }
}
function waPulse(el) { el.classList.remove('hit'); void el.offsetWidth; el.classList.add('hit'); }

async function waJumpTo(pk, opts = {}) {
  if (!WA.scroll) return;
  let el = WA.scroll.querySelector(`[data-pk="${pk}"]`);
  if (!el) { await waLoad(pk); el = WA.scroll.querySelector(`[data-pk="${pk}"]`); }
  if (!el) { toast('That message is not in this chat.', true); return; }
  WA.pin = { pk }; waRepin(); waPulse(el);
  if (opts.select) waSelect(pk);
}
async function waEdge(which) {
  if (which === 'first') { if (WA.more.before) await waLoad(null, { first: true }); else { WA.pin = { top: true }; waRepin(); } }
  else { if (WA.more.after) await waLoad(null); else { WA.pin = { bottom: true }; waRepin(); } }
}
async function waJumpUnread() {
  if (WA.more.after) await waLoad(null);
  WA.pin = { unread: true }; waRepin();
  const el = WA.scroll.querySelector('.wa-unread-div'); if (el) waPulse(el);
}
async function waJumpDate(v) {
  try {
    const r = await api.get(`/api/case/wa/find?chat=${WA.chat}&since=${waDayTs(v)}&limit=1`);
    if (!r.items.length) { toast('No messages on or after that date in this chat.', true); return; }
    await waJumpTo(r.items[0].pk);
    if (waDayStr(r.items[0].ts) !== v) toast(`No messages on ${v}; showing the next day with messages, ${waDayStr(r.items[0].ts)}.`);
  } catch (e) { toast(e.message, true); }
}
function waFont(d) {
  WA.fs = Math.max(11, Math.min(22, (WA.fs || 14) + d));
  try { localStorage.setItem('orchard.wa.fs', String(WA.fs)); } catch { /* storage may be unavailable */ }
  if (WA.scroll) WA.scroll.style.fontSize = WA.fs + 'px';
}

async function waPage(dir) {
  WA.busy = true;
  const s = WA.scroll;
  const anchor = [...s.querySelectorAll('.wa-msg')].find(el => el.offsetTop + el.offsetHeight > s.scrollTop);
  const top = anchor ? anchor.offsetTop - s.scrollTop : 0;
  try {
    const r = await api.get(`/api/case/wa/messages?chat=${WA.chat}&${dir}=${enc(WA.cur[dir])}` + waTlQs());
    if (dir === 'before') { WA.items = r.items.concat(WA.items); WA.more.before = r.more_before; WA.cur.before = r.before || WA.cur.before; if (WA.pos) WA.pos.index = r.index || 0; }
    else { WA.items = WA.items.concat(r.items); WA.more.after = r.more_after; WA.cur.after = r.after || WA.cur.after; }
    const CAP = 1000; // keep the page light in very long chats: drop the end we are moving away from
    if (WA.items.length > CAP) {
      if (dir === 'before') { WA.items = WA.items.slice(0, CAP); WA.more.after = true; WA.cur.after = WA.items[WA.items.length - 1].cursor; }
      else { if (WA.pos) WA.pos.index += WA.items.length - CAP; WA.items = WA.items.slice(-CAP); WA.more.before = true; WA.cur.before = WA.items[0].cursor; }
    }
    waRenderThread();
    if (anchor) { const el = s.querySelector(`[data-pk="${anchor.dataset.pk}"]`); if (el) s.scrollTop = el.offsetTop - top; }
  } catch (e) { toast(e.message, true); } finally { WA.busy = false; }
}

function waRenderThread() {
  const c = WA.chats.find(x => x.id === WA.chat) || {};
  const out = [];
  if (WA.more.before) out.push(h('div', { class: 'wa-loadmore' }, spinner(), ' Loading earlier messages'));
  else out.push(h('div', { class: 'wa-start' }, WA.tl ? (WA.items.length ? `First matching message · ${fmtFull(WA.items[0].ts)}` : 'No message in this chat matches the filters.')
    : `Start of the chat in this database · ${WA.items.length ? fmtFull(WA.items[0].ts) : ''}`));
  // the last N incoming messages were unread when the backup was made (N = ZWACHATSESSION.ZUNREADCOUNT)
  let unreadAt = -1;
  if (!WA.more.after && c.unread > 0) {
    let n = 0;
    for (let i = WA.items.length - 1; i >= 0; i--) if (!WA.items[i].from_me && !SYS_KINDS.has(WA.items[i].kind)) { n++; if (n === c.unread) { unreadAt = i; break; } }
  }
  let day = null, prev = null;
  WA.items.forEach((m, i) => {
    const dk = dayKey(m.ts);
    if (dk !== day) { day = dk; prev = null; out.push(h('div', { class: 'wa-day' }, h('span', null, fmtDay(m.ts)))); }
    if (i === unreadAt) out.push(h('div', { class: 'wa-unread-div', title: 'Worked out from ZWACHATSESSION.ZUNREADCOUNT: the last incoming messages that many were unread when the backup was made' },
      h('span', null, `${c.unread} unread message${c.unread === 1 ? '' : 's'} when the backup was made`)));
    const first = !prev || prev.from_me !== m.from_me || SYS_KINDS.has(prev.kind) || (prev.sender && m.sender && prev.sender.jid !== m.sender.jid);
    out.push(waBubble(m, c, first));
    prev = m;
  });
  if (WA.more.after) out.push(h('div', { class: 'wa-loadmore' }, spinner(), ' Loading later messages'));
  else if (WA.items.length) out.push(h('div', { class: 'wa-start' }, `${WA.tl ? 'Last matching message' : 'End of the chat in this database'} · ${fmtFull(WA.items[WA.items.length - 1].ts)}`));
  WA.scroll.replaceChildren(...out);
}

/* Text with the words being looked for (in-chat find) marked. */
function waHl(text) {
  const q = WA.find && WA.find.q;
  if (!q || q.length < 2 || !text) return text;
  const hay = WA.find.cs ? text : text.toLowerCase(), needle = WA.find.cs ? q : q.toLowerCase();
  const out = []; let i = 0, j;
  while ((j = hay.indexOf(needle, i)) >= 0) { out.push(text.slice(i, j), h('mark', null, text.slice(j, j + q.length))); i = j + q.length; }
  out.push(text.slice(i));
  return out;
}

function waQuote(q, m) {
  if (q.missing) return h('div', { class: 'wa-quote missing', title: 'Quoted message ID from ZWAMEDIAITEM.ZMETADATA field 5' },
    h('div', { class: 'wa-quote-s' }, 'Reply to a message not in this database'), h('div', { class: 'mono faint wa-quote-t' }, q.id));
  return h('button', { class: 'wa-quote', style: `--qc:${q.from_me ? 'var(--green)' : (q.color || 'var(--blue)')}`,
    title: `Go to the quoted message, ${fmtFull(q.ts)} (ZWAMEDIAITEM.ZMETADATA field 5 = ${q.id})`, onclick: e => { e.stopPropagation(); waGoQuote(q, m.pk); } },
    h('span', { class: 'wa-quote-s' }, q.from_me ? 'You' : q.sender),
    h('span', { class: 'wa-quote-t' }, KIND_ICON[q.kind] && q.kind !== 'text' ? wicon(KIND_ICON[q.kind], 'sm') : null, q.text || KIND_LABEL[q.kind] || ''));
}
function waGoQuote(q, fromPk) {
  if (q.chat === WA.chat) { WA.qstack.push(fromPk); waJumpTo(q.pk); waReturnBtn(true); }
  else waGoChat(q.chat, q.pk);
}
function waReturnBtn(show) {
  if (WA.retBtn) { WA.retBtn.remove(); WA.retBtn = null; clearTimeout(WA.retT); }
  if (!show || !WA.qstack.length || !WA.thread) return;
  const b = h('button', { class: 'btn small wa-return', onclick: () => { const p = WA.qstack.pop(); waReturnBtn(false); if (p != null) waJumpTo(p); } }, wicon('reply'), 'Back to the reply (Esc)');
  WA.thread.append(b); WA.retBtn = b; WA.retT = setTimeout(() => waReturnBtn(false), 8000);
}

function waReactions(m) {
  const by = new Map();
  for (const r of m.reactions) {
    const k = r.emoji; if (!by.has(k)) by.set(k, { n: 0, lines: [] });
    const e = by.get(k);
    e.n += r.shape === '7.3' ? (r.count || 0) : 1;
    e.lines.push(r.shape === '7.3' ? `${r.count} in total (channel tally, field 7.3)` :
      `${r.jid ? fmt_jid(r.jid) : 'who reacted is not recorded'}${r.ts ? ' · ' + fmtFull(r.ts) : ''} (field ${r.shape})`);
  }
  return h('div', { class: 'wa-reacts', title: 'Reactions from ZWAMESSAGEINFO.ZRECEIPTINFO, decoded as iLEAPP does' },
    [...by].map(([emoji, e]) => h('span', { class: 'wa-react', title: e.lines.join('\n') }, emoji, e.n > 1 ? h('span', { class: 'n' }, String(e.n)) : null)));
}
function fmt_jid(j) { const u = String(j).split('@')[0]; return /^\d+$/.test(u) ? '+' + u : j; }

function waBubble(m, chat, first) {
  if (SYS_KINDS.has(m.kind)) {
    const label = m.event_text || (m.kind === 'event' ? `group event${m.event != null ? ` (code ${m.event})` : ''}` : `${KIND_LABEL[m.kind] || 'System message'} (type ${m.type})`);
    return h('div', { class: 'wa-msg sys', 'data-pk': m.pk }, h('button', { class: 'wa-event' + (WA.sel === m.pk ? ' sel' : ''),
      title: m.type_source ? `Meaning of type ${m.type} ${m.type_source}` : 'Select to see the database row', onclick: () => waSelect(m.pk), oncontextmenu: e => waBubbleMenu(e, m) },
      m.kind === 'event' && m.sender && !m.event_text ? [h('strong', null, m.sender.name), ' · '] : null, label,
      m.text && !m.event_text ? ': ' + m.text : '', h('span', { class: 'faint' }, ` · ${fmtTime(m.ts, true)}`)));
  }
  const md = m.media || {};
  const parts = [];
  if (chat.kind === 'group' && !m.from_me && first) parts.push(h('div', { class: 'wa-sender', style: `color:${m.sender.color || 'var(--muted)'}` }, m.sender.name,
    m.sender.number && !m.sender.name.startsWith('+') ? h('span', { class: 'faint' }, ' ' + m.sender.number) : null));
  const tags = [];
  if (m.forward_score != null || m.forwarder) tags.push(h('span', { class: 'wa-tagl', title: `ZWAMEDIAITEM.ZMETADATA field 17 = ${m.forward_score ?? '—'}${m.forwarder ? `, field 21 = ${m.forwarder}` : ''}. iLEAPP observed field 17 as a forward count; there is no vendor source.` },
    wicon('fwd', 'sm'), m.forward_score > 1 ? `Forwarded · count ${m.forward_score}` : 'Forwarded'));
  if (m.view_once) tags.push(h('span', { class: 'wa-tagl amber', title: `Type ${m.type}: view once (${m.type_source || 'published code'})` }, wicon('eye', 'sm'), 'View once'));
  if (m.video_note) tags.push(h('span', { class: 'wa-tagl', title: `Type ${m.type}: video note` }, wicon('video', 'sm'), 'Video note'));
  if (tags.length) parts.push(h('div', { class: 'wa-tags' }, tags));
  if (m.quote) parts.push(waQuote(m.quote, m));
  const raw = id => `/api/raw/${id}`;
  const full = md.file_id ? raw(md.file_id) : md.rec ? md.rec.url : null;  // in the backup, or retrieved from WhatsApp's server
  const recFlag = !md.file_id && md.rec ? h('span', { class: 'wa-flag green', title: `Retrieved from WhatsApp's server ${md.rec.time || ''} · SHA-256 ${md.rec.sha256 || ''}` }, 'Retrieved from WhatsApp’s server') : null;
  if (['image', 'sticker', 'gif'].includes(m.kind)) {
    if (full) parts.push(h('div', { class: 'wa-media', title: 'Double-click to view large; select for Forensic info' },
      h('img', { src: full, alt: m.kind === 'sticker' ? 'Sticker' : 'Photo', loading: 'lazy', class: m.kind === 'sticker' ? 'stk' : '', ondblclick: e => { e.stopPropagation(); waOpenLightbox(m.pk); } }), recFlag));
    else if (md.thumb_id) parts.push(h('div', { class: 'wa-media thumb' }, h('img', { src: raw(md.thumb_id), alt: 'Thumbnail', loading: 'lazy', ondblclick: e => { e.stopPropagation(); waOpenLightbox(m.pk); } }),
      h('span', { class: 'wa-flag amber' }, 'Thumbnail only · full file not in the backup')), waServerCtl(md, () => waRefreshItems([m.pk])));
    else parts.push(waMissing(m, md));
  } else if (m.kind === 'video') {
    if (full) parts.push(h('video', { class: 'wa-video', controls: true, preload: 'none', src: full, poster: md.thumb_id ? raw(md.thumb_id) : null }), recFlag);
    else if (md.thumb_id) parts.push(h('div', { class: 'wa-media thumb' }, h('img', { src: raw(md.thumb_id), alt: 'Video thumbnail', loading: 'lazy' }),
      h('span', { class: 'wa-flag amber' }, 'Thumbnail only · video not in the backup')), waServerCtl(md, () => waRefreshItems([m.pk])));
    else parts.push(waMissing(m, md));
  } else if (m.kind === 'audio') {
    parts.push(h('div', { class: 'wa-audio' }, wicon('mic'), h('span', null, md.voice ? 'Voice message' : 'Audio', md.duration ? ` · ${Math.floor(md.duration / 60)}:${pad(md.duration % 60)}` : '')));
    if (full) parts.push(h('audio', { controls: true, preload: 'none', src: full }), recFlag);
    else parts.push(waMissing(m, md));
  } else if (m.kind === 'document') {
    parts.push(h('div', { class: 'wa-doc' }, wicon('doc'), h('div', null, h('div', { class: 'wa-doc-t' }, md.title || md.name || 'Document'),
      h('div', { class: 'faint' }, [size(md.size), md.name && md.title && md.name !== md.title ? ` · stored as ${md.name}` : ''])),
      full ? h('a', { class: 'btn small ghost', href: full, target: '_blank', rel: 'noopener', onclick: e => e.stopPropagation() }, 'Open') : null));
    if (recFlag) parts.push(recFlag); else if (!full) parts.push(waMissing(m, md));
  } else if (m.kind === 'location') {
    parts.push(h('div', { class: 'wa-doc' }, wicon('pin'), h('div', null, h('div', { class: 'wa-doc-t' }, md.title || 'Location'),
      h('div', { class: 'mono faint' }, md.lat != null ? `${md.lat}, ${md.lon}` : 'no coordinates stored')),
      md.lat != null ? h('a', { class: 'btn small ghost', href: `https://www.openstreetmap.org/?mlat=${md.lat}&mlon=${md.lon}#map=17/${md.lat}/${md.lon}`,
        target: '_blank', rel: 'noopener noreferrer', title: 'Opens openstreetmap.org (leaves this computer)', onclick: e => e.stopPropagation() }, 'Map') : null));
  } else if (m.kind === 'contact') {
    parts.push(h('details', { class: 'wa-doc vcard', onclick: e => e.stopPropagation() }, h('summary', null, wicon('card'), h('span', { class: 'wa-doc-t' }, md.vcard_name || 'Contact card')),
      md.vcard ? h('pre', { class: 'mono' }, md.vcard) : null));
  } else if (['call', 'poll', 'album', 'scheduled_event', 'status_mention'].includes(m.kind)) {
    parts.push(h('div', { class: 'wa-doc' }, wicon(KIND_ICON[m.kind] || 'doc'), h('div', null, h('div', { class: 'wa-doc-t' }, KIND_LABEL[m.kind]),
      h('div', { class: 'faint' }, `Stored as type ${m.type}. Its details are shown as stored in Forensic info.`))));
  } else if (m.kind === 'other' && !m.text) {
    parts.push(h('div', { class: 'wa-text gone' }, `Message type ${m.type} (meaning not published; see Forensic info)`));
  }
  if (m.kind === 'deleted') parts.push(h('div', { class: 'wa-text gone' }, wicon('gone', 'sm'), m.from_me ? 'You deleted this message' : 'This message was deleted'));
  else if ((m.text && !(m.kind === 'document' && (m.text === md.title || m.text === md.name))) || (!m.text && md.title && ['image', 'video'].includes(m.kind)))
    parts.push(h('div', { class: 'wa-text' }, waText(m.text || md.title)));
  if (m.link) parts.push(h('div', { class: 'wa-linkcard' }, h('div', { class: 'wa-doc-t' }, m.link.title || m.link.url),
    m.link.summary ? h('div', { class: 'muted' }, m.link.summary) : null, h('div', { class: 'mono wa-url' }, m.link.url || '')));
  const grp = m.from_me && chat.kind === 'group' && (m.delivered != null || m.read != null || m.played != null);
  parts.push(h('div', { class: 'wa-meta' },
    m.starred ? h('span', { class: 'wa-star', title: 'Starred on the phone' }, wicon('star')) : null,
    m.bookmarked ? h('span', { class: 'badge warn', title: 'Bookmarked for the report' }, 'bookmark') : null,
    m.replies ? h('button', { class: 'wa-replies', title: `${m.replies} message${m.replies === 1 ? '' : 's'} quote this one. Show them.`, onclick: e => { e.stopPropagation(); waRepliesPanel(m.pk); } }, wicon('reply', 'sm'), String(m.replies)) : null,
    grp ? h('span', { class: 'wa-rcpt', title: 'Group receipts as stored: ZCHILDMESSAGESDELIVEREDCOUNT, ZCHILDMESSAGESREADCOUNT, ZCHILDMESSAGESPLAYEDCOUNT' },
      `${m.delivered ?? 0} delivered · ${m.read ?? 0} read${m.played ? ` · ${m.played} played` : ''}`) : null,
    h('span', { class: 'wa-pk', title: 'ZWAMESSAGE row' }, '#' + m.pk),
    h('span', { title: fmtFull(m.ts) + (m.platform ? `\nLikely sent from: ${m.platform.label} (${Math.round(m.platform.confidence * 100)}%, from the message ID pattern)` : '') }, fmtTime(m.ts, true)), m.from_me ? waTicks(m.tick) : null));
  const cls = 'wa-b' + (m.from_me ? ' out' : ' in') + (first ? ' first' : '') + (m.kind === 'sticker' ? ' bare' : '') + (m.kind === 'deleted' ? ' del' : '') + (WA.sel === m.pk ? ' sel' : '');
  return h('div', { class: 'wa-msg ' + (m.from_me ? 'out' : 'in'), 'data-pk': m.pk },
    h('div', { class: 'wa-col' },
      h('div', { class: cls, role: 'button', tabindex: '0', 'aria-label': `${m.from_me ? 'Sent' : 'Received from ' + m.sender.name} ${fmtFull(m.ts)}`,
        onclick: () => waSelect(m.pk), oncontextmenu: e => waBubbleMenu(e, m),
        onkeydown: e => { if (e.key === 'Enter') waSelect(m.pk); if (e.key === 'ContextMenu' || (e.shiftKey && e.key === 'F10')) { const r = e.currentTarget.getBoundingClientRect(); waBubbleMenu({ preventDefault() {}, clientX: r.left + 20, clientY: r.top + 20 }, m); } } }, parts),
      m.reactions ? waReactions(m) : null));
}

function waBubbleMenu(e, m) {
  const md = m.media || {};
  const text = m.text || md.title || '';
  const utc = m.ts ? new Date(m.ts * 1000).toISOString().replace('T', ' ').slice(0, 19) + ' UTC' : '';
  const pic = ['image', 'sticker', 'gif'].includes(m.kind) && (md.file_id || md.thumb_id || md.rec);
  const full = md.file_id ? `/api/raw/${md.file_id}` : md.rec ? md.rec.url : null;
  const urls = [...new Set((text.match(/\b(?:https?:\/\/|www\.)[^\s<>"'()]+[^\s<>"'().,;:!?]/gi) || []).concat(m.link && m.link.url ? [m.link.url] : []))].slice(0, 5);
  const nReact = (m.reactions || []).length;
  const info = () => [`Chat: ${(WA.chats.find(x => x.id === WA.chat) || {}).name || ''}`, `Sender: ${m.from_me ? 'You (this phone)' : m.sender.name}${m.sender && m.sender.jid ? ' ' + m.sender.jid : ''}`,
    `Time: ${fmtFull(m.ts)} | ${utc}`, `Kind: ${KIND_LABEL[m.kind] || m.kind} (ZMESSAGETYPE ${m.type})`, `Status: ${m.status ?? '—'}`, `ZWAMESSAGE.Z_PK: ${m.pk}`,
    m.stanza ? `ZSTANZAID: ${m.stanza}` : null, m.platform ? `Likely client: ${m.platform.label} (${Math.round(m.platform.confidence * 100)}%, message ID pattern)` : null,
    md.path ? `File: ${md.path}` : null, md.server ? `File: not in the backup · ${WA_SRV[md.server] || md.server}` : null].filter(Boolean).join('\n');
  waMenu(e, [
    { label: 'Copy text', key: 'Ctrl+C', disabled: !text, run: () => waCopyText(text) },
    { label: 'Copy with time and sender', run: () => waCopyText(`[${utc} | ${fmtFull(m.ts)}] ${m.from_me ? 'You' : m.sender.name}: ${text || KIND_LABEL[m.kind] || ''}`) },
    { label: 'Copy message info', run: () => waCopyText(info(), 'Message info copied') },
    { label: 'Copy message IDs', run: () => waCopyText(`ZWAMESSAGE.Z_PK ${m.pk}${m.stanza ? `\nZSTANZAID ${m.stanza}` : ''}`, 'IDs copied') },
    ...urls.map(u => ({ label: `Copy ${u.length > 42 ? u.slice(0, 40) + '…' : u}`, run: () => waCopyText(u, 'Link copied') })),
    md.path ? { label: 'Copy file path', run: () => waCopyText(md.path, 'Path copied') } : null,
    '-',
    full ? { label: 'Open the file', run: () => window.open(full, '_blank', 'noopener') } : null,
    md.server === 'downloadable' || md.server === 'expired' ? { label: md.server === 'expired' ? 'Download from WhatsApp (link expired)' : 'Download from WhatsApp’s server', run: () => waServerOne(md, null, () => waRefreshItems([m.pk])) } : null,
    md.pk && (md.file_id || md.rec) ? { label: 'Find copies in other chats', run: () => waSelect(m.pk, { propagate: true }) } : null,
    pic && md.file_id ? { label: 'Find similar pictures', run: () => go(`/wa/visual?f=${md.file_id}`) } : null,
    pic ? { label: 'View picture', run: () => waOpenLightbox(m.pk) } : null,
    m.quote && !m.quote.missing ? { label: 'Go to the quoted message', run: () => waGoQuote(m.quote, m.pk) } : null,
    m.replies ? { label: `Show the ${m.replies} repl${m.replies === 1 ? 'y' : 'ies'}`, run: () => waRepliesPanel(m.pk) } : null,
    m.sender && m.sender.jid ? { label: m.from_me ? 'Your page' : 'Sender’s page', run: () => go('/wa/person?j=' + enc(m.sender.jid)) } : null,
    nReact ? { label: `Reactions (${nReact})`, run: () => waReactionsPop(e, m) } : null,
    '-',
    { label: 'Forensic info', key: 'Enter', run: () => waSelect(m.pk) },
    { label: 'Copy every stored value', run: async () => { try { waCopy(await api.get(`/api/case/wa/message/${m.pk}`)); } catch (err) { toast(err.message, true); } } },
    m.msg_id ? (m.bookmarked ? { label: 'Remove the bookmark', run: () => waBookmark(m, true) } : { label: 'Bookmark for the report', run: () => waBookmark(m) }) : null,
    WA.tl ? { label: 'View in full context', run: () => waFullContext(m.pk) } : null,
    '-',
    { label: 'Find in this chat', key: 'Ctrl+F', run: () => waFindOpen() },
    { label: 'Copy every loaded message', run: () => waCopyVisible() },
  ]);
}
function waReactionsPop(e, m) {
  waMenu(e, (m.reactions || []).map(r => ({ label: `${r.emoji}  ${r.shape === '7.3' ? `${r.count} in total (channel tally)` : `${r.jid ? fmt_jid(r.jid) : 'who reacted is not recorded'}${r.ts ? ' · ' + fmtFull(r.ts) : ''}`}`,
    run: () => r.jid && go('/wa/person?j=' + enc(r.jid)) })));
}
async function waBookmark(m, remove) {
  try {
    if (remove) await api.del(`/api/case/bookmarks/message/${m.msg_id}`);
    else await api.post('/api/case/bookmarks', { kind: 'message', ref: m.msg_id });
    toast(remove ? 'Bookmark removed' : 'Bookmarked for the report');
    const it = WA.items.find(x => x.pk === m.pk); if (it) { it.bookmarked = !remove; waRenderKeep(); }
    if (WA.sel === m.pk) waSelect(m.pk);
    refreshStatus();
  } catch (e) { toast(e.message, true); }
}
function waCopyVisible() {
  const c = WA.chats.find(x => x.id === WA.chat) || {};
  const lines = [`WhatsApp chat: ${c.name || ''} (${c.jid || ''}) · ${WA.items.length} messages loaded · times in UTC`];
  for (const m of WA.items) {
    const t = m.ts ? new Date(m.ts * 1000).toISOString().replace('T', ' ').slice(0, 19) : '';
    lines.push(`[${t}] #${m.pk} ${m.from_me ? 'You' : m.sender.name}: ${m.kind === 'deleted' ? '(deleted)' : (m.text || (m.media && (m.media.title || m.media.name)) || KIND_LABEL[m.kind] || '')}`);
  }
  waCopyText(lines.join('\n'), `Copied ${WA.items.length} messages`);
}
function waOpenLightbox(pk) {
  const pics = WA.items.filter(m => ['image', 'sticker', 'gif'].includes(m.kind) && m.media && (m.media.file_id || m.media.thumb_id || m.media.rec));
  const items = pics.map(m => {
    const md = m.media, full = md.file_id ? `/api/raw/${md.file_id}` : md.rec ? md.rec.url : null;
    return { pk: m.pk, src: full || `/api/raw/${md.thumb_id}`, save: full ? full + (full.includes('?') ? '&' : '?') + 'download=1' : null,
      title: `${m.from_me ? 'You' : m.sender.name}${!full ? ' · thumbnail only' : ''}`, sub: `${fmtFull(m.ts)} · #${m.pk}`,
      download: !full && (md.server === 'downloadable' || md.server === 'expired') ? () => waServerOne(md, null, () => waRefreshItems([m.pk])) : null,
      onOpen: () => { waJumpTo(m.pk, { select: true }); } };
  });
  waLightbox(items, Math.max(0, items.findIndex(x => x.pk === pk)));
}

// ------------------------------------------------------------------ side panel: forensic info / find / replies
function waToggleInfo(force) {
  if (!WA.grid) return;
  if (waNarrow()) WA.grid.classList.toggle('show-info', force ?? !WA.grid.classList.contains('show-info'));
  else { WA.info = force ?? !WA.info; WA.grid.classList.toggle('no-info', !WA.info); }
  waSyncInfoBtn();
}
function waSyncInfoBtn() {
  const b = WA.thread && WA.thread.querySelector('.wa-info-btn');
  if (!b || !WA.grid) return;
  const on = waNarrow() ? WA.grid.classList.contains('show-info') : WA.info;
  b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on));
}
function waEnsurePanel() {
  if (waNarrow()) WA.grid.classList.add('show-info');
  else if (!WA.info) { WA.info = true; WA.grid.classList.remove('no-info'); }
  waSyncInfoBtn();
}
function waPanelTabs(active) {
  const t = (id, label) => h('button', { class: 'wa-ptab', 'aria-pressed': String(active === id), onclick: () => waPanelShow(id) }, label);
  const n = WA.find && WA.find.r ? WA.find.r.items.length : null;
  return h('div', { class: 'wa-ptabs', role: 'toolbar', 'aria-label': 'Side panel' }, t('info', 'Forensic info'), t('find', n != null ? `Find · ${n.toLocaleString()}${WA.find.r.more ? '+' : ''}` : 'Find'),
    WA.repliesEl ? t('replies', 'Replies') : null, t('media', 'Media'), t('server', 'Server'),
    h('button', { class: 'btn small ghost wa-close', 'aria-label': 'Close the panel', title: 'Close (Esc)', onclick: () => waPanelClose() }, '×'));
}
function waPanelShow(id) {
  if (!WA.infoEl) return;
  WA.panel = id;
  const body = id === 'find' ? (WA.findEl || waBuildFind('')) : id === 'replies' && WA.repliesEl ? WA.repliesEl : id === 'media' ? waMediaPanel()
    : id === 'server' ? waServerPanel() : (WA.infoPadEl || waInfoFacts());
  WA.infoEl.replaceChildren(waPanelTabs(WA.panel), body);
}
function waPanelClose() {
  if (waNarrow()) WA.grid.classList.remove('show-info');
  else if (WA.panel !== 'info') { waPanelShow('info'); return; }
  else { WA.info = false; WA.grid.classList.add('no-info'); }
  waSyncInfoBtn();
  if (WA.scroll) WA.scroll.focus({ preventScroll: true });
}

function waFindOpen(q, auto) {
  if (!WA.scroll) return;
  if (!WA.findEl || (q && (!WA.find || WA.find.q !== q))) waBuildFind(q || (WA.find && WA.find.q) || '');
  waEnsurePanel();
  waPanelShow('find');
  const inp = WA.findEl.querySelector('input[type=search]');
  if (inp && !auto) { inp.focus(); inp.select(); }
}
function waBuildFind(q0) {
  const F = WA.find = { q: q0, sender: '', day: '', kind: '', cs: false, r: null, idx: -1, tok: 0, senders: null, days: null };
  const inp = h('input', { class: 'input', type: 'search', value: q0, placeholder: 'Find in this chat', 'aria-label': 'Words to find in this chat' });
  const cs = h('input', { type: 'checkbox' });
  const kinds = ['', 'text', 'image', 'video', 'audio', 'document', 'sticker', 'location', 'contact', 'link', 'deleted', 'event', 'call', 'poll'];
  const kind = h('select', { class: 'input', 'aria-label': 'Kind of message' }, kinds.map(k => h('option', { value: k }, k ? KIND_LABEL[k] || k : 'Any kind')));
  const st = h('span', { class: 'wa-find-st', 'aria-live': 'polite' });
  const prev = h('button', { class: 'btn small ghost icon-only', title: 'Previous (Shift+Enter)', 'aria-label': 'Previous result', onclick: () => step(-1) }, '‹');
  const next = h('button', { class: 'btn small ghost icon-only', title: 'Next (Enter)', 'aria-label': 'Next result', onclick: () => step(1) }, '›');
  const csv = h('button', { class: 'btn small ghost', title: 'Save these results as CSV (logged in the case)', onclick: () => waCsv('find', params(), csv) }, svg(ICON.down), 'CSV');
  const clear = h('button', { class: 'btn small ghost', hidden: true, title: 'Clear every filter', onclick: () => { inp.value = ''; F.q = ''; F.sender = ''; F.day = ''; F.kind = ''; kind.value = ''; cs.checked = false; F.cs = false; run(); } }, '✕ Clear');
  const senders = h('div', { class: 'wa-chips-s' }), days = h('div', { class: 'wa-chips-s days' });
  const list = h('div', { class: 'wa-find-list', role: 'listbox', tabindex: '-1', 'aria-label': 'Results' });
  const params = () => {
    const p = { chat: WA.chat, q: F.q, sender: F.sender, kind: F.kind, case: F.cs ? '1' : '', tz: waTz() };
    if (F.day) { p.since = waDayTs(F.day); p.until = waDayTs(F.day, true); }
    return p;
  };
  const drawChips = () => {
    const s = F.senders || [], d = F.days || [];
    senders.replaceChildren(...(s.length > 1 || F.sender ? [h('div', { class: 'wa-chips-h' }, 'Sender'), ...s.slice(0, 30).map(x => h('button', { class: 'chip', 'aria-pressed': String(F.sender === (x.jid || '')),
      onclick: () => { F.sender = F.sender === (x.jid || '') ? '' : (x.jid || ''); run(); } }, x.name, h('span', { class: 'faint' }, ' ' + x.n.toLocaleString())))] : []));
    days.replaceChildren(...(d.length > 1 || F.day ? [h('div', { class: 'wa-chips-h' }, `Day (${d.length.toLocaleString()})`), ...d.map(x => h('button', { class: 'chip', 'aria-pressed': String(F.day === x.d),
      onclick: () => { F.day = F.day === x.d ? '' : x.d; run(); } }, x.d, h('span', { class: 'faint' }, ' ' + x.n.toLocaleString())))] : []));
  };
  const drawList = () => {
    const r = F.r;
    clear.hidden = !(F.q || F.sender || F.day || F.kind || F.cs);
    if (!r) { list.replaceChildren(); st.textContent = 'Type a word, or pick a kind of message.'; return; }
    const n = r.items.length;
    st.textContent = n ? (F.idx >= 0 ? `Result ${F.idx + 1} of ${n.toLocaleString()}${r.more ? '+' : ''}` : `${n.toLocaleString()}${r.more ? '+' : ''} result${n === 1 ? '' : 's'}`) : 'No messages match.';
    prev.disabled = next.disabled = !n;
    const show = r.items.slice(0, 1000);
    list.replaceChildren(...show.map((x, i) => h('button', { class: 'wa-hit wa-fhit' + (i === F.idx ? ' on' : ''), role: 'option', 'aria-selected': String(i === F.idx), onclick: () => goIdx(i) },
      h('div', { class: 'row', style: 'justify-content:space-between;gap:8px' }, h('strong', null, x.from_me ? 'You' : x.sender), h('span', { class: 'faint' }, fmtShort(x.ts) + ' ' + fmtTime(x.ts))),
      h('div', null, x.snip ? waSnippet(x.snip) : h('em', { class: 'muted' }, KIND_LABEL[x.kind] || x.kind)))),
      n > show.length ? h('p', { class: 'faint', style: 'padding:8px' }, `Showing the first ${show.length.toLocaleString()}; narrow by sender or day to see the rest.`) : '');
  };
  const run = async () => {
    F.q = inp.value.trim(); F.kind = kind.value; F.cs = cs.checked; F.idx = -1;
    if ((!F.q || F.q.length < 2) && !F.kind && !F.sender && !F.day) { F.r = null; F.senders = F.days = null; drawChips(); drawList(); waPanelTabsRefresh(); if (WA.scroll) waRenderKeep(); return; }
    const my = ++F.tok; st.textContent = 'Searching…';
    try {
      const r = await api.get('/api/case/wa/find?' + new URLSearchParams(Object.entries(params()).filter(([, v]) => v !== '' && v != null)));
      if (my !== F.tok || WA.find !== F) return;
      F.r = r;
      if (!F.sender) F.senders = r.senders;
      if (!F.day) F.days = r.days;
      drawChips(); drawList(); waPanelTabsRefresh(); waRenderKeep();
    } catch (e) { if (my === F.tok) st.textContent = e.message; }
  };
  const goIdx = i => {
    if (!F.r || !F.r.items.length) return;
    F.idx = (i + F.r.items.length) % F.r.items.length;
    drawList();
    const b = list.children[F.idx]; if (b && b.scrollIntoView) b.scrollIntoView({ block: 'nearest' });
    waJumpTo(F.r.items[F.idx].pk);
  };
  const step = d => goIdx(F.idx < 0 ? (d > 0 ? 0 : -1) : F.idx + d);
  let t;
  inp.addEventListener('input', () => { clearTimeout(t); t = setTimeout(run, 400); });
  inp.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); clearTimeout(t); if (inp.value.trim() !== F.q) run().then(() => step(1)); else step(e.shiftKey ? -1 : 1); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); step(1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); step(-1); }
  });
  list.addEventListener('keydown', e => { if (e.key === 'ArrowDown') { e.preventDefault(); step(1); } else if (e.key === 'ArrowUp') { e.preventDefault(); step(-1); } });
  kind.onchange = run; cs.onchange = run;
  WA.findEl = h('div', { class: 'wa-find' },
    h('div', { class: 'wa-find-top' }, inp, h('label', { class: 'wx-opt', title: 'Match upper and lower case exactly' }, cs, ' Aa'), kind),
    h('div', { class: 'wa-find-nav' }, st, h('span', { class: 'row', style: 'gap:2px;margin-left:auto' }, prev, next, clear, csv)),
    senders, days, list);
  drawList();
  if (q0) run();
  return WA.findEl;
}
function waPanelTabsRefresh() { if (WA.infoEl && WA.panel === 'find') { const t = WA.infoEl.querySelector('.wa-ptabs'); if (t) t.replaceWith(waPanelTabs('find')); } }
/* Re-render the loaded messages without moving (marks the words being looked for). */
function waRenderKeep() { if (!WA.scroll) return; const top = WA.scroll.scrollTop; waRenderThread(); WA.scroll.scrollTop = top; }

async function waRepliesPanel(pk) {
  WA.repliesEl = h('div', { class: 'wa-info-pad' }, spinner());
  waEnsurePanel(); waPanelShow('replies');
  const el = WA.repliesEl;
  try {
    const r = await api.get(`/api/case/wa/replies/${pk}`);
    const m = r.message;
    el.replaceChildren(h('h3', null, 'Replies'),
      h('div', { class: 'wa-quote-orig' }, h('div', { class: 'faint' }, `${m.from_me ? 'You' : m.sender.name} · ${fmtFull(m.ts)} · #${m.pk}`), h('div', null, m.text || (m.media && m.media.title) || KIND_LABEL[m.kind] || '')),
      h('p', { class: 'muted' }, `${r.replies.length} message${r.replies.length === 1 ? '' : 's'} quote this one (matched by ZWAMEDIAITEM.ZMETADATA field 5 = this message’s ZSTANZAID).`),
      h('button', { class: 'btn small', style: 'margin-bottom:8px', onclick: () => waJumpTo(m.pk) }, 'Go to the original'),
      ...r.replies.map(x => h('button', { class: 'wa-hit', onclick: () => x.chat === WA.chat ? waJumpTo(x.pk) : waGoChat(x.chat, x.pk) },
        h('div', { class: 'row', style: 'justify-content:space-between;gap:8px' }, h('strong', null, x.from_me ? 'You' : x.sender.name), h('span', { class: 'faint' }, fmtShort(x.ts) + ' ' + fmtTime(x.ts))),
        x.chat !== WA.chat ? h('div', { class: 'faint' }, 'in ' + x.chat_name) : null,
        h('div', null, x.text || (x.media && x.media.title) || KIND_LABEL[x.kind] || ''))));
  } catch (e) { el.replaceChildren(h('p', { class: 'err' }, e.message)); }
}

document.addEventListener('keydown', e => {
  if (!WA.scroll || !document.body.contains(WA.scroll) || !$('#overlay').hidden || WA.menu) return;
  const field = e.target.closest && e.target.closest('input, textarea, select');
  const k = e.key;
  if ((e.ctrlKey || e.metaKey) && !e.altKey && k.toLowerCase() === 'f') { e.preventDefault(); waFindOpen(); return; }
  if (e.altKey && k === 'ArrowLeft') { e.preventDefault(); history.back(); return; }
  // Ctrl+Plus / Ctrl+Minus: text size of the chat (WAInsight), not the browser's zoom
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (k === '=' || k === '+' || k === '-')) { e.preventDefault(); waFont(k === '-' ? -1 : 1); return; }
  if (field && k !== 'Escape') return;
  // Ctrl+C with nothing highlighted copies the selected message (WAInsight)
  if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === 'c' && WA.sel && !String(window.getSelection() || '')) {
    const m = WA.items.find(x => x.pk === WA.sel);
    const t = m && (m.text || (m.media && m.media.title));
    if (t) { e.preventDefault(); waCopyText(t, 'Message copied'); }
    return;
  }
  if ((e.ctrlKey || e.metaKey) && k === 'Home') { e.preventDefault(); waEdge('first'); return; }
  if ((e.ctrlKey || e.metaKey) && k === 'End') { e.preventDefault(); waEdge('last'); return; }
  if (k !== 'Escape') return;
  if (field) { if (field.closest('.wa-find')) { e.preventDefault(); field.blur(); waPanelClose(); } return; }
  e.preventDefault();
  if (waNarrow() && WA.grid.classList.contains('show-info')) { WA.grid.classList.remove('show-info'); waSyncInfoBtn(); return; }
  if (!waNarrow() && WA.panel !== 'info' && WA.info) { waPanelShow('info'); return; }
  if (WA.qstack.length) { const p = WA.qstack.pop(); waReturnBtn(WA.qstack.length > 0); waJumpTo(p); return; }
  waBack();
});
window.addEventListener('resize', () => { if (WA.grid) waSyncInfoBtn(); });

function waMissing(m, md) {
  return h('div', { class: 'wa-missing' }, wicon(KIND_ICON[m.kind] || 'doc'),
    h('span', { class: 'wa-miss-t' }, `${KIND_LABEL[m.kind] || 'File'} not in the backup`, md.name ? h('span', { class: 'mono faint' }, ' ' + md.name) : null),
    waServerCtl(md, () => waRefreshItems([m.pk])));
}

// ------------------------------------------------------------------ forensic info
/* With no message selected the panel shows the facts of the open chat. */
function waInfoFacts() {
  const c = (WA.chats || []).find(x => x.id === WA.chat);
  const pad = h('div', { class: 'wa-info-pad' }, h('h3', null, 'Forensic info'));
  if (c) pad.append(h('dl', { class: 'kv' },
    h('dt', null, 'Chat'), h('dd', null, c.name),
    c.jid ? [h('dt', null, 'JID'), h('dd', { class: 'mono' }, c.jid)] : null,
    h('dt', null, 'Row'), h('dd', { class: 'mono' }, c.id === -1 ? 'messages whose ZWACHATSESSION row is gone' : `ZWACHATSESSION Z_PK ${c.id}`),
    c.name_source ? [h('dt', null, 'Name from'), h('dd', null, c.name_source)] : null,
    h('dt', null, 'Messages'), h('dd', null, (c.count || 0).toLocaleString()),
    c.first_ts ? [h('dt', null, 'First'), h('dd', null, fmtFull(c.first_ts))] : null,
    c.last_ts ? [h('dt', null, 'Last'), h('dd', null, fmtFull(c.last_ts))] : null,
    [['Media', c.n_media], ['Documents', c.n_docs], ['Links', c.n_links], ['Deleted', c.n_deleted], ['Starred', c.n_starred], ['Unread when backed up', c.unread]]
      .filter(([, v]) => v).map(([k, v]) => [h('dt', null, k), h('dd', null, Number(v).toLocaleString())]),
    c.archived ? [h('dt', null, 'Archived'), h('dd', null, 'yes (ZARCHIVED)')] : null));
  pad.append(h('p', { class: 'muted', style: 'margin-top:12px' }, 'Select a message to see every database row behind it: the raw columns, decoded times, the sender’s JID and where its media sits in the backup. Right-click a message for more.'));
  return pad;
}
function waInfoEmpty() {
  if (!WA.infoEl) return;
  WA.infoPadEl = null;
  if (WA.panel === 'info' || !WA.panel) { WA.panel = 'info'; WA.infoEl.replaceChildren(waPanelTabs('info'), waInfoFacts()); }
}

async function waSelect(pk, opts = {}) {
  WA.sel = pk;
  for (const b of WA.scroll ? WA.scroll.querySelectorAll('.wa-b, .wa-event') : []) b.classList.toggle('sel', Number(b.closest('.wa-msg').dataset.pk) === pk);
  WA.panel = 'info';
  if (!opts.quiet) waEnsurePanel();  // a selection restored on opening a chat does not open a hidden panel
  WA.infoPadEl = h('div', { class: 'wa-info-pad' }, spinner());
  WA.infoEl.replaceChildren(waPanelTabs('info'), WA.infoPadEl);
  let d;
  try { d = await api.get(`/api/case/wa/message/${pk}`); }
  catch (e) {
    if (WA.sel !== pk) return;
    WA.infoPadEl = h('div', { class: 'wa-info-pad' }, h('h3', null, `Message #${pk}`), h('p', { class: 'err' }, `Could not read this message’s rows: ${e.message}`),
      h('button', { class: 'btn small', onclick: () => waSelect(pk) }, 'Try again'));
    if (WA.panel === 'info') WA.infoEl.replaceChildren(waPanelTabs('info'), WA.infoPadEl);
    return;
  }
  if (WA.sel !== pk) return;  // a later selection won
  const main = d.tables[0];
  const val = (col) => (main.fields.find(f => f.column === col) || {});
  const item = (WA.items || []).find(x => x.pk === pk) || {};
  const marked = !!item.bookmarked;
  const pad = h('div', { class: 'wa-info-pad' },
    h('h3', null, `Message #${pk}`),
    h('dl', { class: 'kv' },
      h('dt', null, 'Type'), h('dd', null, `${KIND_LABEL[d.kind] || d.type_label || d.kind} (code ${d.type_code})`,
        d.type_source ? h('div', { class: 'faint' }, `meaning ${d.type_source}`) : null),
      h('dt', null, 'Status'), h('dd', null, d.status_code == null ? '—' : `${d.status_code}${d.status_label ? ' · ' + d.status_label : ''}`),
      h('dt', null, 'Sender'), h('dd', null, d.sender.name, d.sender.jid ? h('div', { class: 'mono faint' }, d.sender.jid) : null,
        d.sender.name_source ? h('div', { class: 'faint' }, 'name from ' + d.sender.name_source) : null),
      h('dt', null, 'Date'), h('dd', null, fmtFull(waUnix(val('ZMESSAGEDATE'))), h('div', { class: 'mono faint' }, 'ZMESSAGEDATE ' + String(val('ZMESSAGEDATE').value))),
      val('ZSENTDATE').value ? [h('dt', null, 'Sent date'), h('dd', null, fmtFull(waUnix(val('ZSENTDATE'))), h('div', { class: 'mono faint' }, 'ZSENTDATE ' + String(val('ZSENTDATE').value)))] : null,
      h('dt', null, 'Stanza ID'), h('dd', { class: 'mono' }, val('ZSTANZAID').value || '—'),
      item.platform ? [h('dt', null, 'Likely client'), h('dd', null, `${item.platform.label} (${Math.round(item.platform.confidence * 100)}%)`,
        h('div', { class: 'faint' }, 'read from the message ID pattern (WAInsight’s rules, empirical; WhatsApp does not document it)'))] : null,
      d.flags_bits && d.flags_bits.length ? [h('dt', null, 'ZFLAGS'), h('dd', { class: 'mono' }, `${val('ZFLAGS').value} · bits ${d.flags_bits.join(', ')}`, h('div', { class: 'faint', style: 'font-family:var(--font)' }, 'bit meanings are not published; shown as stored'))] : null),
    h('div', { class: 'row', style: 'gap:8px;margin:12px 0;flex-wrap:wrap' },
      d.msg_id ? h('button', { class: 'btn small', disabled: marked, title: marked ? 'Already in the report’s bookmarks' : 'Add to the report’s bookmarks',
        onclick: () => waBookmark({ ...item, pk, msg_id: d.msg_id }) }, svg(ICON.bookmarks), marked ? 'Bookmarked' : 'Bookmark') : null,
      h('button', { class: 'btn small ghost', onclick: () => waCopy(d) }, 'Copy as text'),
      item.replies ? h('button', { class: 'btn small ghost', onclick: () => waRepliesPanel(pk) }, `Replies (${item.replies})`) : null),
    d.quote ? [h('h4', null, 'Reply to'), d.quote.missing
      ? h('p', { class: 'faint' }, 'The quoted message (stanza ID ', h('span', { class: 'mono' }, d.quote.id), ') is not in this database.')
      : h('button', { class: 'wa-hit', onclick: () => d.quote.chat === WA.chat ? waGoQuote(d.quote, pk) : waGoChat(d.quote.chat, d.quote.pk) },
        h('div', { class: 'faint' }, `${d.quote.from_me ? 'You' : d.quote.sender} · ${fmtFull(d.quote.ts)} · #${d.quote.pk}`), h('div', null, d.quote.text || KIND_LABEL[d.quote.kind] || ''))] : null,
    h('h4', null, 'Source'),
    h('dl', { class: 'kv' }, h('dt', null, 'Database'), h('dd', { class: 'mono' }, d.source.database),
      h('dt', null, 'Table, row'), h('dd', { class: 'mono' }, `${d.source.table} · Z_PK ${d.source.row}`),
      h('dt', null, 'SHA-256'), h('dd', { class: 'mono', title: 'SHA-256 of the working copy that was read' }, (d.source.working_sha256 || '—').slice(0, 32) + '…')));
  if (d.files.length) {
    pad.append(h('h4', null, 'Files'));
    for (const f of d.files) pad.append(h('div', { class: 'wa-file' },
      h('div', null, h('strong', null, f.role), ' ', f.in_backup ? h('span', { class: 'badge ok' }, 'in backup') : h('span', { class: 'badge bad' }, 'not in backup')),
      h('div', { class: 'mono faint' }, `${f.column}: ${f.stored_path}`),
      f.in_backup ? h('div', { class: 'mono faint' }, `${size(f.size)} · ${f.backup_path}`) : null,
      f.in_backup ? h('div', { class: 'row', style: 'gap:6px;margin-top:6px' },
        h('a', { class: 'btn small ghost', href: `/api/raw/${f.file_id}`, target: '_blank', rel: 'noopener' }, 'View'),
        h('a', { class: 'btn small ghost', href: `/api/raw/${f.file_id}?download=1` }, svg(ICON.down), 'Export')) : null));
    const mediaPk = (d.tables.find(t => t.table === 'ZWAMEDIAITEM') || {}).pk;
    if (mediaPk && ['image', 'video', 'audio', 'document', 'sticker', 'gif'].includes(d.kind)) {
      const slot = h('div');
      pad.append(h('button', { class: 'btn small', style: 'margin-top:8px', onclick: async (e) => {
        e.currentTarget.disabled = true; slot.replaceChildren(spinner());
        try { waPropagation(slot, await api.get(`/api/case/wa/propagation/${mediaPk}`)); } catch (err) { slot.replaceChildren(h('p', { class: 'err' }, err.message)); }
      }, ...(opts.propagate ? { 'data-auto': '1' } : {}) }, 'Find this file in other chats'), slot);
      if (opts.propagate) setTimeout(() => { const b = pad.querySelector('[data-auto]'); if (b && !b.disabled) b.click(); }, 0);
      const img = d.files.find(f => f.in_backup && f.role === 'media');
      if (img && ['image', 'sticker', 'gif'].includes(d.kind)) pad.append(h('button', { class: 'btn small ghost', style: 'margin:8px 0 0 6px', title: 'Pictures that look the same, even recompressed or resized', onclick: () => go(`/wa/visual?f=${img.file_id}`) }, 'Find similar pictures'));
    }
  }
  if (d.media_key && d.media_key.length) {
    pad.append(h('h4', null, 'Media key record'),
      h('p', { class: 'faint', style: 'margin:-4px 0 6px;font-size:12px' }, 'ZWAMEDIAITEM.ZMEDIAKEY, decoded. Field 1 is the key WhatsApp uses to decrypt the file it downloads; the other fields are shown as stored.'),
      h('dl', { class: 'kv' }, d.media_key.map(f => [
        h('dt', null, f.field === 1 ? 'Field 1 · media key' : `Field ${f.field}`),
        h('dd', { class: 'mono' }, f.hex != null ? [f.hex, f.len === 32 && f.field !== 1 ? h('button', { class: 'btn small ghost', style: 'margin-left:6px', title: 'Find files and messages with this value', onclick: () => go('/wa/search?q=' + f.hex) }, 'Search') : null]
          : [String(f.value), f.value > 1.2e9 && f.value < 2.2e9 ? h('span', { class: 'faint' }, ` · read as Unix time: ${fmtFull(f.value)}`) : null])])));
  }
  for (const dec of d.decoded || []) {
    pad.append(h('h4', null, `${dec.table}.${dec.column}, decoded`),
      dec.notes.length ? h('ul', { class: 'wa-notes' }, dec.notes.map(n => h('li', null, n))) : null,
      h('details', { class: 'wa-rowdump' }, h('summary', null, 'Every field as stored'), h('div', { class: 'wa-pb' }, waPbTree(dec.fields))));
  }
  pad.append(h('h4', null, 'Database rows'));
  for (const t of d.tables) {
    pad.append(h('details', { class: 'wa-rowdump', open: t.table === 'ZWAMESSAGE' },
      h('summary', null, h('span', { class: 'mono' }, t.table), t.pk != null ? h('span', { class: 'faint' }, ` · Z_PK ${t.pk}`) : null),
      h('table', { class: 'table mono' }, h('tbody', null, t.fields.filter(f => f.value !== null && f.value !== '').map(f => h('tr', null,
        h('td', null, f.column),
        h('td', null, f.value && f.value.$blob ? `blob ${f.value.length} bytes: ${f.value.hex}${f.value.truncated ? '…' : ''}` : String(f.value),
          f.decoded ? h('div', { class: 'faint', style: 'font-family:var(--font)' }, f.decoded) : null)))))));
  }
  WA.infoPadEl = pad;
  if (WA.panel === 'info') WA.infoEl.replaceChildren(waPanelTabs('info'), pad);
}
function waPbTree(fields) {
  return h('ul', { class: 'mono' }, fields.map(f => h('li', null, `field ${f.field} `, h('span', { class: 'faint' }, `(wire ${f.wire}) `),
    f.value != null ? String(f.value) : f.text != null && !f.sub ? `"${f.text}"` : `${f.len} bytes${f.sub ? '' : ': ' + (f.hex || '').slice(0, 96) + ((f.hex || '').length > 96 ? '…' : '')}`,
    f.sub ? waPbTree(f.sub) : null)));
}
function waUnix(f) { return f && typeof f.value === 'number' ? f.value + 978307200 : null; }

function waPropagation(slot, r) {
  const rows = r.matches;
  slot.replaceChildren(
    h('p', { class: 'muted', style: 'margin:8px 0 4px' }, rows.length ? `Same file in ${rows.length} other message${rows.length > 1 ? 's' : ''}:` : 'No other message carries this file.',
      r.note ? h('div', { class: 'faint' }, r.note) : null),
    ...rows.map(x => h('button', { class: 'wa-hit', onclick: () => waGoChat(x.chat, x.msg) },
      h('div', null, h('strong', null, x.chat_name), ' ', x.verdict === 'identical' ? h('span', { class: 'badge ok', title: x.sha256 }, 'identical SHA-256') : h('span', { class: 'badge warn' }, 'same size')),
      h('div', { class: 'faint' }, `${x.from_me ? 'Sent by you' : 'From ' + x.sender} · ${fmtFull(x.ts)}`))));
}

function waCopy(d) {
  const m = d.tables[0].fields;
  const lines = [`WhatsApp message, ZWAMESSAGE Z_PK ${d.pk}`, `Database: ${d.source.database} (${d.source.domain})`, `Working copy SHA-256: ${d.source.working_sha256}`,
    `Sender: ${d.sender.name} ${d.sender.jid || ''}`, ...m.filter(f => f.value !== null && !(f.value && f.value.$blob)).map(f => `${f.column}: ${f.value}${f.decoded ? ` (${f.decoded})` : ''}`)];
  navigator.clipboard.writeText(lines.join('\n')).then(() => toast('Copied'), () => toast('Copy failed', true));
}


// ------------------------------------------------------------------ media
async function waMedia(body, params) {
  const chat0 = params.get('chat');
  const f = WA.mediaFilter;
  if (f.chat0 !== chat0) { f.chat0 = chat0; f.chat = chat0 || ''; f.sender = ''; }
  const page = h('div', { class: 'page wa-page' });
  body.append(page);
  let offset = 0, total = 0, tok = 0, loaded = [];
  const picked = new Set();
  const tsz = WA.tileSize || 170;
  const grid = h('div', { class: 'wa-grid', tabindex: '-1', style: `--wa-tile:${tsz}px` });
  const more = h('button', { class: 'btn', hidden: true, onclick: () => load(false) }, 'Load more');
  const head = h('div'), selBar = h('div', { class: 'wa-selbar', hidden: true });
  const qs = () => {
    const q = new URLSearchParams({ sort: f.sort || 'new' });
    for (const k of ['kind', 'state', 'chat', 'direction', 'sender']) if (f[k]) q.set(k, f[k]);
    if (f.from) q.set('since', String(waDayTs(f.from))); if (f.to) q.set('until', String(waDayTs(f.to, true)));
    if (f.minKb) q.set('min_size', String(Math.round(f.minKb * 1024))); if (f.maxKb) q.set('max_size', String(Math.round(f.maxKb * 1024)));
    return q;
  };
  const syncSel = () => {
    selBar.hidden = !picked.size;
    const items = loaded.filter(x => picked.has(x.pk));
    selBar.replaceChildren(h('strong', null, `${picked.size.toLocaleString()} selected`),
      h('button', { class: 'btn small', onclick: () => waCopyText(items.map(x => x.path || `(no file path) media row ${x.pk}`).join('\n'), `Copied ${items.length} paths`) }, 'Copy paths'),
      items.some(x => x.server === 'downloadable' || x.server === 'expired') ? h('button', { class: 'btn small', onclick: async () => {
        const res = await waServerRun({ media: items.filter(x => x.server).map(x => x.pk) }).catch(e => { toast(e.message, true); return null; });
        if (res) { toast(waServerSummary(res)); load(true); }
      } }, 'Download the missing ones from WhatsApp') : null,
      h('button', { class: 'btn small', title: 'Export the chats these items are in, with their media, through the Export centre (Ctrl+E)', onclick: exportSel }, svg(ICON.down), 'Export selected'),
      h('button', { class: 'btn small ghost', onclick: () => { picked.clear(); for (const c of grid.querySelectorAll('.wa-tile-pick')) c.checked = false; syncSel(); } }, 'Clear'),
      h('span', { class: 'faint' }, 'Ctrl+A selects every loaded item.'));
  };
  const pick = (m, on) => { on ? picked.add(m.pk) : picked.delete(m.pk); syncSel(); };
  const exportSel = () => {
    const ids = new Set(loaded.filter(x => picked.has(x.pk)).map(x => x.chat));
    const jids = (WA.chats || []).filter(c => ids.has(c.id)).map(c => c.jid);
    waExportChats(jids, `media of ${ids.size} chat${ids.size === 1 ? '' : 's'}`, ['wa_chats', 'html']);
  };
  const draw = (items, append) => {
    if (f.view === 'table') {
      grid.className = 'wa-mtable';
      grid.replaceChildren(waTable([
        { key: 'pick', label: '', sortable: false, cell: m => h('input', { type: 'checkbox', class: 'wa-tile-pick', checked: picked.has(m.pk), 'aria-label': 'Select', onchange: e => pick(m, e.target.checked) }) },
        { key: 'thumb', label: '', sortable: false, cell: m => { const src = waTileSrc(m); return src ? h('img', { class: 'wa-mt-img', src, alt: '', loading: 'lazy' }) : wicon(KIND_ICON[m.kind] || 'doc'); } },
        { key: 'kind', label: 'Kind', cell: m => KIND_LABEL[m.kind] || m.kind },
        { key: 'chat_name', label: 'Chat' }, { key: 'sender', label: 'Sender' },
        { key: 'ts', label: 'When', date: true, cell: m => h('span', { class: 'nowrap' }, fmtFull(m.ts)) },
        { key: 'size', label: 'Size', num: true, cell: m => m.size ? size(m.size) : '—' },
        { key: 'state', label: 'File', cell: m => m.state === 'in_backup' ? 'in the backup' : m.state === 'recovered' ? 'retrieved' : [m.state === 'thumb_only' ? 'thumbnail only' : 'not in the backup', m.server ? h('div', { class: 'faint' }, WA_SRV[m.server]) : null] },
        { key: 'act', label: '', sortable: false, cell: m => waServerCtl(m, () => load(true), true) || '' },
      ], loaded, { sortKey: 'ts', onRow: m => waGoChat(m.chat, m.msg), empty: 'No media matches these filters.',
        onMenu: (e, m) => waTileMenu(e, m, () => waMediaView(loaded, m), () => load(true)) }));
      return;
    }
    grid.className = 'wa-grid';
    if (!append) grid.replaceChildren();
    for (const m of items) grid.append(waTile(m, () => waMediaView(loaded, m), { picked: picked.has(m.pk), onPick: on => pick(m, on), after: () => load(true) }));
    if (!loaded.length) grid.append(h('div', { class: 'empty' }, 'No media matches these filters.'));
  };
  const load = async (reset) => {
    const my = ++tok;
    more.disabled = true;
    const q = qs(); q.set('offset', String(reset ? 0 : offset));
    let r;
    try { r = await api.get('/api/case/wa/media?' + q); }
    catch (e) { if (my === tok) { grid.replaceChildren(h('p', { class: 'err' }, e.message)); more.disabled = false; } return; }
    if (my !== tok) return;  // a newer filter change won; drop this answer
    if (reset) { offset = 0; loaded = []; picked.clear(); syncSel(); drawHead(r); }
    total = r.total; offset += r.items.length; loaded = loaded.concat(r.items);
    draw(r.items, !reset);
    more.hidden = offset >= total; more.disabled = false;
    more.textContent = `Load more (${(total - offset).toLocaleString()} left)`;
  };
  const drawHead = (r) => {
    const kinds = [['', 'All'], ['image', 'Photos'], ['video', 'Videos'], ['audio', 'Audio'], ['document', 'Documents'], ['sticker', 'Stickers'], ['gif', 'GIFs']]
      .filter(([k]) => !k || r.by_kind[k] || f.kind === k);
    const st = { ...r.by_state, ...r.by_server };
    const states = [['', 'Any'], ['in_backup', 'In the backup'], ['recovered', 'Retrieved from server'], ['thumb_only', 'Thumbnail only'], ['missing', 'Not in the backup'],
      ['downloadable', 'On WhatsApp’s server'], ['expired', 'Link expired']].filter(([k]) => !k || st[k] || f.state === k);
    const all = o => Object.values(o).reduce((a, n) => a + n, 0);
    const chipset = (opts, key, counts, tot) => h('div', { class: 'chips' }, opts.map(([k, l]) => h('button', { class: 'chip', 'aria-pressed': (f[key] || '') === k ? 'true' : 'false',
      onclick: () => { f[key] = k; load(true); } }, l, h('span', { class: 'faint' }, ' ' + String(k ? counts[k] || 0 : tot)))));
    const sel = (key, opts, label, style) => h('select', { class: 'input', style: style || 'width:auto', 'aria-label': label, onchange: e => { f[key] = e.target.value; load(true); } },
      opts.map(([v, l]) => h('option', { value: v, selected: (f[key] || '') === v }, l)));
    const inp = (key, attrs) => h('input', { class: 'input', value: f[key] || '', ...attrs, onchange: e => { f[key] = e.target.value; load(true); } });
    const cname = f.chat && WA.chats ? (WA.chats.find(c => c.id === Number(f.chat)) || {}).name : null;
    const tileSize = h('input', { type: 'range', min: '110', max: '300', step: '10', value: String(WA.tileSize || 170), 'aria-label': 'Tile size', title: 'Tile size (Ctrl + mouse wheel on the tiles)',
      oninput: e => { WA.tileSize = Number(e.target.value); grid.style.setProperty('--wa-tile', WA.tileSize + 'px'); } });
    const viewBtn = (v, l) => h('button', { class: 'btn small ghost wa-seg' + ((f.view || 'grid') === v ? ' on' : ''), 'aria-pressed': String((f.view || 'grid') === v), onclick: () => { f.view = v; drawHead(r); draw(loaded, false); } }, l);
    head.replaceChildren(waPageHead(cname ? `Media in ${cname}` : 'All media',
      `${r.total.toLocaleString()} item${r.total === 1 ? '' : 's'}. Thumbnails are what WhatsApp kept when the full file was not backed up; they are evidence too. Click a tile to open it in its chat; Space shows it large; right-click for more.`,
      h('a', { class: 'btn small', href: '#/wa/visual' }, 'Find a picture'), h('a', { class: 'btn small ghost', href: '#/wa/recover' }, 'Media from WhatsApp’s server'),
      waCsvBtn('media', () => ({ kind: f.kind, state: f.state, chat: f.chat || '' })),
      cname && chat0 ? h('a', { class: 'btn small ghost', href: '#/wa/media' }, 'All chats') : null),
      h('div', { class: 'wa-filters' }, chipset(kinds, 'kind', r.by_kind, all(r.by_kind)), chipset(states, 'state', st, all(r.by_state)),
        h('div', { class: 'row wa-mfilt' },
          sel('chat', [['', 'Every chat']].concat((WA.chats || []).filter(c => c.n_media || c.n_docs || String(c.id) === f.chat).map(c => [String(c.id), c.name])), 'Chat', 'width:auto;max-width:220px'),
          sel('sender', [['', 'Anyone']].concat((r.senders || []).map(x => [x.jid || '', `${x.name} (${x.n.toLocaleString()})`])), 'Sender', 'width:auto;max-width:220px'),
          sel('direction', [['', 'Sent and received'], ['out', 'Sent from this phone'], ['in', 'Received']], 'Direction'),
          h('span', { class: 'faint' }, 'From'), inp('from', { type: 'date', 'aria-label': 'From date' }), h('span', { class: 'faint' }, 'to'), inp('to', { type: 'date', 'aria-label': 'To date' }),
          inp('minKb', { type: 'number', min: '0', placeholder: 'min KB', 'aria-label': 'Smallest size in KB', style: 'width:92px' }),
          inp('maxKb', { type: 'number', min: '0', placeholder: 'max KB', 'aria-label': 'Largest size in KB', style: 'width:92px' }),
          sel('sort', [['new', 'Newest first'], ['old', 'Oldest first'], ['large', 'Largest first'], ['small', 'Smallest first']], 'Sort')),
        h('div', { class: 'row wa-mfilt' }, h('div', { class: 'row', style: 'gap:2px', role: 'group', 'aria-label': 'View' }, viewBtn('grid', 'Grid'), viewBtn('table', 'Table')), (f.view || 'grid') === 'grid' ? tileSize : null,
          ['kind', 'state', 'sender', 'direction', 'from', 'to', 'minKb', 'maxKb'].some(k => f[k]) || (f.chat && !chat0) ? h('button', { class: 'btn small ghost', onclick: () => {
            for (const k of ['kind', 'state', 'sender', 'direction', 'from', 'to', 'minKb', 'maxKb']) f[k] = ''; f.chat = chat0 || ''; load(true); } }, '✕ Clear all') : null)));
  };
  grid.addEventListener('wheel', e => {
    if (!e.ctrlKey || f.view === 'table') return;
    e.preventDefault();
    WA.tileSize = Math.max(110, Math.min(300, (WA.tileSize || 170) + (e.deltaY < 0 ? 10 : -10)));
    grid.style.setProperty('--wa-tile', WA.tileSize + 'px');
    const r = head.querySelector('input[type=range]'); if (r) r.value = String(WA.tileSize);
  }, { passive: false });
  const onKey = e => {
    if (!document.body.contains(page)) { document.removeEventListener('keydown', onKey); return; }
    if (!$('#overlay').hidden || (e.target.closest && e.target.closest('input, textarea, select'))) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'e' && picked.size) { e.preventDefault(); exportSel(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') { e.preventDefault(); for (const m of loaded) picked.add(m.pk); for (const c of grid.querySelectorAll('.wa-tile-pick')) c.checked = true; syncSel(); }
  };
  document.addEventListener('keydown', onKey);
  page.append(head, selBar, grid, h('div', { style: 'margin-top:16px' }, more));
  if (!WA.chats) WA.chats = (await api.get('/api/case/wa/chats')).items;
  await load(true);
}

function waMediaView(loaded, m) {
  const ok = x => ['image', 'sticker', 'gif'].includes(x.kind) ? (x.file_id || x.thumb_id || x.rec) : ['video', 'audio'].includes(x.kind) && (x.file_id || x.rec);
  const items = loaded.filter(ok).map(x => {
    const full = x.file_id ? `/api/raw/${x.file_id}` : x.rec ? x.rec.url : null;
    return { id: x.msg, src: full || `/api/raw/${x.thumb_id}`, type: ['video', 'audio'].includes(x.kind) ? x.kind : 'image', poster: x.thumb_id ? `/api/raw/${x.thumb_id}` : null,
      save: full ? full + (full.includes('?') ? '&' : '?') + 'download=1' : null,
      download: !full && (x.server === 'downloadable' || x.server === 'expired') ? () => waServerOne(x, null) : null,
      title: `${x.chat_name || ''}${!full ? ' · thumbnail only' : ''}`, sub: `${fmtFull(x.ts)} · ${x.from_me ? 'sent' : 'received'} · ${size(x.size)}`,
      onOpen: () => waGoChat(x.chat, x.msg) };
  });
  waLightbox(items, Math.max(0, items.findIndex(x => x.id === m.msg)));
}

function waTileSrc(m) {
  const pic = ['image', 'sticker', 'gif'].includes(m.kind);
  return m.file_id && pic ? `/api/raw/${m.file_id}` : m.rec && pic ? m.rec.url : m.thumb_id ? `/api/raw/${m.thumb_id}` : null;
}
function waTileMenu(e, m, onView, after) {
  const full = m.file_id ? `/api/raw/${m.file_id}` : m.rec ? m.rec.url : null;
  waMenu(e, [
    { label: 'Open in its chat', key: 'Enter', run: () => waGoChat(m.chat, m.msg) },
    onView ? { label: 'View large', key: 'Space', run: onView } : null,
    full ? { label: 'Save a copy', run: () => { const a = h('a', { href: full + (full.includes('?') ? '&' : '?') + 'download=1' }); a.click(); } } : null,
    m.server === 'downloadable' || m.server === 'expired' ? { label: m.server === 'expired' ? 'Download from WhatsApp (link expired)' : 'Download from WhatsApp’s server', run: () => waServerOne(m, null, after) } : null,
    m.path ? { label: 'Copy file path', run: () => waCopyText(m.path, 'Path copied') } : null,
    m.file_id && ['image', 'sticker', 'gif'].includes(m.kind) ? { label: 'Find similar pictures', run: () => go(`/wa/visual?f=${m.file_id}`) } : null,
    m.sender_jid ? { label: 'Sender’s page', run: () => go('/wa/person?j=' + enc(m.sender_jid)) } : null,
  ]);
}
function waTile(m, onView, opts = {}) {
  const src = waTileSrc(m);
  const badge = m.state === 'in_backup' ? null : m.state === 'recovered' ? h('span', { class: 'wa-flag green' }, 'retrieved from server')
    : h('span', { class: 'wa-flag ' + (m.state === 'thumb_only' ? 'amber' : 'red') }, m.state === 'thumb_only' ? 'thumbnail only' : 'not in backup');
  const ctl = opts.after !== undefined && (m.server === 'downloadable' || m.server === 'expired') ? waServerCtl(m, opts.after, true) : null;
  const tile = h('div', { class: 'wa-tile-w' + (opts.picked ? ' picked' : '') },
    h('button', { class: 'wa-tile', onclick: e => { if ((e.ctrlKey || e.metaKey) && opts.onPick) { e.preventDefault(); const c = tile.querySelector('.wa-tile-pick'); c.checked = !c.checked; opts.onPick(c.checked); tile.classList.toggle('picked', c.checked); return; } waGoChat(m.chat, m.msg); },
      onkeydown: e => { if (e.key === ' ' && onView) { e.preventDefault(); onView(); } },
      oncontextmenu: e => waTileMenu(e, m, onView, opts.after),
      title: `Open in ${m.chat_name || 'chat'} · ${fmtFull(m.ts)} (Enter) · Space to view` },
      src ? h('img', { src, alt: '', loading: 'lazy' }) : h('span', { class: 'wa-tile-ic' }, wicon(KIND_ICON[m.kind] || 'doc'),
        h('span', null, m.kind === 'audio' ? `${m.voice ? 'Voice message' : 'Audio'}${m.duration ? ` ${Math.floor(m.duration / 60)}:${pad(m.duration % 60)}` : ''}`
          : (m.title || m.name || KIND_LABEL[m.kind]))),
      badge, h('span', { class: 'wa-tile-cap' }, h('span', null, m.chat_name), h('span', { class: 'faint' }, `${fmtShort(m.ts)} · ${m.from_me ? 'sent' : 'received'} · ${size(m.size)}`))),
    opts.onPick ? h('input', { type: 'checkbox', class: 'wa-tile-pick', checked: !!opts.picked, 'aria-label': 'Select', title: 'Select (Ctrl+click the tile)', onchange: e => { opts.onPick(e.target.checked); tile.classList.toggle('picked', e.target.checked); } }) : null,
    ctl ? h('div', { class: 'wa-tile-dl' }, ctl) : null,
    src && onView ? h('button', { class: 'btn small wa-tile-view', title: 'View large (Space; ← → to move)', onclick: onView }, 'View') : null);
  return tile;
}

// ------------------------------------------------------------------ contacts and groups
async function waContacts(body) {
  const r = await api.get('/api/case/wa/contacts');
  WA.contacts = r.items;
  const picked = new Set();
  const withMe = h('input', { type: 'checkbox', checked: true });
  const chosen = () => [...picked, ...(withMe.checked && WA.sum.owner ? [WA.sum.owner] : [])];
  const cmp = h('button', { class: 'btn small primary', disabled: true, onclick: () => go('/wa/compare?j=' + chosen().map(enc).join(',')) }, 'Compare selected');
  const sync = () => { const n = chosen().length; cmp.disabled = n < 2; cmp.textContent = picked.size ? `Compare ${n} people` : 'Compare selected'; };
  withMe.onchange = sync;
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Search names and numbers', 'aria-label': 'Search contacts' });
  const show = h('select', { class: 'input', style: 'width:auto', 'aria-label': 'Which contacts' },
    [['', 'Everyone'], ['direct', 'With a direct chat'], ['groups', 'Only in groups'], ['blocked', 'Blocked']].map(([v, l]) => h('option', { value: v }, l)));
  const out = h('div', { class: 'wa-contacts-t' });
  const cols = [
    { key: 'pick', label: '', sortable: false, cell: c => h('input', { type: 'checkbox', checked: picked.has(c.jid), 'aria-label': `Select ${c.name} to compare`,
      onchange: e => { e.target.checked ? picked.add(c.jid) : picked.delete(c.jid); sync(); } }) },
    { key: 'name', label: 'Contact', cell: c => h('div', { class: 'row', style: 'gap:10px;flex-wrap:nowrap' }, waAvatar(c, 'sm'), h('div', { style: 'min-width:0' },
      h('div', { style: 'font-weight:600' }, c.name, c.blocked ? h('span', { class: 'badge bad', style: 'margin-left:6px' }, 'blocked') : null),
      c.name !== c.number ? h('div', { class: 'mono faint nowrap' }, c.number) : null)) },
    { key: 'names', label: 'Names in the evidence', sort: c => c.address_book || c.wa_name || c.push_name || '', cell: c => h('div', null,
      c.address_book ? h('div', null, h('span', { class: 'faint' }, 'Address book: '), c.address_book) : null,
      c.wa_name ? h('div', null, h('span', { class: 'faint' }, 'WhatsApp: '), c.wa_name) : null,
      c.push_name ? h('div', null, h('span', { class: 'faint' }, 'Push name: '), c.push_name) : null,
      !c.address_book && !c.wa_name && !c.push_name ? h('span', { class: 'faint' }, 'number only') : null) },
    { key: 'sent', label: 'Sent to them', num: true },
    { key: 'received', label: 'From them', num: true },
    { key: 'group_messages', label: 'In groups', num: true },
    { key: 'groups', label: 'Groups they are in', sort: c => c.groups.length, cell: c => c.groups.length ? c.groups.join(', ') : h('span', { class: 'faint' }, '—') },
    { key: 'last', label: 'First and last message', date: true, cell: c => h('div', { class: 'faint', style: 'min-width:120px' }, c.first ? fmtFull(c.first) : '—', c.last ? h('div', null, fmtFull(c.last)) : null) },
    { key: 'rep', label: '', sortable: false, cell: c => h('span', { class: 'wa-rowacts' },
      h('button', { class: 'btn small ghost', title: 'Everything about this person (WAInsight: contact detail)', onclick: () => go('/wa/person?j=' + enc(c.jid)) }, 'Profile'),
      h('button', { class: 'btn small ghost', onclick: () => waReportDialog({ jid: c.jid, name: c.name }) }, 'Report'),
      c.chat ? h('button', { class: 'btn small ghost', title: 'Export the direct chat (report page, chat pages, Excel) through the Export centre', onclick: () => waExportChats([c.jid], c.name) }, 'Export') : null) },
  ];
  const menu = (e, c) => waMenu(e, [
    c.chat ? { label: 'Open the direct chat', run: () => waGoChat(c.chat) } : null,
    { label: 'Profile', run: () => go('/wa/person?j=' + enc(c.jid)) },
    { label: 'Copy name', run: () => waCopyText(c.name) },
    { label: 'Copy number', disabled: !c.number, run: () => waCopyText(c.number || '') },
    { label: 'Copy JID', run: () => waCopyText(c.jid, 'JID copied') },
    c.avatar ? { label: 'View profile picture', run: () => waLightbox([{ src: `/api/raw/${c.avatar}`, title: c.name, save: `/api/raw/${c.avatar}?download=1` }], 0) } : null,
    '-', { label: 'Report', run: () => waReportDialog({ jid: c.jid, name: c.name }) },
    { label: 'Export their chat', disabled: !c.chat, run: () => waExportChats([c.jid], c.name) }]);
  const draw = () => {
    const q = qi.value.trim().toLowerCase(), qd = q.replace(/\s/g, '');
    const rows = r.items.filter(c => (!q || [c.name, c.address_book, c.wa_name, c.push_name].some(x => (x || '').toLowerCase().includes(q)) || (c.number || '').replace(/\s/g, '').includes(qd) || c.jid.includes(qd))
      && (!show.value || (show.value === 'direct' ? c.chat : show.value === 'groups' ? !c.chat && c.groups.length : c.blocked)));
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${rows.length.toLocaleString()} of ${r.items.length.toLocaleString()} contacts. Click a row with a direct chat to open it; click a header to sort; right-click a row for its profile, report and export.`),
      waTable(cols, rows, { sortKey: 'sent', onRow: c => { if (c.chat) waGoChat(c.chat); else go('/wa/person?j=' + enc(c.jid)); }, rowClass: c => c.chat ? '' : 'nochat', empty: 'No contacts match.', onMenu: menu }));
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 120); });
  show.onchange = draw;
  const page = h('div', { class: 'page wa-page' }, waPageHead('Contacts', 'Everyone this WhatsApp account talked to, directly or in a group, with every name the evidence gives them. The address-book name comes from the phone’s Contacts; the push name is what the other person set for themselves.',
    waCsvBtn('contacts', {})),
    h('div', { class: 'wa-toolbar' }, qi, show, cmp, h('label', { class: 'wx-opt' }, withMe, ' Include this phone’s owner'),
      h('span', { class: 'faint' }, 'Tick two or more people to compare their groups, chats, mentions, calls and identical files.')), out);
  body.append(page);
  draw(); sync();
}

async function waGroups(body, params) {
  const [r, ev] = await Promise.all([api.get('/api/case/wa/groups'), api.get('/api/case/wa/events').catch(() => ({ items: [], member_changes: [] }))]);
  const page = h('div', { class: 'page wa-page' }, waPageHead('Groups', 'Who created each group, who runs it, and how much each member wrote. Admin flags and membership are as stored when the backup was made.',
    h('a', { class: 'btn small', href: '#/wa/events' }, 'System events')));
  if (!r.items.length) page.append(h('div', { class: 'empty' }, 'No groups in this database.'));
  for (const g of r.items) {
    page.append(h('section', { class: 'panel wa-group', id: 'wa-g' + g.id },
      g.my_roles && g.my_roles.length ? h('div', { class: 'wa-role', title: 'From ZWAGROUPINFO creator/owner and this phone’s ZWAGROUPMEMBER row' },
        'This phone in the group: ', h('strong', null, g.my_roles.join(', '))) : null,
      h('div', { class: 'row', style: 'gap:14px;align-items:flex-start' }, waAvatar({ ...g, kind: 'group', name: g.subject }),
        h('div', { style: 'flex:1;min-width:0' }, h('h3', { style: 'margin:0;overflow-wrap:anywhere' }, g.subject, g.archived ? h('span', { class: 'badge dim', style: 'margin-left:8px' }, 'archived') : null),
          h('div', { class: 'mono faint' }, g.jid),
          h('dl', { class: 'kv wa-gkv' },
            h('dt', null, 'Created'), h('dd', null, g.created ? fmtFull(g.created) : '—', g.creator ? ` by ${g.creator}` : ''),
            g.subject_by ? [h('dt', null, 'Subject set'), h('dd', null, `${g.subject_by}${g.subject_ts ? ', ' + fmtFull(g.subject_ts) : ''}`)] : null,
            h('dt', null, 'Messages'), h('dd', null, `${g.messages.toLocaleString()} (${g.mine.toLocaleString()} sent from this phone)`),
            h('dt', null, 'Active'), h('dd', null, g.first ? `${fmtFull(g.first)} to ${fmtFull(g.last)}` : '—'),
            g.former ? [h('dt', null, 'Former members'), h('dd', null, `${g.former} (ZWAGROUPMEMBER.ZISACTIVE = 0)`)] : null)),
        h('div', { class: 'row', style: 'gap:6px' }, h('button', { class: 'btn small', onclick: () => waGoChat(g.id) }, wicon('chat'), 'Open chat'),
          h('a', { class: 'btn small ghost', href: `#/wa/events?chat=${g.id}`, title: 'Subject changes, joins, leaves and other events of this group' }, 'Events'),
          h('button', { class: 'btn small ghost', onclick: () => waReportDialog({ chat: g.id, name: g.subject }) }, 'Report'),
          h('button', { class: 'btn small ghost', title: 'The group chat with its participants (report page, chat pages, Excel) through the Export centre', onclick: () => waExportChats([g.jid], g.subject) }, 'Export'))),
      h('div', { class: 'tablewrap' }, h('table', { class: 'table', style: 'margin-top:10px' }, h('thead', null, h('tr', null, h('th', null, `Members (${g.members.length})`), h('th', null, 'Role'), h('th', { class: 'num' }, 'Messages'), h('th', { class: 'num' }, 'Media'))),
        h('tbody', null, g.members.map(m => h('tr', null,
          h('td', null, h('span', { class: 'wa-dot', style: `background:${m.color}` }), m.name, ' ', h('span', { class: 'mono faint' }, m.me ? '(this phone)' : (m.name !== m.number ? m.number : ''))),
          h('td', null, m.admin ? h('span', { class: 'badge warn' }, 'admin') : 'member', m.active === false ? h('span', { class: 'badge dim', style: 'margin-left:6px' }, 'left') : null),
          h('td', { class: 'num' }, m.messages), h('td', { class: 'num' }, m.media || 0))))))));
  }
  if (ev.items.length) page.append(h('section', { class: 'panel wa-group' }, h('h3', { style: 'margin:0 0 4px' }, 'Group event codes in this database'),
    h('p', { class: 'faint', style: 'margin:0 0 8px' }, 'WhatsApp on iPhone keeps no table of what each ZGROUPEVENTTYPE code means, so Orchard shows each code with how often it occurs and an example. Open the example to read what happened.'),
    waTable([{ key: 'code', label: 'Code', num: true }, { key: 'n', label: 'Rows', num: true }, { key: 'chat_name', label: 'Example in' },
      { key: 'ts', label: 'Example time', date: true, cell: x => fmtFull(x.ts) }, { key: 'text', label: 'ZTEXT of the example', cell: x => x.text == null ? h('span', { class: 'faint' }, 'empty') : x.text }],
    ev.items, { sortKey: 'n', onRow: x => waGoChat(x.chat, x.example_pk) })));
  if (ev.member_changes.length) page.append(h('section', { class: 'panel wa-group' }, h('h3', { style: 'margin:0 0 4px' }, 'Membership changes'),
    h('p', { class: 'faint', style: 'margin:0 0 8px' }, 'From ZWAGROUPMEMBERSCHANGE. The change type is shown as stored; its meaning is not published.'),
    waTable([{ key: 'ts', label: 'When', date: true, cell: x => fmtFull(x.ts) }, { key: 'group_name', label: 'Group' }, { key: 'type', label: 'Change type', num: true },
      { key: 'members', label: 'Members', sort: x => x.members.length, cell: x => x.members.map(m => m.name).join(', ') }], ev.member_changes, { sortKey: 'ts' })));
  body.append(page);
  const want = params && params.get('g');
  if (want) { const el = document.getElementById('wa-g' + want); if (el) { el.scrollIntoView({ block: 'start' }); el.classList.add('hit'); } }
}

async function waListing(body, which) {
  const r = await api.get(`/api/case/wa/list/${which}`);
  const deleted = which === 'deleted';
  const qi = h('input', { class: 'input', type: 'search', placeholder: deleted ? 'Search chats and senders' : 'Search text, chats and senders', 'aria-label': 'Search' });
  const dir = h('select', { class: 'input', style: 'width:auto', 'aria-label': 'Direction' }, [['', 'Sent and received'], ['out', 'Sent from this phone'], ['in', 'Received']].map(([v, l]) => h('option', { value: v }, l)));
  const out = h('div');
  const draw = () => {
    const q = qi.value.trim().toLowerCase();
    const rows = r.items.filter(m => (!dir.value || (dir.value === 'out') === m.from_me)
      && (!q || [m.chat_name, m.sender && m.sender.name, m.text, m.media && m.media.title].some(x => (x || '').toLowerCase().includes(q))));
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${rows.length.toLocaleString()} of ${r.items.length.toLocaleString()}`),
      waTable([
        { key: 'ts', label: 'When', date: true, cell: m => h('span', { class: 'nowrap' }, fmtFull(m.ts)) },
        { key: 'chat_name', label: 'Chat' },
        { key: 'who', label: deleted ? 'Deleted by' : 'Sender', sort: m => m.from_me ? 'You' : m.sender.name, cell: m => m.from_me ? 'You' : m.sender.name },
        { key: 'text', label: deleted ? 'What is left' : 'Message', sort: m => m.text || '', cell: m => deleted ? h('em', { class: 'muted' }, m.from_me ? 'You deleted this message' : 'This message was deleted')
          : h('span', { style: 'overflow-wrap:anywhere' }, m.text || (m.media && (m.media.title || m.media.name)) || KIND_LABEL[m.kind] || '') },
        { key: 'pk', label: 'Row', num: true, cell: m => h('span', { class: 'mono faint' }, '#' + m.pk) },
      ], rows, { sortKey: 'ts', onRow: m => waGoChat(m.chat, m.pk), empty: 'Nothing here.',
        onMenu: (e, m) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(m.chat, m.pk) },
          { label: 'Copy with time and sender', run: () => waCopyText(`[${fmtFull(m.ts)}] ${m.from_me ? 'You' : m.sender.name}: ${deleted ? '(deleted)' : m.text || ''}`) },
          m.sender && m.sender.jid ? { label: m.from_me ? 'Your page' : 'Sender’s page', run: () => go('/wa/person?j=' + enc(m.sender.jid)) } : null,
          { label: 'Copy message IDs', run: () => waCopyText(`ZWAMESSAGE.Z_PK ${m.pk}${m.stanza ? '\nZSTANZAID ' + m.stanza : ''}`, 'IDs copied') },
          m.msg_id && !m.bookmarked ? { label: 'Bookmark for the report', run: async () => { try { await api.post('/api/case/bookmarks', { kind: 'message', ref: m.msg_id }); m.bookmarked = true; toast('Bookmarked for the report'); refreshStatus(); } catch (err) { toast(err.message, true); } } } : null]) }));
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 120); });
  dir.onchange = draw;
  body.append(h('div', { class: 'page wa-page' }, waPageHead(deleted ? 'Deleted messages' : 'Starred messages', deleted
    ? 'Messages deleted for everyone. WhatsApp keeps the row and its time but not the content; who deleted it and when it was sent are still evidence.'
    : 'Messages the phone’s user starred. Starring is a deliberate act and worth noting.', waCsvBtn(which, {}),
    deleted ? null : h('a', { class: 'btn small', href: '#/wa/tagged', title: 'Messages bookmarked in this case for the report' }, 'Bookmarked in this case')), h('div', { class: 'wa-toolbar' }, qi, dir), out));
  draw();
}

function waMsgList(items, deleted) {
  if (!items.length) return h('div', { class: 'empty' }, 'Nothing here.');
  return h('div', { class: 'panel wa-mlist' }, items.map(m => h('button', { class: 'wa-hit', onclick: () => waGoChat(m.chat, m.pk) },
    h('div', { class: 'row', style: 'justify-content:space-between;gap:10px' }, h('strong', null, m.chat_name), h('span', { class: 'faint' }, fmtFull(m.ts))),
    h('div', null, h('span', { class: 'faint' }, m.from_me ? 'You: ' : `${m.sender.name}: `),
      deleted ? h('em', { class: 'muted' }, m.from_me ? 'You deleted this message' : 'This message was deleted')
        : (m.text || (m.media && (m.media.title || m.media.name)) || KIND_LABEL[m.kind])),
    h('div', { class: 'mono faint' }, `#${m.pk}`))));
}

async function waSearch(body, q, params) {
  WA.lastQ = q;
  params = params || new URLSearchParams();
  const filt = {};
  for (const k of ['chat', 'sender', 'since', 'until', 'kind', 'direction']) if (params.get(k)) filt[k] = params.get(k);
  const filtered = Object.keys(filt).length > 0;
  const page = h('div', { class: 'page wa-page' }, h('h2', { style: 'margin:0 0 12px' }, q ? `Search: ${q}` : 'Filter messages'));
  body.append(page);
  if (WA.sum.available) page.append(await waFilterBar(q, filt));
  if (filtered) {
    const r = await api.get('/api/case/wa/search?' + new URLSearchParams({ q, ...filt }));
    page.append(h('p', { class: 'muted' }, `${r.items.length.toLocaleString()}${r.more ? '+' : ''} message${r.items.length === 1 ? '' : 's'}`, r.more ? ' (the newest are shown; narrow the filters to see the rest)' : ''));
    if (r.items.length) page.append(h('div', { class: 'panel wa-mlist' }, r.items.map(x => h('button', { class: 'wa-hit', onclick: () => waGoChat(x.chat, x.pk) },
      h('div', { class: 'row', style: 'justify-content:space-between;gap:10px' }, h('strong', null, x.chat_name || 'Unknown chat'), h('span', { class: 'faint' }, fmtFull(x.ts))),
      h('div', null, h('span', { class: 'faint' }, x.direction === 'out' ? 'You: ' : `${x.sender || ''}: `), x.snip ? waSnippet(x.snip) : h('em', { class: 'muted' }, KIND_LABEL[x.kind] || x.kind))))));
    return;
  }
  if (!q) return;
  if (looksLikeHash(q)) {
    const hr = await waHashSection(page, q);
    if (hr) return;  // a hash: the file and message matches are the answer
  }
  if (WA.sum.available) {
    const r = await api.get('/api/case/wa/search?q=' + enc(q));
    page.append(h('h3', { class: 'wa-h' }, 'Messages'));
    if (!r.items.length) page.append(h('p', { class: 'muted' }, 'No WhatsApp messages match.'));
    else page.append(h('p', { class: 'muted' }, `${r.items.length} message${r.items.length > 1 ? 's' : ''}`),
      h('div', { class: 'panel wa-mlist' }, r.items.map(x => h('button', { class: 'wa-hit', onclick: () => waGoChat(x.chat, x.pk) },
        h('div', { class: 'row', style: 'justify-content:space-between;gap:10px' }, h('strong', null, x.chat_name || 'Unknown chat'), h('span', { class: 'faint' }, fmtFull(x.ts))),
        h('div', null, x.direction === 'out' ? h('span', { class: 'faint' }, 'You: ') : null, waSnippet(x.snip))))));
  }
  const deep = h('section', { style: 'margin-top:22px' }, h('h3', { class: 'wa-h' }, 'Every WhatsApp file'),
    h('p', { class: 'muted' }, spinner(), ' Searching file names, every table of every WhatsApp database, settings files and text files…'));
  page.append(deep);
  let d;
  try { d = await api.get('/api/case/wa/deepsearch?q=' + enc(q)); } catch (e) { deep.lastChild.replaceWith(h('p', { class: 'err' }, e.message)); return; }
  const sc = d.searched || {};
  const scope = `Searched ${sc.files || 0} files: ${sc.databases || 0} databases (${sc.tables || 0} tables), ${sc.settings || 0} settings files, ${sc.text || 0} text files`;
  if (d.reason) { deep.lastChild.replaceWith(h('p', { class: 'muted' }, d.reason)); return; }
  deep.lastChild.replaceWith(h('p', { class: 'muted' }, d.items.length ? `${d.items.length}${d.complete ? '' : '+'} matches. ${scope}.` : `No matches. ${scope}.`,
    d.complete ? '' : ' Showing the first matches; narrow the search to see the rest.'));
  const groups = new Map();
  for (const x of d.items) { if (!groups.has(x.file_id)) groups.set(x.file_id, []); groups.get(x.file_id).push(x); }
  for (const [fid, hits] of groups) {
    const f = hits[0];
    deep.append(h('div', { class: 'panel wa-mlist', style: 'margin-top:10px' },
      h('div', { class: 'wa-deep-file' }, h('strong', null, f.path.split('/').pop()), h('span', { class: 'faint mono' }, ` ${f.app} · ${f.path}`),
        h('span', { class: 'faint' }, ` · ${hits.length} match${hits.length > 1 ? 'es' : ''}`)),
      hits.map(x => h('button', { class: 'wa-hit', onclick: () => go(`/wa/files?f=${fid}` + (x.table ? `&t=${enc(x.table)}` : '') + (x.row != null ? `&r=${x.row}` : '')) },
        h('div', { class: 'faint mono', style: 'font-size:12px' }, x.where), h('div', null, waMark(x.snip, q))))));
  }
}

function waMark(text, q) {
  const i = (text || '').toLowerCase().indexOf(q.toLowerCase());
  if (i < 0) return text || '';
  return [text.slice(0, i), h('mark', null, text.slice(i, i + q.length)), text.slice(i + q.length)];
}

// ------------------------------------------------------------------ files
async function waFiles(body, params) {
  const cat = params.get('cat') || '', app = params.get('app') || '', unref = params.get('unref') === '1';
  const fsel = params.get('f');
  const qs = () => `cat=${enc(cat)}&app=${enc(app)}${unref ? '&unreferenced=1' : ''}`;
  const nav = h('nav', { class: 'dlist', 'aria-label': 'Kinds of WhatsApp file' });
  const list = h('div', { class: 'flist' });
  const prev = h('aside', { class: 'fpreview', 'aria-label': 'File preview' }, h('div', { class: 'ins-pad' },
    h('p', { class: 'muted' }, 'Select a file to open it. Databases open table by table, settings files as readable trees, photos and videos as themselves.')));
  body.append(h('div', { class: 'files wa-files' }, nav, list, prev));
  list.append(h('div', { class: 'ins-pad' }, spinner()));
  const find = h('input', { class: 'input', type: 'search', placeholder: 'Filter by name or path', value: params.get('q') || '',
    style: 'margin:12px 14px 4px;width:calc(100% - 28px)', 'aria-label': 'Filter WhatsApp files by name or path' });
  let r = await api.get(`/api/case/wa/files?${qs()}&q=${enc(find.value)}`);
  const link = (o) => {
    const p = new URLSearchParams({ cat, app, unref: unref ? '1' : '', q: find.value.trim(), ...o });
    for (const [k, v] of [...p]) if (!v) p.delete(k);
    return '/wa/files' + (p.toString() ? '?' + p : '');
  };
  const btn = (label, n, on, to, cls) => h('button', { class: 'dom' + (cls ? ' ' + cls : ''), 'aria-current': on ? 'true' : 'false', onclick: () => go(to) },
    h('span', { class: 'dn' }, label), h('span', { class: 'dc' }, n.toLocaleString()));
  const drawNav = () => {
    nav.replaceChildren(find);
    const apps = Object.entries(r.apps || {});
    if (apps.length > 1) {
      nav.append(h('div', { class: 'dgroup' }, 'App'), btn('Both apps', r.total, !app, link({ app: '' })));
      for (const [a, n] of apps) nav.append(btn(a, n, app === a, link({ app: a })));
    }
    nav.append(h('div', { class: 'dgroup' }, 'Kind'), btn('All WhatsApp files', r.total, !cat && !unref, link({ cat: '', unref: '' })));
    for (const c of r.cats) nav.append(btn(c.label, c.files, cat === c.id && !unref, link({ cat: c.id, unref: '' })));
    if (r.unreferenced != null) {
      nav.append(h('div', { class: 'dgroup' }, 'Checks'),
        btn('Media without a message', r.unreferenced, unref, link({ unref: '1', cat: '' }), r.unreferenced ? 'warnish' : ''));
    }
    if (find.value.trim()) nav.append(h('p', { class: 'faint', style: 'margin:8px 14px;font-size:12px' }, 'Counts are for files matching the filter.'));
  };
  drawNav();
  const acct = h('div');
  const render = () => {
    const title = unref ? 'Chat media no message points to' : (r.cats.find(c => c.id === cat) || {}).label || 'All WhatsApp files';
    const rows = r.items.map(f => h('tr', { class: 'clickable', dataset: { fid: f.file_id }, onclick: () => { history.replaceState(null, '', '#' + link({ f: f.file_id })); preview(f.file_id, prev, list); } },
      h('td', null, h('div', { class: 'wa-fname' }, svg(ICON.file, 'icon-file'), f.name || f.path.split('/').pop(),
        f.parsed ? h('span', { class: 'badge ok', title: 'Orchard parsed this file into the case' }, 'parsed') : null,
        f.unreferenced ? h('span', { class: 'badge warn', title: 'No message in the chat database points to this file' }, 'no message') : null),
        h('div', { class: 'faint mono wa-fpath' }, `${f.domain.replace(/^AppDomain(Group|Plugin)?-/, '')} / ${f.path}`)),
      h('td', { class: 'muted' }, f.cat_label), h('td', { class: 'num' }, size(f.size))));
    list.replaceChildren(acct,
      h('div', { class: 'crumbs' }, h('span', null, `${title} · ${r.matched.toLocaleString()} file${r.matched === 1 ? '' : 's'}`),
        unref ? h('span', { class: 'faint' }, ' · photos, videos, audio and documents in WhatsApp’s chat media folder that no row of ZWAMEDIAITEM names. They can belong to deleted messages or chats.') : null),
      r.items.length ? h('table', { class: 'table' }, h('thead', null, h('tr', null, h('th', null, 'Name'), h('th', null, 'Kind'), h('th', { class: 'num' }, 'Size'))),
        h('tbody', null, rows)) : h('p', { class: 'empty' }, 'No files match.'),
      r.items.length < r.matched ? h('div', { style: 'padding:10px 14px' }, h('button', { class: 'btn small', onclick: async () => {
        const more = await api.get(`/api/case/wa/files?${qs()}&q=${enc(find.value)}&offset=${r.items.length}`);
        r.items = r.items.concat(more.items); render();
      } }, `Show more (${(r.matched - r.items.length).toLocaleString()} left)`)) : '');
  };
  render();
  let t, tok = 0;
  find.addEventListener('input', () => { clearTimeout(t); t = setTimeout(async () => {
    const my = ++tok;
    let nr; try { nr = await api.get(`/api/case/wa/files?${qs()}&q=${enc(find.value)}`); } catch (e) { toast(e.message, true); return; }
    if (my !== tok) return;
    r = nr; history.replaceState(null, '', '#' + link({})); render(); drawNav();
  }, 200); });
  if (fsel) preview(fsel, prev, list, { table: params.get('t'), row: params.get('r') != null ? Number(params.get('r')) : null });
  api.get('/api/case/wa/account').then(a => {
    if (!a.items.length) return;
    const byVal = new Map();
    for (const x of a.items) { if (!byVal.has(x.value)) byVal.set(x.value, []); byVal.get(x.value).push(x); }
    acct.replaceChildren(h('div', { class: 'wa-acct' }, h('h3', null, 'This account in WhatsApp’s settings'),
      [...byVal].slice(0, 6).map(([v, xs]) => h('div', { class: 'wa-acct-row' }, h('div', { class: 'mono' }, v),
        h('div', { class: 'faint' }, xs.map(x => `${x.key} in ${x.path.split('/').pop()}`).join('; '))))));
  }).catch(() => {});
}

// ------------------------------------------------------------------ calls
/* Published readings of ZWACDCALLEVENT.ZOUTCOME: iLEAPP whatsApp.py (0 ended, 1 missed, 4 rejected) and
   WhatsApp-Chat-Exporter (0 completed, 1 and 4 not answered, 2 failed). Shown beside the raw code. */
const WA_OUTCOME = { 0: 'ended / completed', 1: 'missed', 2: 'failed', 4: 'rejected / not answered' };
async function waCalls(body) {
  const page = h('div', { class: 'page wa-page' }, waPageHead('WhatsApp calls', 'From the iPhone’s own call history, where WhatsApp records calls through CallKit, and from WhatsApp’s own call log. The two overlap; each row names its source.',
    waCsvBtn('calls', {}), h('button', { class: 'btn small', title: 'Every call in the case (WhatsApp and phone) as a report page, CSV and Excel, through the Export centre',
      onclick: () => waExportCentre({ scopes: ['calls'], formats: ['html', 'csv', 'xlsx'], name: 'calls' }, 'Export calls') }, svg(ICON.down), 'Export HTML')));
  body.append(page);
  const r = await api.get('/api/case/wa/calls');
  if (!WA.chats && WA.sum.available) { try { WA.chats = (await api.get('/api/case/wa/chats')).items; } catch { WA.chats = []; } }
  if (!r.sources.length) page.append(h('p', { class: 'muted' }, 'Neither call source is in this backup. Apple includes the iPhone’s call history only in encrypted backups.'));
  else page.append(h('p', { class: 'faint', style: 'margin:0 0 8px' }, r.sources.map(s => s.error ? `${s.label}: could not be read (${s.error})` : `${s.label}: ${s.calls.toLocaleString()}`).join(' · ')));
  if (!r.items.length) return page.append(h('div', { class: 'empty' }, 'No WhatsApp calls found.'));
  const code = x => { const m = /code (\d+)/.exec(x.outcome || ''); return m ? Number(m[1]) : null; };
  const missed = x => x.outcome === 'not answered' || [1, 4].includes(code(x));
  const tests = {
    all: () => true, in: x => x.direction === 'in', out: x => x.direction === 'out', voice: x => x.video === false, video: x => x.video === true,
    group: x => !!x.group || (x.participants || []).length > 1, missed, wa: x => x.source === 'WhatsApp call log', ios: x => x.source === 'iOS call history',
  };
  const labels = [['all', 'All'], ['in', 'Incoming'], ['out', 'Outgoing'], ['voice', 'Voice'], ['video', 'Video'], ['group', 'Group'], ['missed', 'Not answered'], ['wa', 'WhatsApp call log'], ['ios', 'iOS call history']];
  let on = 'all';
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Search names and numbers', 'aria-label': 'Search calls' });
  const dFrom = h('input', { type: 'date', class: 'input', style: 'width:auto', 'aria-label': 'Calls from this day', onchange: () => draw() });
  const dTo = h('input', { type: 'date', class: 'input', style: 'width:auto', 'aria-label': 'Calls up to this day', onchange: () => draw() });
  const inDates = x => (!dFrom.value || (x.ts || 0) >= waDayTs(dFrom.value)) && (!dTo.value || (x.ts || 0) < waDayTs(dTo.value, true));
  const chips = h('div', { class: 'chips' });
  const out = h('div');
  const chatFor = x => { const j = x.group || x.who; return j && WA.chats ? WA.chats.find(c => c.jid === j || (c.number && x.who && c.number.replace(/\D/g, '') === String(x.who).replace(/\D/g, ''))) : null; };
  const durTxt = s => s == null ? '—' : s < 60 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
  const draw = () => {
    chips.replaceChildren(...labels.map(([id, l]) => { const n = r.items.filter(inDates).filter(tests[id]).length; return n || id === 'all' ? h('button', { class: 'chip', 'aria-pressed': String(on === id), onclick: () => { on = id; draw(); } }, l, h('span', { class: 'faint' }, ' ' + n.toLocaleString())) : ''; }));
    const q = qi.value.trim().toLowerCase(), qd = q.replace(/\D/g, '');
    const rows = r.items.filter(inDates).filter(tests[on]).filter(x => !q || (x.name || '').toLowerCase().includes(q) || (qd && String(x.who || '').replace(/\D/g, '').includes(qd))
      || (x.participants || []).some(p => (p.name || '').toLowerCase().includes(q) || (qd && String(p.jid || '').includes(qd))));
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${rows.length.toLocaleString()} of ${r.items.length.toLocaleString()} calls`),
      waTable([
        { key: 'ts', label: 'When', date: true, cell: x => fmtFull(x.ts) },
        { key: 'name', label: 'With', sort: x => x.name || x.who || '', cell: x => h('div', null,
          x.group ? [h('div', null, 'Group call'), h('div', { class: 'faint mono' }, x.group)] : null,
          (x.participants || []).length > 1 ? x.participants.map(p => h('div', { class: 'faint' }, `${p.name || ''} ${p.jid || ''}`)) :
            [h('div', null, x.name || '—'), h('div', { class: 'faint mono wa-jidw' }, x.who || '')]) },
        { key: 'direction', label: 'Direction', cell: x => x.direction === 'in' ? 'Incoming' : x.direction === 'out' ? 'Outgoing' : x.direction === 'missed' ? 'Missed' : '—' },
        { key: 'duration', label: 'Duration', num: true, cell: x => durTxt(x.duration) },
        { key: 'video', label: 'Type', cell: x => x.video == null ? '—' : x.video ? 'Video' : 'Voice' },
        { key: 'outcome', label: 'Outcome', cell: x => { const c = code(x); return c != null ? h('span', { title: 'Raw ZOUTCOME code; meanings as published by iLEAPP and WhatsApp-Chat-Exporter' }, `code ${c}`, WA_OUTCOME[c] ? h('div', { class: 'faint' }, `commonly read as ${WA_OUTCOME[c]}`) : null) : (x.outcome || '—'); } },
        { key: 'source', label: 'Source', cell: x => h('div', { class: 'faint' }, x.source, h('div', { class: 'mono', style: 'font-size:11.5px' }, `${x.table || ''}${x.row != null ? ' · row ' + x.row : ''}`)) },
        { key: 'go', label: '', sortable: false, cell: x => { const c = chatFor(x); return c ? h('button', { class: 'btn small ghost', onclick: () => waGoChat(c.id) }, 'Open chat') : ''; } },
      ], rows, { sortKey: 'ts', empty: 'No calls match.' }));
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 120); });
  page.append(h('div', { class: 'wa-toolbar' }, qi, h('span', { class: 'faint' }, 'From'), dFrom, h('span', { class: 'faint' }, 'to'), dTo), chips, h('div', { style: 'height:10px' }), out,
    h('p', { class: 'muted', style: 'margin-top:10px' }, 'Direction comes from the iPhone’s call history and from WhatsApp’s call log where it records it. Outcome codes are shown as stored, with the meaning other published tools give them.'));
  draw();
}

// ------------------------------------------------------------------ jobs
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function waJob(id, onTick) {
  for (;;) {
    const j = await api.get(`/api/jobs/${id}`);
    if (onTick) onTick(j);
    if (j.status !== 'running') return j;
    await sleep(300);
  }
}
function waBar(frac) {
  const fill = h('div', { class: 'wx-fill' });
  const bar = h('div', { class: 'wx-bar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100' }, fill);
  bar.set = f => { fill.style.width = `${Math.round(f * 1000) / 10}%`; bar.setAttribute('aria-valuenow', String(Math.round(f * 100))); };
  bar.set(frac || 0);
  return bar;
}

// ------------------------------------------------------------------ export dialog
function waSafeName(s) { return String(s || '').replace(/[\\/:*?"<>|\x00-\x1f]+/g, '_').replace(/\s+/g, ' ').trim().slice(0, 80) || 'chat'; }

async function waExportDialog(preselect) {
  if (!WA.chats) WA.chats = (await api.get('/api/case/wa/chats')).items;
  const ov = $('#overlay');
  const chats = WA.chats;
  const sel = new Set(preselect != null && chats.some(c => c.id === preselect) ? [preselect] : []);
  let filter = 'all';
  const find = h('input', { class: 'input', type: 'search', placeholder: 'Find a chat by name or number', 'aria-label': 'Find a chat' });
  const allBox = h('input', { type: 'checkbox', 'aria-label': 'Select every chat shown' });
  const list = h('div', { class: 'wx-list', role: 'group', 'aria-label': 'Chats to export' });
  const count = h('span', { class: 'muted' });
  const media = h('input', { type: 'checkbox', checked: true });
  const onlyMode = h('select', { class: 'input', 'aria-label': 'Which messages', style: 'width:auto' },
    h('option', { value: '' }, 'All messages'), h('option', { value: 'bookmarked' }, 'Bookmarked messages only'), h('option', { value: 'around' }, 'Bookmarked, with days around them'));
  const days = h('input', { class: 'input', type: 'number', min: '1', max: '3650', value: '1', style: 'width:72px', 'aria-label': 'Days around each bookmarked message', hidden: true });
  const daysLabel = h('span', { class: 'faint', hidden: true }, ' days');
  onlyMode.onchange = () => { days.hidden = daysLabel.hidden = onlyMode.value !== 'around'; };
  const daysErr = h('span', { class: 'wa-ferr', role: 'alert' });
  const checkDays = () => {
    const v = Number(days.value), bad = onlyMode.value === 'around' && !(Number.isInteger(v) && v >= 1 && v <= 3650);
    daysErr.textContent = bad ? 'Days around must be a whole number from 1 to 3650.' : ''; daysErr.className = bad ? 'wa-ferr err' : 'wa-ferr';
    if (goBtn) goBtn.disabled = bad || !sel.size;
    return !bad;
  };
  days.addEventListener('input', checkDays);
  onlyMode.addEventListener('change', checkDays);
  const goBtn = h('button', { class: 'btn primary' });
  const body = h('div', { class: 'wx-body' });
  const box = h('div', { class: 'palette wx', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Export WhatsApp chats' }, body);
  const close = () => { ov.hidden = true; ov.replaceChildren(); document.removeEventListener('keydown', onKey); window.removeEventListener('hashchange', onNav); };
  const onKey = e => { if (e.key === 'Escape' && !busy) close(); };
  const onNav = () => { if (!busy) close(); };
  window.addEventListener('hashchange', onNav);
  let busy = false;
  document.addEventListener('keydown', onKey);
  ov.onclick = e => { if (e.target === ov && !busy) close(); };
  const visible = () => {
    const q = find.value.trim().toLowerCase(), qd = q.replace(/\s/g, '');
    return chats.filter(c => (filter === 'all' || (filter === 'groups' ? c.kind === 'group' : c.kind !== 'group'))
      && (!q || (c.name || '').toLowerCase().includes(q) || (c.jid || '').includes(qd) || (c.number || '').replace(/\s/g, '').includes(qd)));
  };
  const sync = () => {
    const vis = visible(), n = vis.filter(c => sel.has(c.id)).length;
    allBox.checked = vis.length > 0 && n === vis.length; allBox.indeterminate = n > 0 && n < vis.length;
    const msgs = chats.reduce((a, c) => a + (sel.has(c.id) ? (c.count || 0) : 0), 0);
    count.textContent = `${sel.size.toLocaleString()} of ${chats.length.toLocaleString()} chats · ${msgs.toLocaleString()} message${msgs === 1 ? '' : 's'}`;
    goBtn.textContent = sel.size === chats.length ? 'Export all chats…' : sel.size === 1 ? 'Export 1 chat…' : `Export ${sel.size.toLocaleString()} chats…`;
    goBtn.disabled = !sel.size || (typeof checkDays === 'function' && onlyMode.value === 'around' && !(Number(days.value) >= 1 && Number(days.value) <= 3650 && Number.isInteger(Number(days.value))));
  };
  const draw = () => {
    const vis = visible();
    list.replaceChildren(...(vis.length ? vis.map(c => h('label', { class: 'wx-row' },
      h('input', { type: 'checkbox', checked: sel.has(c.id), onchange: e => { e.target.checked ? sel.add(c.id) : sel.delete(c.id); sync(); } }),
      waAvatar(c, 'sm'),
      h('span', { class: 'wx-name' }, h('span', null, c.name), h('span', { class: 'faint' }, c.kind === 'group' ? `Group · ${c.members || 0} members` : (c.number || c.jid || ''))),
      h('span', { class: 'faint wx-n' }, `${(c.count || 0).toLocaleString()} message${c.count === 1 ? '' : 's'}`))) : [h('p', { class: 'empty' }, 'No chats match.')]));
    sync();
  };
  allBox.onchange = () => { for (const c of visible()) allBox.checked ? sel.add(c.id) : sel.delete(c.id); draw(); };
  find.addEventListener('input', draw);
  const chips = h('div', { class: 'chips' }, [['all', 'All chats'], ['people', 'People'], ['groups', 'Groups']].map(([id, l]) =>
    h('button', { class: 'chip', 'aria-pressed': filter === id ? 'true' : 'false', onclick: e => { filter = id; for (const b of chips.children) b.setAttribute('aria-pressed', b === e.currentTarget ? 'true' : 'false'); draw(); } }, l)));
  const picker = [
    h('div', { class: 'wx-head' }, h('h2', null, 'Export WhatsApp chats'),
      h('p', { class: 'muted' }, 'One ZIP that opens offline in any browser: a page per chat, CSV files, the media, and manifest.csv with the SHA-256 of every file.')),
    h('div', { class: 'wx-tools' }, find, chips),
    h('label', { class: 'wx-row wx-all' }, allBox, h('span', { class: 'wx-name' }, h('strong', null, 'Select all'), h('span', { class: 'faint' }, 'every chat shown below'))),
    list,
    h('div', { class: 'wx-foot' },
      h('label', { class: 'wx-opt' }, media, ' Include photos, videos, voice notes and documents'),
      h('span', { class: 'wx-opt' }, onlyMode, days, daysLabel, daysErr),
      count,
      h('div', { class: 'row', style: 'gap:8px;margin-left:auto' }, h('button', { class: 'btn', onclick: close }, 'Cancel'), goBtn)),
    h('p', { class: 'faint wx-note' }, window.showSaveFilePicker ? 'You choose where to save the ZIP. A copy also stays in the case’s exports folder.'
      : 'This browser saves to its downloads folder (Chrome and Edge let you choose where). A copy also stays in the case’s exports folder.'),
  ];
  body.replaceChildren(...picker);
  ov.replaceChildren(box); ov.hidden = false;
  draw();
  find.focus();

  goBtn.onclick = async () => {
    const all = sel.size === chats.length;
    const ids = chats.filter(c => sel.has(c.id)).map(c => c.id);
    const stamp = new Date().toISOString().replace(/[-:]/g, '').slice(0, 15);
    const label = all ? 'all_chats' : ids.length === 1 ? waSafeName(chats.find(c => c.id === ids[0]).name) : `${ids.length}_chats`;
    let handle = null;
    if (window.showSaveFilePicker) { // must be asked straight after the click
      try { handle = await window.showSaveFilePicker({ suggestedName: `WhatsApp_${label}_${stamp}.zip`, types: [{ description: 'ZIP archive', accept: { 'application/zip': ['.zip'] } }] }); }
      catch (e) { if (e && e.name === 'AbortError') return; handle = null; }
    }
    busy = true;
    const bar = waBar(0), msg = h('p', { class: 'muted' }, 'Starting…');
    const cancel = h('button', { class: 'btn' }, 'Cancel export');
    body.replaceChildren(h('div', { class: 'wx-head' }, h('h2', null, all ? 'Exporting every chat' : `Exporting ${ids.length.toLocaleString()} chat${ids.length > 1 ? 's' : ''}`),
      h('p', { class: 'muted' }, handle ? `Saving to ${handle.name}` : 'Saving in the case’s exports folder')), h('div', { class: 'wx-prog' }, bar, msg, h('div', { class: 'row', style: 'justify-content:flex-end' }, cancel)));
    let job;
    try {
      const st = await api.post('/api/case/wa/export', { chats: all ? 'all' : ids, media: media.checked,
        only: onlyMode.value ? 'bookmarked' : null, days: onlyMode.value === 'around' ? Math.max(1, Math.min(3650, Math.round(Number(days.value) || 1))) : 0 });
      cancel.onclick = () => { cancel.disabled = true; cancel.textContent = 'Cancelling…'; api.post(`/api/jobs/${st.job}/cancel`, {}).catch(() => {}); };
      job = await waJob(st.job, j => { bar.set(j.progress); msg.textContent = j.message || ''; });
    } catch (e) { busy = false; body.replaceChildren(h('div', { class: 'wx-head' }, h('h2', null, 'Export failed'), h('p', { class: 'err' }, e.message)), h('div', { class: 'wx-foot' }, h('button', { class: 'btn', style: 'margin-left:auto', onclick: close }, 'Close'))); return; }
    if (job.status !== 'done') {
      busy = false;
      body.replaceChildren(h('div', { class: 'wx-head' }, h('h2', null, /cancel/i.test(job.error || '') ? 'Export cancelled' : 'Export failed'), h('p', { class: /cancel/i.test(job.error || '') ? 'muted' : 'err' }, job.error || 'Unknown error')),
        h('div', { class: 'wx-foot' }, h('button', { class: 'btn', style: 'margin-left:auto', onclick: close }, 'Close')));
      return;
    }
    const r = job.result;
    let saved = null;
    if (handle) {
      msg.textContent = `Writing ${size(r.bytes)} to ${handle.name}…`; bar.set(0);
      try {
        const resp = await fetch(r.url);
        if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
        let got = 0;
        const counter = new TransformStream({ transform(chunk, ctl) { got += chunk.byteLength; bar.set(got / (r.bytes || 1)); ctl.enqueue(chunk); } });
        await resp.body.pipeThrough(counter).pipeTo(await handle.createWritable());
        saved = handle.name;
      } catch (e) { toast(`Could not write to the chosen file (${e.message}). The ZIP is in the case’s exports folder.`, true); }
    } else {
      const a = h('a', { href: r.url, download: r.name, style: 'display:none' }); document.body.append(a); a.click(); a.remove();
      saved = r.name;
    }
    busy = false;
    body.replaceChildren(
      h('div', { class: 'wx-head' }, h('h2', null, 'Export ready'),
        h('p', null, `${r.chats.toLocaleString()} chat${r.chats > 1 ? 's' : ''}, ${r.messages.toLocaleString()} message${r.messages === 1 ? '' : 's'}, ${r.media.toLocaleString()} media file${r.media === 1 ? '' : 's'}, ${size(r.bytes)}. Took ${r.seconds} s.`)),
      h('dl', { class: 'kv wx-kv' },
        h('dt', null, 'Saved as'), h('dd', null, saved ? (handle ? saved : `${saved} (in your browser’s downloads)`) : 'Not saved outside the case'),
        h('dt', null, 'Copy in the case'), h('dd', { class: 'mono' }, `exports/${r.name}`),
        h('dt', null, 'SHA-256'), h('dd', { class: 'mono' }, r.sha256),
        h('dt', null, 'Media'), h('dd', null, r.media_included ? 'Included' : 'Not included')),
      h('p', { class: 'faint wx-note', style: 'padding-top:8px' }, 'The export and its SHA-256 are recorded in the case audit log.'),
      h('div', { class: 'wx-foot' }, h('button', { class: 'btn', onclick: () => api.post('/api/case/open-folder', { which: 'exports' }).catch(e => toast(e.message, true)) }, 'Show in folder'),
        h('button', { class: 'btn primary', style: 'margin-left:auto', onclick: close }, 'Done')));
  };
}

// ------------------------------------------------------------------ hash search
const HASH_LABEL = { md5: 'MD5', sha1: 'SHA-1', sha256: 'SHA-256' };
function looksLikeHash(q) {
  const s = String(q || '').trim().replace(/^(md5|sha-?1|sha-?256)\s*[:=]\s*/i, '').replace(/\s/g, '');
  return /^([0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64})$/i.test(s) || ([22, 27, 43].includes(s.replace(/=+$/, '').length) && /^[A-Za-z0-9+/_-]+={0,2}$/.test(s) && /[a-z]/.test(s) && /[A-Z]/.test(s));
}

async function waHashSection(container, q) {
  const sec = h('section', { class: 'wa-hash' }, h('h3', { class: 'wa-h' }, 'Files with this hash'), h('p', { class: 'muted' }, spinner(), ' Looking up the hash…'));
  container.append(sec);
  const r = await api.get('/api/case/hashsearch?q=' + enc(q));
  if (!r.is_hash) { sec.remove(); return null; }
  const body = [];
  body.push(h('p', { class: 'muted' }, `${HASH_LABEL[r.algo]} `, h('span', { class: 'mono' }, r.hex), r.base64 ? ' (converted from base64)' : ''));
  const ix = r.index || {}, wa = ix.whatsapp || {}, all = ix.all || {};
  const build = (scope, label) => h('button', { class: 'btn small', onclick: async e => {
    const btn = e.currentTarget; btn.disabled = true;
    const bar = waBar(0), m = h('span', { class: 'muted' }, 'Starting…');
    btn.replaceWith(h('div', { class: 'wx-prog' }, bar, m));
    try {
      const st = await api.post('/api/case/hashes', { scope });
      const j = await waJob(st.job, x => { bar.set(x.progress); m.textContent = x.message || ''; });
      if (j.status !== 'done') throw new Error(j.error || 'Hashing failed');
      sec.remove(); waHashSection(container, q);
    } catch (err) { m.textContent = err.message; }
  } }, label);
  if (!wa.complete) body.push(h('div', { class: 'warn-box', style: 'margin:8px 0;border-color:rgba(240,180,60,.5);background:var(--amber-soft)' },
    h('p', { style: 'margin:0 0 8px' }, `The hash index covers ${wa.hashed.toLocaleString()} of ${wa.total.toLocaleString()} WhatsApp files. Hashing reads each file once, with several threads, and writes nothing to the evidence.`),
    h('div', { class: 'row', style: 'gap:8px' }, build('whatsapp', 'Hash the WhatsApp files'), build('all', `Hash every file in the backup (${all.total.toLocaleString()})`))));
  else if (!all.complete) body.push(h('p', { class: 'faint' }, `Searched the ${wa.total.toLocaleString()} WhatsApp files. Other apps’ files (${(all.total - all.hashed).toLocaleString()}) are not hashed yet. `,
    build('all', 'Hash every file in the backup')));
  if (r.files.length) body.push(h('div', { class: 'panel wa-mlist' }, r.files.map(f => {
    const wafile = /whatsapp/i.test(f.domain);
    const parent = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : '';
    return h('button', { class: 'wa-hit', onclick: () => go(wafile ? `/wa/files?f=${f.file_id}` : `/files/${enc(f.domain)}/${enc(parent)}?f=${f.file_id}`) },
      h('div', { class: 'row', style: 'justify-content:space-between;gap:10px' }, h('strong', null, f.name || f.path.split('/').pop()), h('span', { class: 'faint' }, size(f.size))),
      h('div', { class: 'faint mono', style: 'font-size:12px' }, `${f.domain} / ${f.path}`),
      h('div', { class: 'faint mono wa-hashes' }, `MD5 ${f.md5}  SHA-1 ${f.sha1}  SHA-256 ${f.sha256}`));
  })));
  if (r.messages.length) body.push(h('h3', { class: 'wa-h', style: 'margin-top:16px' }, `WhatsApp messages with this file (${r.messages.length})`),
    h('div', { class: 'panel wa-mlist' }, r.messages.map(m => h('button', { class: 'wa-hit', onclick: () => waGoChat(m.chat, m.pk) },
      h('div', { class: 'row', style: 'justify-content:space-between;gap:10px' }, h('strong', null, m.chat_name || 'Unknown chat'), h('span', { class: 'faint' }, fmtFull(m.ts))),
      h('div', null, h('span', { class: 'faint' }, m.from_me ? 'You' : (m.sender || '')), ` · ${KIND_LABEL[m.kind] || m.kind} · `,
        h('span', { class: 'badge dim', title: m.role.startsWith('ZMEDIAKEY') ? 'The value sits in this field of the media key record WhatsApp stored for the message' : '' }, m.role),
        m.caption ? h('span', { class: 'faint' }, ` · ${m.caption}`) : null)))));
  if (r.evidence.length) body.push(h('h3', { class: 'wa-h', style: 'margin-top:16px' }, 'Backup files as stored'),
    h('p', { class: 'faint' }, 'This hash matches a file of the backup as it is stored on disk (for an encrypted backup, the encrypted file).'),
    h('div', { class: 'panel', style: 'padding:6px 10px' }, r.evidence.map(x => h('div', { class: 'mono', style: 'font-size:12.5px;padding:3px 0' }, `${x.path}  (${Number(x.size || 0).toLocaleString()} bytes)`))));
  if (!r.files.length && !r.messages.length && !r.evidence.length) body.push(h('p', { class: 'muted' }, wa.complete ? 'No file in this case has this hash.' : 'No match among the files hashed so far.'));
  sec.replaceChildren(h('h3', { class: 'wa-h' }, 'Files with this hash'), ...body);
  return r;
}


// ------------------------------------------------------------------ media from WhatsApp's server
/* waRecover (Media from WhatsApp’s server) is in wa_more.js. */


// ------------------------------------------------------------------ search filters
async function waFilterBar(q, filt) {
  if (!WA.chats) WA.chats = (await api.get('/api/case/wa/chats')).items;
  if (!WA.contacts) WA.contacts = (await api.get('/api/case/wa/contacts')).items;
  const day = ts => { if (!ts) return ''; const d = new Date(Number(ts) * 1000); return S.utc ? d.toISOString().slice(0, 10) : `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
  const toTs = (v, end) => { if (!v) return ''; const [y, m, d] = v.split('-').map(Number); const t = S.utc ? Date.UTC(y, m - 1, d + (end ? 1 : 0)) : new Date(y, m - 1, d + (end ? 1 : 0)).getTime(); return String(t / 1000); };
  const qi = h('input', { class: 'input', type: 'search', value: q, placeholder: 'Words (optional)', 'aria-label': 'Words' });
  const chat = h('select', { class: 'input', 'aria-label': 'Chat' }, h('option', { value: '' }, 'Any chat'),
    WA.chats.map(c => h('option', { value: String(c.id), selected: String(c.id) === filt.chat }, c.name)));
  const people = [{ jid: WA.sum.owner, name: 'This phone (You)' }, ...WA.contacts].filter(p => p.jid);
  const sender = h('select', { class: 'input', 'aria-label': 'Sender' }, h('option', { value: '' }, 'Anyone'),
    people.map(p => h('option', { value: p.jid, selected: p.jid === filt.sender }, `${p.name}${p.number ? ' · ' + p.number : ''}`)));
  const since = h('input', { class: 'input', type: 'date', value: day(filt.since), 'aria-label': 'From date' });
  const until = h('input', { class: 'input', type: 'date', value: filt.until ? day(Number(filt.until) - 1) : '', 'aria-label': 'To date' });
  const kinds = ['text', 'image', 'video', 'audio', 'document', 'sticker', 'location', 'contact', 'link', 'deleted', 'event'];
  const kind = h('select', { class: 'input', 'aria-label': 'Kind' }, h('option', { value: '' }, 'Any kind'), kinds.map(k => h('option', { value: k, selected: k === filt.kind }, KIND_LABEL[k] || k)));
  const dir = h('select', { class: 'input', 'aria-label': 'Direction' }, [['', 'Sent and received'], ['out', 'Sent from this phone'], ['in', 'Received']].map(([v, l]) => h('option', { value: v, selected: v === (filt.direction || '') }, l)));
  const err = h('span', { class: 'wa-ferr', role: 'alert', style: 'align-self:center' });
  const say = t => { err.textContent = t; err.className = t ? 'wa-ferr err' : 'wa-ferr'; };
  const apply = () => {
    say('');
    if (since.value && until.value && since.value > until.value) { say('The From date is after the To date.'); return; }
    const p = new URLSearchParams();
    if (qi.value.trim()) p.set('q', qi.value.trim());
    for (const [k, v] of [['chat', chat.value], ['sender', sender.value], ['since', toTs(since.value)], ['until', toTs(until.value, true)], ['kind', kind.value], ['direction', dir.value]]) if (v) p.set(k, v);
    if (![...p.keys()].length) { say('Type words or choose at least one filter.'); return; }
    go('/wa/search?' + p.toString());
  };
  const form = h('form', { class: 'wa-filters', onsubmit: e => { e.preventDefault(); apply(); } }, qi, chat, sender, since, until, kind, dir,
    h('button', { class: 'btn small primary', type: 'submit' }, 'Apply'),
    Object.keys(filt).length ? h('button', { class: 'btn small ghost', type: 'button', onclick: () => go('/wa/search?q=' + enc(q)) }, 'Clear filters') : null, err);
  return form;
}

// ------------------------------------------------------------------ calendar
async function waCalendar(body, params) {
  const chatId = params.get('chat') ? Number(params.get('chat')) : null;
  if (!WA.chats) WA.chats = (await api.get('/api/case/wa/chats')).items;
  const tz = S.utc ? 0 : -new Date().getTimezoneOffset();
  const page = h('div', { class: 'page wa-page' });
  body.append(page);
  const c = chatId != null ? WA.chats.find(x => x.id === chatId) : null;
  const pick = h('select', { class: 'input', style: 'max-width:320px', 'aria-label': 'Chat', onchange: e => go('/wa/calendar' + (e.target.value ? `?chat=${e.target.value}` : '')) },
    h('option', { value: '' }, 'Every chat'), WA.chats.map(x => h('option', { value: String(x.id), selected: x.id === chatId }, x.name)));
  page.append(h('div', { class: 'row', style: 'gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:6px' }, h('h2', { style: 'margin:0' }, 'Calendar'), pick),
    h('p', { class: 'muted', style: 'margin:0 0 12px' }, `Messages per day${c ? ' in ' + c.name : ' across every chat'}, in ${S.utc ? 'UTC' : 'this computer’s time zone'}. Select a day to see the chats that were active.`));
  const r = await api.get(`/api/case/wa/calendar?tz=${tz}` + (chatId != null ? `&chat=${chatId}` : ''));
  if (!r.days.length) { page.append(h('div', { class: 'empty' }, 'No dated messages.')); return; }
  const counts = new Map(r.days.map(d => [d.d, d]));
  const sorted = r.days.map(d => d.n).sort((a, b) => a - b);
  const q = f => sorted[Math.min(sorted.length - 1, Math.floor(f * sorted.length))];
  const cuts = [q(0.25), q(0.5), q(0.75), q(0.93)];
  const level = n => n <= 0 ? 0 : n <= cuts[0] ? 1 : n <= cuts[1] ? 2 : n <= cuts[2] ? 3 : 4;
  const years = [...new Set(r.days.map(d => d.d.slice(0, 4)))].sort().reverse();
  const side = h('aside', { class: 'wa-cal-side' }, h('p', { class: 'muted' }, 'Select a day.'));
  const grid = h('div', { class: 'wa-cal-years' });
  const total = r.days.reduce((a, d) => a + d.n, 0);
  const busiest = r.days.reduce((a, d) => d.n > a.n ? d : a, r.days[0]);
  page.append(h('p', { class: 'faint', style: 'margin:0 0 10px' }, `${total.toLocaleString()} messages on ${r.days.length.toLocaleString()} days, ${r.days[0].d} to ${r.days[r.days.length - 1].d}. Busiest day: ${busiest.d} (${busiest.n.toLocaleString()}).`),
    h('div', { class: 'wa-cal' }, grid, side));
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const showDay = async (ds, cell) => {
    for (const x of grid.querySelectorAll('.on')) x.classList.remove('on');
    if (cell) cell.classList.add('on');
    side.replaceChildren(h('h3', null, ds), spinner());
    const d = await api.get(`/api/case/wa/day?date=${ds}&tz=${tz}` + (chatId != null ? `&chat=${chatId}` : ''));
    side.replaceChildren(h('h3', null, ds), h('p', { class: 'muted' }, `${d.items.reduce((a, x) => a + x.n, 0).toLocaleString()} messages in ${d.items.length} chat${d.items.length === 1 ? '' : 's'}`),
      ...d.items.map(x => h('button', { class: 'wa-hit', onclick: () => waGoChat(x.chat, x.first_pk) },
        h('div', { class: 'row', style: 'justify-content:space-between;gap:8px' }, h('strong', null, x.name), h('span', { class: 'faint' }, `${x.n.toLocaleString()}`)),
        h('div', { class: 'faint' }, `first at ${fmtTime(x.first_ts)}`))));
  };
  for (const y of years) {
    const first = new Date(Date.UTC(Number(y), 0, 1));
    const cells = [], labels = [];
    const lead = first.getUTCDay();
    for (let i = 0; i < lead; i++) cells.push(h('span', { class: 'wa-cal-d pad' }));
    for (let t = first.getTime(); new Date(t).getUTCFullYear() === Number(y); t += 86400000) {
      const dd = new Date(t), ds = dd.toISOString().slice(0, 10), rec = counts.get(ds);
      if (dd.getUTCDate() === 1) labels.push(h('span', { class: 'wa-cal-m', style: `grid-column:${Math.floor((cells.length) / 7) + 1}` }, MONTHS[dd.getUTCMonth()]));
      const cell = h('button', { class: `wa-cal-d l${rec ? level(rec.n) : 0}`, title: `${ds}: ${rec ? rec.n.toLocaleString() + ' messages' : 'no messages'}`, 'aria-label': `${ds}, ${rec ? rec.n : 0} messages`,
        disabled: !rec, onclick: e => showDay(ds, e.currentTarget) });
      cells.push(cell);
    }
    grid.append(h('section', { class: 'wa-cal-y' }, h('h3', null, y, h('span', { class: 'faint' }, ` · ${r.days.filter(d => d.d.startsWith(y)).reduce((a, d) => a + d.n, 0).toLocaleString()} messages`)),
      h('div', { class: 'wa-cal-row' }, h('div', { class: 'wa-cal-wd', 'aria-hidden': 'true' }, ['', 'M', '', 'W', '', 'F', ''].map(x => h('span', null, x))),
        h('div', null, h('div', { class: 'wa-cal-ml' }, labels), h('div', { class: 'wa-cal-g' }, cells)))));
  }
  grid.prepend(h('div', { class: 'wa-cal-key faint' }, 'Fewer ', [0, 1, 2, 3, 4].map(l => h('span', { class: `wa-cal-d l${l}` })), ' More'));
  const bc = grid.querySelector(`[aria-label^="${busiest.d},"]`);
  showDay(busiest.d, bc);
}

// ------------------------------------------------------------------ cross-contact analysis
async function waCompare(body, params) {
  const jids = (params.get('j') || '').split(',').filter(Boolean);
  const page = h('div', { class: 'page wa-page' }, h('h2', { style: 'margin:0 0 4px' }, 'People compared'), spinner());
  body.append(page);
  let r;
  try { r = await api.get('/api/case/wa/compare?j=' + jids.map(enc).join(',')); }
  catch (e) { page.lastChild.replaceWith(h('p', { class: 'err' }, e.message)); return; }
  page.lastChild.remove();
  const nm = j => (r.people.find(p => p.jid === j) || {}).name || j;
  page.append(h('div', { class: 'row', style: 'gap:10px;flex-wrap:wrap;margin:6px 0 14px' }, r.people.map(p => h('div', { class: 'wa-cmp-p' },
    h('span', { class: 'wa-dot', style: `background:${p.color}` }), h('strong', null, p.owner ? `${p.name} (this phone)` : p.name), h('span', { class: 'faint mono' }, ' ' + p.number),
    h('span', { class: 'faint' }, ` · ${p.files_sent.toLocaleString()} file${p.files_sent === 1 ? '' : 's'} sent`)))));
  const sec = (title, el) => page.append(h('h3', { class: 'wa-h', style: 'margin-top:18px' }, title), el);
  sec(`Groups in common (${r.shared_groups.length})`, r.shared_groups.length ? h('div', { class: 'panel', style: 'padding:6px 8px' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'Group'), r.people.map(p => h('th', { class: 'num' }, p.name)))),
    h('tbody', null, r.shared_groups.map(g => h('tr', { class: 'clickable', onclick: () => waGoChat(g.chat) }, h('td', null, g.name, h('span', { class: 'faint' }, ` · ${g.members} members`)),
      r.people.map(p => { const v = g.by[p.jid] || {}; return h('td', { class: 'num', title: v.first ? `${fmtFull(v.first)} to ${fmtFull(v.last)}` : '' }, (v.n || 0).toLocaleString()); }))))))
    : h('p', { class: 'muted' }, 'No group has all of them as members in this database.'));
  if (!r.direct.length) sec('Direct chats with this phone', h('p', { class: 'muted' }, r.people.some(p => p.owner) ? 'None of them has a direct chat with this phone.' : 'Include this phone’s owner in the comparison to see direct chats.'));
  else sec('Direct chats with this phone', h('div', { class: 'panel', style: 'padding:6px 8px' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, ['Person', 'Sent by this phone', 'Received', 'First', 'Last'].map(x => h('th', null, x)))),
    h('tbody', null, r.direct.map(d => h('tr', { class: 'clickable', onclick: () => waGoChat(d.chat) }, h('td', null, nm(d.b)), h('td', { class: 'num' }, d.sent.toLocaleString()), h('td', { class: 'num' }, d.received.toLocaleString()),
      h('td', null, d.first ? fmtFull(d.first) : '—'), h('td', null, d.last ? fmtFull(d.last) : '—')))))));
  sec('Mentions in shared groups', r.mentions.length ? h('div', { class: 'panel', style: 'padding:6px 8px' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, ['Who', 'Mentioned', 'Group', 'Messages'].map(x => h('th', null, x)))),
    h('tbody', null, r.mentions.map(m => h('tr', null, h('td', null, nm(m.from)), h('td', null, nm(m.to)), h('td', null, m.chat_name), h('td', { class: 'num' }, m.n)))))) :
    h('p', { class: 'muted' }, 'None found. A mention is counted when a message’s text contains @ followed by the other person’s number.'));
  if (r.calls) sec(`WhatsApp calls (${r.calls.length})`, r.calls.length ? h('div', { class: 'panel', style: 'padding:6px 8px' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, ['When', 'With', 'Direction', 'Seconds', 'Source'].map(x => h('th', null, x)))),
    h('tbody', null, r.calls.map(c => h('tr', null, h('td', null, fmtFull(c.ts)), h('td', null, c.name || c.who || (c.group ? 'Group call' : '—')), h('td', null, c.direction || '—'),
      h('td', { class: 'num' }, c.duration != null ? Math.round(c.duration) : '—'), h('td', { class: 'faint' }, c.source)))))) : h('p', { class: 'muted' }, 'None.'));
  const ix = r.hash_index;
  sec(`Identical files sent by more than one of them (${r.shared_files.length})`, h('div', null,
    ix && ix.hashed < ix.files ? h('p', { class: 'faint' }, `Matched by SHA-256. ${ix.hashed.toLocaleString()} of the ${ix.files.toLocaleString()} files they sent are hashed so far; search any hash to hash the rest.`) : null,
    r.shared_files.length ? h('div', { class: 'panel wa-mlist' }, r.shared_files.map(f => h('div', { class: 'wa-hit', style: 'cursor:default' },
      h('div', { class: 'mono faint', style: 'font-size:12px' }, `SHA-256 ${f.sha256} · ${size(f.size)} · ${KIND_LABEL[f.kind] || f.kind}`),
      Object.entries(f.by).map(([j, xs]) => h('div', null, h('strong', null, nm(j)), ': ', xs.map((x, i) => [i ? ', ' : '', h('a', { href: '#', onclick: e => { e.preventDefault(); waGoChat(x.chat, x.msg); } }, `${x.chat_name || 'chat'} ${fmtShort(x.ts)}`)])))))) :
      h('p', { class: 'muted' }, 'None found.')));
}

// ------------------------------------------------------------------ reports
const REPORT_SECTIONS = {
  person: [['summary', 'Identity'], ['activity', 'Activity by month'], ['groups', 'Groups in common'], ['media', 'Messages by kind'], ['calls', 'Calls'], ['deleted', 'Deleted messages'], ['locations', 'Locations'], ['documents', 'Documents'], ['reactions', 'Reactions'], ['forwards', 'Forwarded messages']],
  group: [['summary', 'Group'], ['members', 'Members'], ['activity', 'Activity by month'], ['senders', 'Top senders'], ['media', 'Messages by kind'], ['deleted', 'Deleted messages'], ['locations', 'Locations'], ['documents', 'Documents'], ['former', 'Former members'], ['reactions', 'Reactions'], ['forwards', 'Forwarded messages']],
};
function waReportDialog(target) {
  const ov = $('#overlay');
  const kind = target.chat != null ? 'group' : 'person';
  const boxes = REPORT_SECTIONS[kind].map(([id, label]) => { const cb = h('input', { type: 'checkbox', checked: true, value: id }); return [cb, h('label', { class: 'wx-opt' }, cb, ' ' + label)]; });
  const onKey = e => { if (e.key === 'Escape') close(); };
  const close = () => { ov.hidden = true; ov.replaceChildren(); document.removeEventListener('keydown', onKey); window.removeEventListener('hashchange', close); };
  document.addEventListener('keydown', onKey);
  window.addEventListener('hashchange', close);
  const goBtn = h('button', { class: 'btn primary' }, 'Build report');
  const msg = h('p', { class: 'muted wx-note' });
  const syncBoxes = () => { const n = boxes.filter(([cb]) => cb.checked).length; goBtn.disabled = !n; msg.textContent = n ? '' : 'Choose at least one section.'; };
  for (const [cb] of boxes) cb.addEventListener('change', syncBoxes);
  goBtn.onclick = async () => {
    goBtn.disabled = true; msg.textContent = 'Building…';
    try {
      const r = await api.post('/api/case/wa/report', { ...(kind === 'group' ? { chat: target.chat } : { jid: target.jid }), sections: boxes.filter(([cb]) => cb.checked).map(([cb]) => cb.value) });
      window.open(r.url, '_blank', 'noopener');
      msg.replaceChildren('Opened in a new tab; print it to PDF from there. Saved in the case as ', h('span', { class: 'mono' }, `reports/${r.name}`), '.');
    } catch (e) { msg.textContent = e.message; }
    syncBoxes();
  };
  ov.replaceChildren(h('div', { class: 'palette wx', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Report' }, h('div', { class: 'wx-body' },
    h('div', { class: 'wx-head' }, h('h2', null, `Report: ${target.name}`), h('p', { class: 'muted' }, 'A static page with the sections you choose, ready to print to PDF. The source database and its SHA-256 are printed at the end, and the report is logged.')),
    h('div', { class: 'wa-rep-sec' }, boxes.map(([, l]) => l)),
    h('div', { class: 'wx-foot' }, h('button', { class: 'btn', style: 'margin-left:auto', onclick: close }, 'Close'), goBtn), msg)));
  ov.hidden = false;
  ov.onclick = e => { if (e.target === ov) close(); };
}


// ------------------------------------------------------------------ visual search
async function waVisual(body, params) {
  const fid = params.get('f');
  const page = h('div', { class: 'page wa-page' }, h('h2', { style: 'margin:0 0 4px' }, 'Similar pictures'),
    h('p', { class: 'muted', style: 'margin:0 0 12px;max-width:900px' }, 'Finds pictures that look the same even after WhatsApp recompressed, resized or lightly edited them, for example the camera original of a photo that was sent on WhatsApp. ',
      'Each picture gets a 64-bit visual fingerprint; the closer two fingerprints, the more alike the pictures. Exact copies are found faster with a hash search.'));
  body.append(page);
  const st = await api.get('/api/case/visual');
  if (!st.pillow) { page.append(h('div', { class: 'warn-box' }, h('p', { style: 'margin:0' }, 'Visual search needs the Pillow library. pymobiledevice3 normally installs it; if it is missing, run ', h('span', { class: 'mono' }, 'pip install pillow'), ' in Orchard’s environment.'))); return; }
  const status = h('div', { class: 'wa-vis-status' });
  const results = h('div');
  const drawStatus = s2 => {
    const wa = s2.whatsapp, all = s2.all;
    const build = (scope, label) => h('button', { class: 'btn small', onclick: async e => {
      const b = e.currentTarget; b.disabled = true;
      const bar = waBar(0), m = h('span', { class: 'muted' }, 'Starting…');
      b.replaceWith(h('div', { class: 'wx-prog', style: 'padding:6px 0;min-width:320px' }, bar, m));
      try {
        const j = await waJob((await api.post('/api/case/visual', { scope })).job, x => { bar.set(x.progress); m.textContent = x.message || ''; });
        if (j.status !== 'done') throw new Error(j.error || 'Stopped');
        drawStatus(await api.get('/api/case/visual'));
        if (fid) runFile(fid);
      } catch (err) { m.textContent = err.message; }
    } }, label);
    status.replaceChildren(h('p', { style: 'margin:0 0 6px' }, `Indexed: ${wa.hashed.toLocaleString()} of ${wa.total.toLocaleString()} WhatsApp pictures, ${all.hashed.toLocaleString()} of ${all.total.toLocaleString()} pictures in the whole backup.`,
      s2.heic ? '' : ' HEIC photos are skipped (install pillow-heif to include them).'),
      h('div', { class: 'row', style: 'gap:8px;flex-wrap:wrap' }, !wa.complete ? build('whatsapp', 'Index WhatsApp pictures') : null, !all.complete ? build('all', 'Index every picture in the backup') : null));
  };
  drawStatus(st);
  const input = h('input', { type: 'file', accept: 'image/*', hidden: true, onchange: () => input.files[0] && runUpload(input.files[0]) });
  const drop = h('div', { class: 'wa-drop', tabindex: '0', role: 'button', 'aria-label': 'Choose a picture to look for', onclick: () => input.click(), onkeydown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } } },
    'Drop a picture here, paste one (Ctrl+V), or choose one, to look for it in the case', input);
  drop.addEventListener('dragover', e => { e.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', e => { e.preventDefault(); drop.classList.remove('over'); const f = e.dataTransfer.files[0]; if (f) runUpload(f); });
  page.append(status, drop, results);
  // paste a picture (Ctrl+V) to look for it, as WAInsight's image search allows
  const onPaste = e => {
    if (!document.body.contains(page)) { document.removeEventListener('paste', onPaste); return; }
    const it = [...(e.clipboardData ? e.clipboardData.items : [])].find(x => x.type.startsWith('image/'));
    const f = it && it.getAsFile();
    if (f) { e.preventDefault(); runUpload(new File([f], f.name || 'pasted picture', { type: f.type })); }
  };
  document.addEventListener('paste', onPaste);
  const show = (r, label) => {
    const groups = r.tiers.map(t => ({ ...t, items: r.items.filter(x => x.tier === t.label) }));
    results.replaceChildren(h('h3', { class: 'wa-h', style: 'margin-top:16px' }, label),
      h('p', { class: 'faint' }, `Compared with ${r.indexed.toLocaleString()} indexed pictures. Fingerprint ${r.query.dhash} · ${r.query.width}×${r.query.height}.`),
      h('div', null, groups.map(g => g.items.length ? [h('h4', { class: 'wa-vis-tier' }, `${g.label} (${g.items.length})`),
        h('div', { class: 'wa-grid' }, g.items.map(x => h('div', { class: 'wa-tile wa-vis' },
          h('a', { href: `/api/raw/${x.file_id}`, target: '_blank', rel: 'noopener' }, h('img', { src: `/api/raw/${x.file_id}`, alt: '', loading: 'lazy' })),
          h('div', { class: 'wa-vis-m' }, h('div', null, h('strong', null, x.distance === 0 ? 'identical look' : `${x.distance} bit${x.distance > 1 ? 's' : ''} apart`), x.same_sha256 ? h('span', { class: 'badge ok', style: 'margin-left:6px' }, 'same file') : null),
            h('div', { class: 'mono faint', title: `${x.domain} / ${x.path}` }, `${x.domain.replace(/^AppDomain(Group|Plugin)?-/, '')} / ${x.path}`),
            h('div', { class: 'faint' }, `${x.width || '?'}×${x.height || '?'} · ${size(x.size)}`),
            (x.messages || []).map(m => h('a', { href: '#', onclick: e => { e.preventDefault(); waGoChat(m.chat, m.pk); } }, `${m.chat_name || 'chat'} · ${fmtShort(m.ts)}`))))))] : null)),
      r.items.length ? '' : h('p', { class: 'muted' }, 'No similar pictures among those indexed.'));
  };
  const runFile = async f => { results.replaceChildren(spinner()); try { show(await api.get(`/api/case/visual/similar?f=${f}`), 'Pictures like this one'); } catch (e) { results.replaceChildren(h('p', { class: 'err' }, e.message)); } };
  const runUpload = async file => {
    results.replaceChildren(spinner());
    try {
      const r = await fetch('/api/case/visual/upload', { method: 'POST', headers: { 'X-Orchard': '1', 'Content-Type': file.type || 'application/octet-stream' }, body: file });
      const j = await r.json(); if (!r.ok) throw new Error(j.error || `HTTP ${r.status}`);
      show(j, `Pictures like ${file.name}`);
    } catch (e) { results.replaceChildren(h('p', { class: 'err' }, e.message)); }
  };
  if (fid) {
    page.insertBefore(h('div', { class: 'row', style: 'gap:12px;align-items:center;margin-bottom:10px' }, h('img', { src: `/api/raw/${fid}`, alt: 'The picture being looked for', class: 'wa-vis-q' }), h('span', { class: 'muted' }, 'Looking for pictures like this one.')), status);
    runFile(fid);
  }
}
