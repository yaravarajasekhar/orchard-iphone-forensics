'use strict';
/* Case-review pages: keyword lists, people across apps, and the offline map. Uses the helpers of app.js.
   Evidence text is inserted as text nodes only. The map draws no tiles: Orchard makes no network requests. */

Object.assign(ICON, {
  persons: '<circle cx="7.5" cy="7" r="2.8"/><path d="M2.5 16.5a5 5 0 0 1 10 0"/><circle cx="14" cy="8" r="2.2"/><path d="M13 12.2a4.2 4.2 0 0 1 4.8 4.3"/>',
  keywords: '<path d="M3 5h9M3 10h6M3 15h5"/><circle cx="14" cy="12.5" r="3"/><path d="M16.2 14.7L18 16.5"/>',
  map: '<path d="M2.5 5l5-2 5 2 5-2v12l-5 2-5-2-5 2z"/><path d="M7.5 3v12M12.5 5v12"/>',
});
const TAGS = ['Key evidence', 'Relevant', 'Review']; // matches review.TAGS on the server

function downloadUrl(url) { const a = h('a', { href: url, download: '' }); document.body.append(a); a.click(); a.remove(); }
function bufToB64(buf) {
  const b = new Uint8Array(buf); let s = '';
  for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000));
  return btoa(s);
}
const shortHash = x => x ? `${x.slice(0, 12)}…` : '—';
const plural = (n, one, many) => `${Number(n || 0).toLocaleString()} ${n === 1 ? one : (many || one + 's')}`;
function appPill(app) { return h('span', { class: 'app-pill ' + String(app || '').replace(/\s/g, '.') }, app); }

// ------------------------------------------------------------- keyword lists
ROUTES.keywords = async (parts) => {
  const r = await api.get('/api/case/keywords');
  const file = h('input', { type: 'file', accept: '.txt,.csv,text/plain,text/csv', hidden: true });
  const imp = h('button', { class: 'btn primary', onclick: () => file.click() }, 'Import a list');
  file.addEventListener('change', async () => {
    const f = file.files[0]; if (!f) return;
    imp.disabled = true; imp.textContent = 'Searching…';
    try {
      const x = await api.post('/api/case/keywords', { name: f.name.replace(/\.[^.]+$/, ''), file_name: f.name, data: bufToB64(await f.arrayBuffer()) });
      toast(`${plural(x.run.terms, 'term')} searched: ${plural(x.run.messages, 'message')} found`);
      go(`/keywords/${x.list.id}`);
    } catch (e) { toast(e.message, true); imp.disabled = false; imp.textContent = 'Import a list'; }
    file.value = '';
  });
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Keyword lists'),
    h('p', { class: 'lede' }, 'Import a list of words or phrases (a .txt file with one per line, or a .csv file whose first column holds them). ',
      'Orchard looks for each one in the text of every message in the case, in all apps, and keeps the hits. ',
      'Whole words match, ignoring capitals and accents; end a term with * to match longer words too (brib* finds bribe and bribery). ',
      'The list file’s SHA-256 goes in the audit log.')), h('div', null, imp, file)));
  if (!r.items.length) {
    page.append(h('div', { class: 'panel empty' }, h('h2', null, 'No keyword lists yet'), h('p', null, 'Import a list to search the whole case for its terms at once.')));
    mount(page); return;
  }
  const listId = Number(parts[0]) || r.items[0].id;
  const lst = r.items.find(l => l.id === listId) || r.items[0];
  page.append(h('div', { class: 'panel', style: 'padding:6px 8px' }, h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'List'), h('th', { class: 'num' }, 'Terms'), h('th', { class: 'num' }, 'Terms found'),
      h('th', { class: 'num' }, 'Messages'), h('th', null, 'SHA-256 of the file'), h('th', null, 'Searched'))),
    h('tbody', null, r.items.map(l => h('tr', { class: 'clickable' + (l.id === lst.id ? ' sel' : ''), onclick: () => go(`/keywords/${l.id}`) },
      h('td', null, h('div', { style: 'font-weight:550' }, l.name), h('div', { class: 'mono faint' }, l.file_name || '')),
      h('td', { class: 'num' }, l.terms.toLocaleString()), h('td', { class: 'num' }, l.terms_with_hits.toLocaleString()),
      h('td', { class: 'num' }, l.messages.toLocaleString()), h('td', { class: 'mono faint', title: l.sha256 }, shortHash(l.sha256)),
      h('td', { class: 'num' }, l.stale ? h('span', { class: 'badge warn' }, 'Search again') : l.run_at ? fmtFull(Date.parse(l.run_at) / 1000) : 'Not yet')))))));
  const d = await api.get(`/api/case/keywords/${lst.id}`);
  const runBtn = h('button', { class: 'btn small', onclick: async () => {
    runBtn.disabled = true;
    try { const x = await api.post(`/api/case/keywords/${lst.id}/run`); toast(`Searched again: ${plural(x.messages, 'message')} found`); ROUTES.keywords([String(lst.id)]); }
    catch (e) { toast(e.message, true); runBtn.disabled = false; }
  } }, 'Search again');
  const csvBtn = h('button', { class: 'btn small', title: 'Every hit with its source; the file’s SHA-256 goes in the audit log', onclick: async () => {
    try { const x = await api.post(`/api/case/keywords/${lst.id}/export`); downloadUrl(x.url); toast(`Saved ${x.name} in the case’s exports folder`); }
    catch (e) { toast(e.message, true); }
  } }, svg(ICON.down), 'Export CSV');
  const delBtn = h('button', { class: 'btn small ghost', onclick: async () => {
    if (!confirm(`Remove the list “${lst.name}” and its hits from this case? The audit log keeps the record.`)) return;
    await api.del(`/api/case/keywords/${lst.id}`); go('/keywords');
  } }, 'Remove list');
  const hitsBox = h('div', { class: 'kw-hits' });
  const termRows = d.terms.map(t => h('tr', { class: t.hits ? 'clickable' : '', dataset: { id: t.id }, onclick: t.hits ? () => showTerm(t) : null },
    h('td', null, t.term, t.error ? h('div', { class: 'muted', style: 'font-size:12px' }, t.error) : null),
    h('td', { class: 'num' }, t.hits == null ? '—' : t.hits ? t.hits.toLocaleString() : h('span', { class: 'faint' }, '0'))));
  page.append(h('div', { class: 'panel' },
    h('div', { class: 'row', style: 'flex-wrap:wrap;margin-bottom:12px' }, h('h2', { class: 'grow', style: 'margin:0' }, lst.name), runBtn, csvBtn, delBtn),
    lst.stale ? h('div', { class: 'art-note' }, h('span', { class: 'badge warn' }, 'Out of date'),
      h('span', null, 'The case was indexed again after this search, so message numbers changed. Search again before relying on these hits.')) : null,
    h('p', { class: 'muted', style: 'margin:0 0 12px' }, `${plural(lst.terms, 'term')}, ${lst.terms_with_hits.toLocaleString()} found in ${plural(lst.messages, 'message')}. File SHA-256 `,
      h('span', { class: 'mono' }, lst.sha256)),
    h('div', { class: 'kw-split' },
      h('div', { class: 'kw-terms' }, h('table', { class: 'table' }, h('thead', null, h('tr', null, h('th', null, 'Term'), h('th', { class: 'num' }, 'Messages'))), h('tbody', null, termRows))),
      hitsBox)));
  mount(page);

  async function showTerm(t, offset = 0) {
    for (const tr of termRows) tr.classList.toggle('sel', Number(tr.dataset.id) === t.id);
    hitsBox.replaceChildren(spinner());
    const x = await api.get(`/api/case/keywords/term/${t.id}?offset=${offset}`);
    hitsBox.replaceChildren(h('h3', { style: 'margin-top:0' }, `“${t.term}” in ${plural(x.total, 'message')}`),
      ...x.items.map(m => h('button', { class: 'pres kw-hit', onclick: () => go(`/chats/${m.conv_id}?m=${m.id}`) }, appPill(m.app),
        h('div', null, h('div', { class: 'pr-t' }, [m.conv_title, m.direction === 'out' ? 'Device owner' : (m.sender_name && m.sender_name !== m.conv_title ? m.sender_name : null)].filter(Boolean).join(' · ')),
          h('div', { class: 'pr-s' }, snippet(m.snippet))),
        h('span', { class: 'faint', style: 'font-size:12px;white-space:nowrap' }, fmtFull(m.ts)))),
      x.total > x.offset + x.limit || x.offset ? h('div', { class: 'pager' }, h('span', { class: 'muted grow' }, `${x.offset + 1}–${Math.min(x.offset + x.limit, x.total)} of ${x.total}`),
        x.offset ? h('button', { class: 'btn small', onclick: () => showTerm(t, Math.max(0, x.offset - x.limit)) }, 'Previous') : '',
        x.offset + x.limit < x.total ? h('button', { class: 'btn small', onclick: () => showTerm(t, x.offset + x.limit) }, 'Next') : '') : '');
  }
  const first = d.terms.find(t => t.id === Number(parts[1])) || d.terms.find(t => t.hits);
  if (first) showTerm(first);
  else hitsBox.replaceChildren(h('p', { class: 'muted' }, lst.run_at ? 'None of these terms appear in any message.' : 'This list has not been searched yet.'));
};

// -------------------------------------------------------------------- people (route 'persons': 'people' is the People activity page of artifacts.js)
const PPL = { q: '' };
ROUTES.persons = async (parts) => {
  if (parts[0]) return personPage(parts[0]);
  const q = h('input', { class: 'input', placeholder: 'Filter by name, number or email', value: PPL.q, style: 'max-width:340px', 'aria-label': 'Filter people' });
  const body = h('div', { class: 'panel', style: 'padding:6px 8px' });
  const note = h('div');
  mount(h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'People across apps'),
    h('p', { class: 'lede' }, 'Everyone this iPhone talked to, across Contacts, Messages, WhatsApp and call history. ',
      'Numbers are matched however they were written (+91 98450 22331, 09845022331 and 9845022331 are one person); numbers without a country code are taken as Indian. ',
      'Numbers and emails on one address-book card are one person. Nothing else is merged.')), q), note, body));
  let seq = 0;
  const load = async () => {
    const my = ++seq;
    const r = await api.get('/api/case/people?q=' + enc(PPL.q));
    if (my !== seq) return; // an older answer arriving after a newer one
    note.replaceChildren(r.whatsapp_note && (S.ov.artifacts || []).some(a => /^whatsapp/.test(a.id) && a.records) ?
      h('div', { class: 'art-note' }, h('span', { class: 'badge warn' }, 'WhatsApp'), h('span', null, `WhatsApp counts are from the case index: ${r.whatsapp_note}`)) : '');
    if (!r.items.length) { body.replaceChildren(h('p', { class: 'empty' }, PPL.q ? 'Nobody matches this filter.' : 'No people in this case.')); return; }
    const tbody = h('tbody');
    body.replaceChildren(sortable(h('table', { class: 'table' },
      h('thead', null, h('tr', null, h('th', null, 'Person'), r.apps.map(a => h('th', { class: 'num' }, a)), h('th', { class: 'num' }, 'Calls'), h('th', null, 'Last contact'))),
      tbody)));
    fillRows(tbody, r.items, p => h('tr', { class: 'clickable', onclick: () => go(`/persons/${enc(p.id)}`) },
        h('td', null, h('div', { class: 'row', style: 'gap:10px' }, avatar(p.name, true), h('div', { style: 'min-width:0' },
          h('div', { style: 'font-weight:550' }, p.name, p.in_contacts ? null : h('span', { class: 'badge dim', style: 'margin-left:8px' }, 'Not in contacts')),
          h('div', { class: 'mono faint', style: 'font-size:12px' }, p.identifiers.map(i => i.key).join(' · '))))),
        r.apps.map(a => h('td', { class: 'num' }, p.messages[a] ? p.messages[a].toLocaleString() : h('span', { class: 'faint' }, '—'))),
        h('td', { class: 'num' }, p.call_total ? p.call_total.toLocaleString() : h('span', { class: 'faint' }, '—')),
        h('td', { class: 'num', 'data-sort': p.last_ts || '' }, p.last_ts ? fmtShort(p.last_ts) + ' ' + new Date(p.last_ts * 1000)[S.utc ? 'getUTCFullYear' : 'getFullYear']() : '—')));
  };
  let t; q.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => { PPL.q = q.value.trim(); load(); }, 180); });
  await load();
};

async function personPage(id) {
  let p;
  try { p = await api.get('/api/case/person?id=' + enc(id)); }
  catch (e) { mount(h('div', { class: 'page' }, h('a', { class: 'btn small ghost', href: '#/persons' }, '← All people'), h('div', { class: 'panel empty' }, h('h2', null, 'Not found'), h('p', null, e.message)))); return; }
  const stat = (label, n) => h('div', { class: 'stat' }, h('div', { class: 'v' }, Number(n || 0).toLocaleString()), h('div', { class: 'l' }, label));
  const page = h('div', { class: 'page' },
    h('a', { class: 'btn small ghost', href: '#/persons', style: 'margin-bottom:10px' }, '← All people'),
    h('div', { class: 'page-head' }, h('div', { class: 'row', style: 'gap:14px' }, avatar(p.name), h('div', null, h('h1', null, p.name),
      h('p', { class: 'lede' }, `Name from ${p.name_source}. `, p.first_ts ? `In touch from ${fmtFull(p.first_ts)} to ${fmtFull(p.last_ts)}.` : '')))),
    h('div', { class: 'ppl-stats' }, Object.entries(p.messages).map(([a, n]) => stat(`${a} messages`, n)), Object.entries(p.calls).map(([a, n]) => stat(`${a} calls`, n))));
  page.append(h('div', { class: 'panel' }, h('h2', null, 'Numbers and addresses'), h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'Matched as'), h('th', null, 'Written in the data as'), h('th', null, 'Seen in'))),
    h('tbody', null, p.identifiers.map(i => h('tr', null, h('td', { class: 'mono' }, i.key), h('td', { class: 'mono faint' }, i.as_stored.join(' · ')), h('td', null, i.seen_in.join(', '))))))));
  if (p.contacts.length) page.append(h('div', { class: 'panel' }, h('h2', null, p.contacts.length > 1 ? `Address-book cards (${p.contacts.length})` : 'Address-book card'),
    p.contacts.map(c => h('dl', { class: 'kv', style: 'margin-bottom:12px' }, h('dt', null, 'Name'), h('dd', null, c.name || '—'),
      c.org ? [h('dt', null, 'Company'), h('dd', null, c.org)] : null,
      c.phones.length ? [h('dt', null, 'Phone'), h('dd', null, c.phones.map(x => h('div', { class: 'mono' }, x.value, x.label ? h('span', { class: 'faint' }, ` ${x.label}`) : null)))] : null,
      c.emails.length ? [h('dt', null, 'Email'), h('dd', null, c.emails.map(x => h('div', null, x.value)))] : null,
      c.note ? [h('dt', null, 'Note'), h('dd', null, c.note)] : null,
      h('dt', null, 'Modified'), h('dd', null, fmtFull(c.modified))))));
  const chats = h('div', { class: 'panel' }, h('h2', null, 'Chats'));
  for (const w of p.whatsapp) {
    chats.append(h('div', { class: 'convrow', onclick: w.chat ? () => waGoChat(w.chat) : null },
      appPill('WhatsApp'), h('div', { class: 'grow' }, h('div', null, w.chat ? 'Open the chat in the WhatsApp workspace' : 'No one-to-one WhatsApp chat', w.blocked ? h('span', { class: 'badge bad', style: 'margin-left:8px' }, 'Blocked') : null),
        h('div', { class: 'muted', style: 'font-size:12.5px' }, [`${(w.sent || 0) + (w.received || 0)} messages one to one`, w.group_messages ? `${w.group_messages} in groups` : null,
          w.push_name ? `their WhatsApp name “${w.push_name}”` : null, w.groups.length ? `groups: ${w.groups.join(', ')}` : null].filter(Boolean).join(' · ')))));
  }
  for (const c of p.conversations) {
    chats.append(h('div', { class: 'convrow', onclick: () => go(`/chats/${c.id}`) }, appPill(c.app),
      h('div', { class: 'grow' }, h('div', null, c.title, c.is_group ? h('span', { class: 'badge dim', style: 'margin-left:8px' }, 'Group') : null),
        h('div', { class: 'muted', style: 'font-size:12.5px' }, `${plural(c.msg_count, 'message')} · ${fmtShort(c.first_ts)} – ${fmtShort(c.last_ts)}`))));
  }
  if (!p.whatsapp.length && !p.conversations.length) chats.append(h('p', { class: 'muted' }, 'No chats with this person.'));
  page.append(chats);
  if (p.call_list.length) page.append(h('div', { class: 'panel', style: 'padding-bottom:6px' }, h('h2', null, `Calls (${p.call_list.length})`), h('table', { class: 'table' },
    h('thead', null, h('tr', null, h('th', null, 'When'), h('th', null, 'Direction'), h('th', null, 'Via'), h('th', null, 'Number or address'), h('th', { class: 'num' }, 'Duration'))),
    h('tbody', null, p.call_list.map(c => h('tr', null, h('td', { class: 'num' }, fmtFull(c.ts)),
      h('td', null, c.direction === 'missed' ? h('span', { class: 'badge bad' }, 'Missed') : c.direction === 'out' ? 'Outgoing' : 'Incoming'),
      h('td', null, c.app), h('td', { class: 'mono' }, c.address), h('td', { class: 'num' }, dur(c.duration))))))));
  if (p.recent.length) page.append(h('div', { class: 'panel' }, h('h2', null, p.recent.length >= 200 ? 'Latest 200 messages' : `Messages (${p.recent.length})`),
    p.recent.map(m => h('button', { class: 'pres kw-hit', onclick: () => go(`/chats/${m.conv_id}?m=${m.id}`) }, appPill(m.app),
      h('div', null, h('div', { class: 'pr-t' }, [m.conv_title, m.direction === 'out' ? 'Device owner' : m.sender_name].filter(Boolean).join(' · ')),
        h('div', { class: 'pr-s' }, m.body || `[${m.kind}]`)),
      h('span', { class: 'faint', style: 'font-size:12px;white-space:nowrap' }, fmtFull(m.ts))))));
  mount(page);
}

// ----------------------------------------------------------------------- map
// Colours: the first three slots of the validated categorical palette (all pairs pass on this surface);
// further sources are grey and told apart by marker shape, the legend and the list.
const GEO_COLORS = { 'Photo or video': '#338ced', 'Calendar event': '#e76624', 'WhatsApp location': '#00a888' };
const GEO_SHAPES = ['circle', 'square', 'diamond', 'triangle', 'cross'];
const GEO = { off: new Set() };

function geoMarker(shape, x, y, r, color) {
  const ns = 'http://www.w3.org/2000/svg';
  let el;
  if (shape === 'circle') { el = document.createElementNS(ns, 'circle'); el.setAttribute('cx', x); el.setAttribute('cy', y); el.setAttribute('r', r); }
  else {
    el = document.createElementNS(ns, 'path');
    const d = shape === 'square' ? `M${x - r} ${y - r}h${2 * r}v${2 * r}h${-2 * r}z`
      : shape === 'diamond' ? `M${x} ${y - r * 1.3}L${x + r * 1.3} ${y}L${x} ${y + r * 1.3}L${x - r * 1.3} ${y}z`
      : shape === 'triangle' ? `M${x} ${y - r * 1.3}L${x + r * 1.2} ${y + r}L${x - r * 1.2} ${y + r}z`
      : `M${x - r} ${y - r / 2.5}h${r * 0.6}v${-r * 0.6}h${r * 0.8}v${r * 0.6}h${r * 0.6}v${r * 0.8}h${-r * 0.6}v${r * 0.6}h${-r * 0.8}v${-r * 0.6}h${-r * 0.6}z`;
    el.setAttribute('d', d);
  }
  el.setAttribute('fill', color); el.setAttribute('class', 'geo-mark');
  return el;
}
function niceStep(span) {
  const raw = span / 5, p = Math.pow(10, Math.floor(Math.log10(raw)));
  for (const m of [1, 2, 5, 10]) if (raw <= m * p) return m * p;
  return 10 * p;
}

ROUTES.map = async () => {
  const r = await api.get('/api/case/map');
  const sources = Object.keys(r.by_source).sort((a, b) => (a in GEO_COLORS ? 0 : 1) - (b in GEO_COLORS ? 0 : 1) || a.localeCompare(b));
  const style = {}; sources.forEach((s, i) => { style[s] = { color: GEO_COLORS[s] || '#98a4b5', shape: GEO_SHAPES[i % GEO_SHAPES.length] }; });
  const exp = fmt => h('button', { class: 'btn small', disabled: !r.items.length, title: 'Saved in the case’s exports folder; its SHA-256 goes in the audit log', onclick: async () => {
    try { const x = await api.post('/api/case/map/export', { format: fmt }); downloadUrl(x.url); toast(`Saved ${x.name}`); } catch (e) { toast(e.message, true); }
  } }, svg(ICON.down), fmt === 'kml' ? 'Export KML' : 'Export GeoJSON');
  const page = h('div', { class: 'page' }, h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Locations'),
    h('p', { class: 'lede' }, 'Places stored in this backup: where photos were taken, calendar event locations and locations shared in chats. ',
      'Orchard draws them on a plain latitude and longitude grid and never loads online maps. Open the KML export in Google Earth or the GeoJSON in QGIS to see streets.')),
    h('div', { class: 'row', style: 'gap:8px' }, exp('kml'), exp('geojson'))));
  const notes = [];
  if (r.invalid) notes.push(`${r.invalid} stored coordinates are outside the valid range and are not shown.`);
  if (r.wifi_networks) notes.push(`The ${plural(r.wifi_networks, 'known Wi-Fi network')} in this backup carry no coordinates, so they are not on the map.`);
  if (notes.length) page.append(h('p', { class: 'muted', style: 'margin:-8px 0 14px' }, notes.join(' ')));
  if (!r.items.length) { page.append(h('div', { class: 'panel empty' }, h('h2', null, 'No locations'), h('p', null, 'Nothing parsed from this backup stores a latitude and longitude.'))); mount(page); return; }
  const chips = h('div', { class: 'chips', style: 'margin-bottom:12px' });
  const plot = h('div', { class: 'geo-plot' });
  const list = h('div', { class: 'geo-list' });
  page.append(chips, h('div', { class: 'geo' }, h('div', { class: 'panel', style: 'padding:10px' }, plot), h('div', { class: 'panel', style: 'padding:6px 8px' }, list)));
  mount(page);
  let sel = null;
  const legendMark = s => { const e = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); e.setAttribute('viewBox', '0 0 14 14'); e.setAttribute('class', 'geo-key'); e.setAttribute('aria-hidden', 'true'); e.append(geoMarker(style[s].shape, 7, 7, 4.5, style[s].color)); return e; };
  const draw = () => {
    const pts = r.items.filter(p => !GEO.off.has(p.source));
    chips.replaceChildren(...sources.map(s => h('button', { class: 'chip', 'aria-pressed': GEO.off.has(s) ? 'false' : 'true', onclick: () => { GEO.off.has(s) ? GEO.off.delete(s) : GEO.off.add(s); draw(); } },
      legendMark(s), `${s} (${r.by_source[s]})`)));
    drawPlot(pts); drawList(pts);
  };
  const drawList = pts => {
    list.replaceChildren(h('table', { class: 'table' }, h('thead', null, h('tr', null, h('th', { class: 'num' }, '#'), h('th', null, 'Place and coordinates'), h('th', null, 'When'))),
      h('tbody', null, pts.map(p => h('tr', { class: 'clickable' + (sel === p.n ? ' sel' : ''), dataset: { n: p.n }, onclick: () => pick(p.n, true) },
        h('td', { class: 'num' }, p.n),
        h('td', null, h('div', { class: 'row', style: 'gap:6px' }, legendMark(p.source), h('span', null, p.title || '(no title)')), h('div', { class: 'muted', style: 'font-size:12px' }, [p.source, p.place].filter(Boolean).join(' · ')),
          h('div', { class: 'mono faint', style: 'font-size:12px' }, `${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`),
          sel === p.n ? h('button', { class: 'btn small', style: 'margin-top:6px', onclick: e => { e.stopPropagation(); openRecord(p); } }, 'Open the record') : null),
        h('td', { class: 'num' }, p.ts == null ? '—' : [fmtDay(p.ts), h('div', { class: 'faint' }, `${fmtTime(p.ts, true)} ${S.utc ? 'UTC' : tzLabel()}`)]))))));
  };
  const openRecord = p => {
    if (p.ref_kind === 'message') go(`/chats/${p.conv_id}?m=${p.ref}`);
    else { const ak = typeof AKIND !== 'undefined' && AKIND[p.kind]; if (ak && ak[1]) go(`/${ak[1]}?id=${p.ref}`); else toast('This record has no page of its own yet.'); }
  };
  const pick = (n, fromList) => {
    sel = sel === n && fromList ? null : n; drawList(r.items.filter(p => !GEO.off.has(p.source)));
    for (const m of plot.querySelectorAll('[data-n]')) m.classList.toggle('on', m.dataset.n.split(',').includes(String(sel)));
    if (!fromList) { const tr = list.querySelector(`tr[data-n="${n}"]`); if (tr) tr.scrollIntoView({ block: 'nearest' }); }
  };
  const drawPlot = pts => {
    const ns = 'http://www.w3.org/2000/svg', W = 720, H = 520, L = 64, B = 34, T = 14, R = 14;
    const s = document.createElementNS(ns, 'svg'); s.setAttribute('viewBox', `0 0 ${W} ${H}`); s.setAttribute('class', 'geo-svg'); s.setAttribute('role', 'img');
    s.setAttribute('aria-label', `${pts.length} locations on a latitude and longitude grid; the list beside it has every point`);
    if (!pts.length) { plot.replaceChildren(h('p', { class: 'empty' }, 'Every source is switched off.')); return; }
    let la0 = Math.min(...pts.map(p => p.lat)), la1 = Math.max(...pts.map(p => p.lat)), lo0 = Math.min(...pts.map(p => p.lon)), lo1 = Math.max(...pts.map(p => p.lon));
    const minSpan = 0.01; // about a kilometre, so one point or a tight cluster still gets a readable grid
    if (la1 - la0 < minSpan) { const c = (la0 + la1) / 2; la0 = c - minSpan / 2; la1 = c + minSpan / 2; }
    if (lo1 - lo0 < minSpan) { const c = (lo0 + lo1) / 2; lo0 = c - minSpan / 2; lo1 = c + minSpan / 2; }
    const padLa = (la1 - la0) * 0.08, padLo = (lo1 - lo0) * 0.08; la0 -= padLa; la1 += padLa; lo0 -= padLo; lo1 += padLo;
    const k = Math.cos(((la0 + la1) / 2) * Math.PI / 180) || 1e-6; // keep east-west and north-south distances to the same scale
    const pw = W - L - R, ph = H - T - B, scale = Math.min(pw / ((lo1 - lo0) * k), ph / (la1 - la0));
    const cx = L + pw / 2, cy = T + ph / 2, mlo = (lo0 + lo1) / 2, mla = (la0 + la1) / 2;
    const X = lon => cx + (lon - mlo) * k * scale, Y = lat => cy - (lat - mla) * scale;
    const vLo0 = mlo - pw / 2 / (k * scale), vLo1 = mlo + pw / 2 / (k * scale), vLa0 = mla - ph / 2 / scale, vLa1 = mla + ph / 2 / scale;
    const step = niceStep(Math.max(vLa1 - vLa0, (vLo1 - vLo0) * k)), dec = Math.max(0, -Math.floor(Math.log10(step)));
    const el = (tag, attrs, text) => { const e = document.createElementNS(ns, tag); for (const [a, v] of Object.entries(attrs)) e.setAttribute(a, v); if (text != null) e.textContent = text; s.append(e); return e; };
    el('rect', { x: L, y: T, width: pw, height: ph, class: 'geo-bg' });
    for (let v = Math.ceil(vLa0 / step) * step; v <= vLa1; v += step) {
      el('line', { x1: L, x2: L + pw, y1: Y(v), y2: Y(v), class: 'geo-grid' });
      el('text', { x: L - 6, y: Y(v) + 4, 'text-anchor': 'end', class: 'geo-lab' }, `${Math.abs(v).toFixed(dec)}°${v >= 0 ? 'N' : 'S'}`);
    }
    for (let v = Math.ceil(vLo0 / step) * step; v <= vLo1; v += step) {
      el('line', { y1: T, y2: T + ph, x1: X(v), x2: X(v), class: 'geo-grid' });
      el('text', { x: X(v), y: T + ph + 18, 'text-anchor': 'middle', class: 'geo-lab' }, `${Math.abs(v).toFixed(dec)}°${v >= 0 ? 'E' : 'W'}`);
    }
    const km = step * 111.32; // one degree of latitude is about 111 km
    el('text', { x: L + pw - 4, y: T + 14, 'text-anchor': 'end', class: 'geo-lab' }, `Grid every ${step.toFixed(dec)}° (about ${km >= 1 ? km.toFixed(km < 10 ? 1 : 0) + ' km' : Math.round(km * 1000) + ' m'} north to south)`);
    // points at the same place share one marker (the first one's source) with a count; the tooltip lists them all
    const groups = new Map();
    for (const p of pts) { const key = `${p.lat.toFixed(6)},${p.lon.toFixed(6)}`; if (!groups.has(key)) groups.set(key, []); groups.get(key).push(p); }
    for (const g of groups.values()) {
      const p = g[0], x = X(p.lon), y = Y(p.lat);
      const m = geoMarker(style[p.source].shape, x, y, 6, style[p.source].color);
      m.dataset.n = g.map(q => q.n).join(',');
      if (g.some(q => q.n === sel)) m.classList.add('on');
      const t = document.createElementNS(ns, 'title');
      t.textContent = g.map(q => `#${q.n} ${q.title || ''} — ${q.source}${q.ts != null ? ', ' + fmtFull(q.ts) : ''}`).join('\n') + `\n${p.lat.toFixed(5)}, ${p.lon.toFixed(5)}`;
      m.append(t);
      m.addEventListener('click', () => pick(g[0].n, false));
      s.append(m);
      if (g.length > 1) el('text', { x: x + 9, y: y - 7, class: 'geo-count' }, `×${g.length}`);
    }
    plot.replaceChildren(s);
  };
  draw();
};

// ------------------------------------------------------------ bookmark tags
/* Tag and note controls for one bookmark row on the Report page (app.js ROUTES.bookmarks). */
function bmTagControls(b) {
  const stop = e => e.stopPropagation();
  const sel = h('select', { class: 'input bm-tag', 'aria-label': 'Tag', onclick: stop, onchange: async () => {
    try { await api.post('/api/case/bookmarks', { kind: b.kind, ref: b.ref, tag: sel.value || null }); toast(sel.value ? `Tagged “${sel.value}”` : 'Tag removed'); ROUTES.bookmarks(); }
    catch (e) { toast(e.message, true); }
  } }, h('option', { value: '' }, 'No tag'), TAGS.map(t => h('option', { value: t, selected: b.tag === t }, t)));
  const edit = h('button', { class: 'btn small ghost', onclick: e => {
    stop(e);
    const ta = h('textarea', { class: 'input', 'aria-label': 'Note for the report', style: 'height:70px;padding:8px 11px;margin-top:8px' }, b.note || '');
    const save = h('button', { class: 'btn small primary', onclick: async ev => { stop(ev);
      try { await api.post('/api/case/bookmarks', { kind: b.kind, ref: b.ref, note: ta.value }); toast('Note saved'); ROUTES.bookmarks(); } catch (x) { toast(x.message, true); } } }, 'Save note');
    const box = h('div', { onclick: stop, style: 'width:100%' }, ta, h('div', { class: 'row', style: 'gap:8px;margin-top:6px' }, save,
      h('button', { class: 'btn small ghost', onclick: ev => { stop(ev); box.remove(); } }, 'Cancel')));
    edit.closest('.convrow').after(box); ta.focus();
  } }, b.note ? 'Edit note' : 'Add note');
  return h('div', { class: 'row', style: 'gap:6px' }, sel, edit);
}
