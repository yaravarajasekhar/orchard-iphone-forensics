'use strict';
/* WhatsApp analysis pages modelled on WAInsight by Akhil Dara: overview, links, locations, documents,
   plus shared helpers (sortable tables, CSV export, lightbox, context menu). Evidence text goes in as text nodes. */

// ------------------------------------------------------------------ shared helpers
function waCompact(n) {
  n = Number(n || 0);
  return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e4 ? Math.round(n / 1e3) + 'K' : n >= 1e3 ? (n / 1e3).toFixed(1) + 'K' : String(n);
}
function waTz() { return S.utc ? 0 : -new Date().getTimezoneOffset(); }

/* Download one list as CSV (or KML). The server writes a copy into the case and logs its SHA-256. */
async function waCsv(name, params, btn) {
  if (btn) btn.disabled = true;
  try {
    const p = new URLSearchParams(params || {});
    for (const [k, v] of [...p]) if (v === '' || v == null) p.delete(k);
    const r = await fetch(`/api/case/wa/table/${name}` + (p.toString() ? '?' + p : ''), { headers: { 'X-Orchard': '1' } });
    if (!r.ok) { let m = `Export failed (${r.status})`; try { m = (await r.json()).error || m; } catch { /* not JSON */ } throw new Error(m); }
    const blob = await r.blob();
    const cd = r.headers.get('Content-Disposition') || '';
    const fname = (cd.match(/filename="([^"]+)"/) || [])[1] || `WhatsApp_${name}.csv`;
    const url = URL.createObjectURL(blob);
    const a = h('a', { href: url, download: fname, style: 'display:none' });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
    toast(`Saved ${fname}. A copy is in the case’s exports folder and the audit log has its SHA-256.`);
  } catch (e) { toast(e.message, true); }
  if (btn) btn.disabled = false;
}
function waCsvBtn(name, params, label) {
  const b = h('button', { class: 'btn small ghost', title: 'Save this list as a CSV file (logged in the case)', onclick: () => waCsv(name, typeof params === 'function' ? params() : params, b) },
    svg(ICON.down), label || 'CSV');
  return b;
}

/* A table whose headers sort it. cols: [{ key, label, num, sort(row), cell(row), cls }]. */
function waTable(cols, rows, opts = {}) {
  let key = opts.sortKey || null, dir = opts.sortDir || -1;
  const tbody = h('tbody');
  const ths = cols.map(c => {
    const th = h('th', { class: (c.num ? 'num ' : '') + (c.sortable === false ? '' : 'sortable'), scope: 'col',
      'aria-sort': 'none', tabindex: c.sortable === false ? null : '0' }, c.label);
    if (c.sortable !== false) {
      const act = () => { if (key === c.key) dir = -dir; else { key = c.key; dir = c.num || c.date ? -1 : 1; } draw(); };
      th.addEventListener('click', act);
      th.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); act(); } });
    }
    return th;
  });
  const val = (c, r) => c.sort ? c.sort(r) : r[c.key];
  const draw = () => {
    let list = rows.slice();
    const c = cols.find(x => x.key === key);
    if (c) list.sort((a, b) => {
      const x = val(c, a), y = val(c, b);
      if (x == null && y == null) return 0; if (x == null) return 1; if (y == null) return -1;
      return (typeof x === 'number' && typeof y === 'number' ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true, sensitivity: 'base' })) * dir;
    });
    ths.forEach((th, i) => th.setAttribute('aria-sort', cols[i].key === key ? (dir > 0 ? 'ascending' : 'descending') : 'none'));
    if (!list.length) { fillRows(tbody, [h('tr', null, h('td', { colspan: String(cols.length), class: 'empty small' }, opts.empty || 'Nothing matches.'))], tr => tr); return; }
    fillRows(tbody, list, r => { // long tables get their rows as the reader scrolls (app.js)
      const tr = h('tr', { class: opts.onRow ? 'clickable' : '' }, cols.map(c => h('td', { class: (c.num ? 'num ' : '') + (c.cls || '') }, c.cell ? c.cell(r) : (r[c.key] == null ? '—' : String(r[c.key])))));
      if (opts.onRow) { tr.addEventListener('click', e => { if (!e.target.closest('a, button, input')) opts.onRow(r, e); }); }
      if (opts.onMenu) tr.addEventListener('contextmenu', e => opts.onMenu(e, r));
      if (opts.rowClass) { const k = opts.rowClass(r); if (k) tr.classList.add(k); }
      return tr;
    });
  };
  draw();
  return h('div', { class: 'panel wa-tbl' }, h('table', { class: 'table' }, h('thead', null, h('tr', null, ths)), tbody));
}

function waPageHead(title, lede, ...actions) {
  return h('div', { class: 'page-head' }, h('div', null, h('h2', { style: 'margin:0' }, title), lede ? h('p', { class: 'lede' }, lede) : null),
    actions.length ? h('div', { class: 'row', style: 'gap:6px;flex-wrap:wrap' }, actions) : null);
}

function waCopyText(text, label) {
  navigator.clipboard.writeText(text).then(() => toast(label || 'Copied'), () => toast('Copy failed', true));
}

// ------------------------------------------------------------------ lightbox
function waLightbox(items, index) {
  if (!items.length) return;
  const ov = $('#overlay');
  let i = Math.max(0, Math.min(index || 0, items.length - 1)), zoom = 1, fit = true;
  const stage = h('div', { class: 'wa-lb-stage', onclick: e => { if (e.target === e.currentTarget) close(); } });
  const cap = h('div', { class: 'wa-lb-cap' });
  const count = h('span', { class: 'faint' });
  let media = null;
  const draw = () => {
    const it = items[i];
    // pictures, videos and audio (WAInsight's media viewer): Space plays or pauses a video or audio file
    if (it.type === 'video' || it.type === 'audio') {
      media = h(it.type, { class: 'wa-lb-img wa-lb-av', src: it.src, controls: true, preload: 'metadata', poster: it.poster || null });
    } else {
      media = h('img', { class: 'wa-lb-img' + (fit ? '' : ' nofit'), alt: '', src: it.src });
      media.style.transform = `scale(${zoom})`;
    }
    stage.replaceChildren(media);
    cap.replaceChildren(h('strong', null, it.title || ''), it.sub ? h('span', { class: 'faint' }, ' · ' + it.sub) : '');
    count.textContent = `${i + 1} of ${items.length}`;
    prev.disabled = i === 0; next.disabled = i === items.length - 1;
    open.hidden = !it.onOpen; save.hidden = !it.save; dl.hidden = !it.download;
    if (it.save) save.setAttribute('href', it.save);
  };
  const step = d => { const j = i + d; if (j >= 0 && j < items.length) { i = j; zoom = 1; draw(); } };
  const zoomBy = f => { if (media && media.tagName === 'IMG') { zoom = f ? Math.max(0.25, Math.min(6, zoom * f)) : 1; media.style.transform = `scale(${zoom})`; } };
  const prev = h('button', { class: 'btn small', 'aria-label': 'Previous (←)', title: 'Previous (←)', onclick: () => step(-1) }, '‹');
  const next = h('button', { class: 'btn small', 'aria-label': 'Next (→)', title: 'Next (→)', onclick: () => step(1) }, '›');
  const open = h('button', { class: 'btn small', title: 'Open in its chat', onclick: () => { const it = items[i]; close(); it.onOpen(); } }, 'Open in chat');
  const save = h('a', { class: 'btn small', title: 'Save a copy (D)', 'aria-label': 'Save a copy (D)' }, svg(ICON.down), 'Save');
  const dl = h('button', { class: 'btn small primary', title: 'Download the full file from WhatsApp’s server', onclick: () => { const it = items[i]; close(); it.download(); } }, 'Download from WhatsApp');
  const fitBtn = h('button', { class: 'btn small', 'aria-label': 'Fit to the window (F)', title: 'Fit to the window (F)', onclick: () => { fit = !fit; zoom = 1; draw(); } }, 'Fit');
  const close = () => { if (media && media.pause) media.pause(); ov.hidden = true; ov.replaceChildren(); ov.classList.remove('dark'); document.removeEventListener('keydown', onKey, true); window.removeEventListener('hashchange', close); };
  const onKey = e => {
    const k = e.key, av = media && (media.tagName === 'VIDEO' || media.tagName === 'AUDIO');
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (k === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    else if (k === 'ArrowLeft') { e.preventDefault(); step(-1); }
    else if (k === 'ArrowRight') { e.preventDefault(); step(1); }
    else if (k === ' ' || k === 'Enter') { e.preventDefault(); if (av) { if (media.paused) media.play().catch(() => {}); else media.pause(); } else if (k === ' ') step(1); }
    else if (k === '+' || k === '=') { e.preventDefault(); zoomBy(1.25); }
    else if (k === '-') { e.preventDefault(); zoomBy(1 / 1.25); }
    else if (k === '0') { e.preventDefault(); zoomBy(0); }
    else if (k === 'f' || k === 'F') { e.preventDefault(); fit = !fit; zoom = 1; draw(); }
    else if ((k === 'd' || k === 'D') && items[i].save) { e.preventDefault(); save.click(); }
  };
  document.addEventListener('keydown', onKey, true);
  window.addEventListener('hashchange', close);
  const box = h('div', { class: 'wa-lb', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Media viewer' },
    h('div', { class: 'wa-lb-bar' }, cap, h('div', { class: 'row', style: 'gap:6px;margin-left:auto;align-items:center' }, count, prev, next,
      h('button', { class: 'btn small', 'aria-label': 'Zoom out (−)', title: 'Zoom out (−)', onclick: () => zoomBy(1 / 1.25) }, '−'),
      h('button', { class: 'btn small', 'aria-label': 'Zoom in (+)', title: 'Zoom in (+)', onclick: () => zoomBy(1.25) }, '+'),
      fitBtn, save, dl, open, h('button', { class: 'btn small', 'aria-label': 'Close (Esc)', title: 'Close (Esc)', onclick: () => close() }, '×'))),
    stage);
  ov.replaceChildren(box); ov.hidden = false; ov.classList.add('dark');
  ov.onclick = null;
  draw();
}

// ------------------------------------------------------------------ context menu
function waMenu(ev, entries) {
  ev.preventDefault();
  waMenuClose();
  const menu = h('div', { class: 'wa-menu', role: 'menu' }, entries.filter(Boolean).map(x => x === '-' ? h('div', { class: 'wa-menu-sep', role: 'separator' })
    : h('button', { class: 'wa-menu-i', role: 'menuitem', disabled: x.disabled || null, onclick: () => { waMenuClose(); x.run(); } }, x.label, x.key ? h('span', { class: 'faint' }, x.key) : null)));
  document.body.append(menu);
  const r = menu.getBoundingClientRect();
  menu.style.left = Math.max(4, Math.min(ev.clientX, innerWidth - r.width - 6)) + 'px';
  menu.style.top = Math.max(4, Math.min(ev.clientY, innerHeight - r.height - 6)) + 'px';
  WA.menu = menu;
  const first = menu.querySelector('button:not([disabled])'); if (first) first.focus();
  menu.addEventListener('keydown', e => {
    const items = [...menu.querySelectorAll('button:not([disabled])')], i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown') { e.preventDefault(); (items[i + 1] || items[0]).focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); (items[i - 1] || items[items.length - 1]).focus(); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); waMenuClose(); }
  });
  setTimeout(() => { document.addEventListener('mousedown', waMenuAway, true); window.addEventListener('blur', waMenuClose); }, 0);
}
function waMenuAway(e) { if (WA.menu && !WA.menu.contains(e.target)) waMenuClose(); }
function waMenuClose() {
  if (WA.menu) { WA.menu.remove(); WA.menu = null; }
  document.removeEventListener('mousedown', waMenuAway, true); window.removeEventListener('blur', waMenuClose);
}
window.addEventListener('hashchange', waMenuClose);

// ------------------------------------------------------------------ overview (dashboard)
async function waOverview(body) {
  const page = h('div', { class: 'page wa-page wa-wide' }, spinner());
  body.append(page);
  let d;
  try { d = await api.get(`/api/case/wa/dashboard?tz=${waTz()}`); } catch (e) { page.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  const c = d.cards;
  const card = (label, n, to, tone) => h(to ? 'a' : 'div', { class: 'wa-card' + (tone ? ' ' + tone : ''), href: to ? '#' + to : null },
    h('div', { class: 'wa-card-n' }, Number(n || 0).toLocaleString()), h('div', { class: 'wa-card-l' }, label));
  const days = d.first_ts && d.last_ts ? Math.max(1, Math.round((d.last_ts - d.first_ts) / 86400)) : 0;
  const maxT = Math.max(1, ...d.by_type.map(t => t.n));
  const hmax = Math.max(1, ...d.hours.flat());
  const lvl = n => n <= 0 ? 0 : Math.min(4, 1 + Math.floor(3.999 * n / hmax));
  const hr = x => `${pad(x)}:00`;
  page.replaceChildren(
    waPageHead('Overview', `${fmtFull(d.first_ts)} to ${fmtFull(d.last_ts)} · ${days.toLocaleString()} days · ${d.active_days.toLocaleString()} days with messages · times in ${S.utc ? 'UTC' : tzLabel()}`),
    h('div', { class: 'wa-cards' },
      card('Messages', c.messages), card('Sent from this phone', c.sent), card('Received', c.received),
      card('Chats', c.chats, '/wa/chats'), card('Groups', c.groups, '/wa/groups'), c.channels ? card('Channels', c.channels) : null,
      card('Contacts', c.contacts, '/wa/contacts'), card('Photos, videos, audio', c.media, '/wa/media'), card('Documents', c.documents, '/wa/docs'),
      card('Links', c.links, '/wa/links'), card('Locations', c.locations, '/wa/places'), card('Deleted', c.deleted, '/wa/deleted', c.deleted ? 'red' : ''),
      card('Starred', c.starred, '/wa/starred'), card('Replies (quotes)', c.replies), c.polls ? card('Polls', c.polls) : null,
      c.calls_in_chat ? card('Calls in chats', c.calls_in_chat) : null, c.view_once ? card('View once', c.view_once, null, 'amber') : null),
    h('div', { class: 'wa-cards small' },
      card('Messages per active day', d.avg_per_day), d.peak_day ? card(`Busiest day · ${d.peak_day.d}`, d.peak_day.n) : null,
      d.busiest_hour != null ? h('div', { class: 'wa-card' }, h('div', { class: 'wa-card-n' }, `${hr(d.busiest_hour)}–${hr((d.busiest_hour + 1) % 24)}`), h('div', { class: 'wa-card-l' }, 'Busiest hour')) : null),
    h('div', { class: 'wa-ov-grid' },
      h('section', { class: 'panel wa-ov' }, h('h3', null, 'Messages by kind'),
        d.by_type.map(t => h('div', { class: 'wa-bar-row', title: `Stored as ZMESSAGETYPE ${t.codes.join(', ')}` },
          h('span', { class: 'wa-bar-l' }, t.label), h('span', { class: 'wa-bar-t' }, h('span', { class: 'wa-bar-f', style: `width:${(100 * t.n / maxT).toFixed(1)}%` })),
          h('span', { class: 'wa-bar-n' }, `${t.n.toLocaleString()} · ${(100 * t.n / Math.max(1, c.messages)).toFixed(1)}%`)))),
      h('section', { class: 'panel wa-ov' }, h('h3', null, 'When messages were sent'),
        h('p', { class: 'faint', style: 'margin:-4px 0 8px' }, `Hour of day by day of week, in ${S.utc ? 'UTC' : tzLabel()}. Darker means more messages.`),
        h('div', { class: 'wa-heat', role: 'table', 'aria-label': 'Messages by weekday and hour' },
          h('span'), Array.from({ length: 24 }, (_, x) => h('span', { class: 'wa-heat-h' }, x % 3 ? '' : pad(x))),
          d.hours.map((row, wi) => [h('span', { class: 'wa-heat-d' }, d.weekdays[wi].slice(0, 3)),
            row.map((n, x) => h('span', { class: `wa-heat-c l${lvl(n)}`, title: `${d.weekdays[wi]} ${hr(x)}–${hr((x + 1) % 24)}: ${n.toLocaleString()} messages` }))]))),
      h('section', { class: 'panel wa-ov' }, h('h3', null, 'Busiest chats'),
        d.top_chats.map(x => h('button', { class: 'wa-hit wa-ov-row', onclick: () => waGoChat(x.chat) },
          h('span', null, x.name, x.kind === 'group' ? h('span', { class: 'badge dim', style: 'margin-left:6px' }, 'group') : null),
          h('span', { class: 'faint' }, `${x.n.toLocaleString()} · ${x.sent.toLocaleString()} sent`)))),
      h('section', { class: 'panel wa-ov' }, h('h3', null, 'Who wrote most'),
        d.top_senders.map(x => h('div', { class: 'wa-ov-row' }, h('span', null, x.name), h('span', { class: 'faint' }, x.n.toLocaleString()))))));
}

// ------------------------------------------------------------------ links
async function waLinks(body, params) {
  const st = { q: params.get('q') || '', domain: params.get('domain') || '', risky: params.get('risky') === '1' };
  const page = h('div', { class: 'wa-split' });
  body.append(page);
  const rail = h('nav', { class: 'dlist wa-rail', 'aria-label': 'Domains' });
  const main = h('div', { class: 'wa-split-main' }, spinner());
  page.append(rail, main);
  let all;
  try { all = await api.get('/api/case/wa/links'); } catch (e) { main.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  const rf = h('input', { class: 'input', type: 'search', placeholder: 'Filter domains', 'aria-label': 'Filter domains' });
  const drawRail = () => {
    const f = rf.value.trim().toLowerCase();
    const btn = (label, n, on, dom, warn) => h('button', { class: 'dom' + (warn ? ' warnish' : ''), 'aria-current': on ? 'true' : 'false', title: warn || null,
      onclick: () => { st.domain = dom; drawRail(); draw(); } }, h('span', { class: 'dn' }, label), h('span', { class: 'dc' }, n.toLocaleString()));
    rail.replaceChildren(rf, h('div', { class: 'dgroup' }, 'Domain'), btn('All domains', all.total, !st.domain, ''),
      ...all.domains.filter(x => !f || x.domain.includes(f)).map(x => btn(x.domain || '(no host)', x.n, st.domain === x.domain, x.domain, x.risk)));
  };
  rf.addEventListener('input', drawRail);
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Search links, titles or senders', value: st.q, 'aria-label': 'Search links' });
  const riskChip = h('button', { class: 'chip', 'aria-pressed': String(st.risky), title: 'Shorteners, bare IP addresses, punycode names, spam-heavy domains and direct app downloads',
    onclick: () => { st.risky = !st.risky; riskChip.setAttribute('aria-pressed', String(st.risky)); draw(); } }, '⚠ Worth a second look');
  const out = h('div'), chart = h('div', { class: 'wa-dbars' });
  const chatIds = [...new Map((all.items || []).map(x => [x.chat, x.chat_name])).entries()].sort((a, b) => String(a[1]).localeCompare(String(b[1])));
  const chatSel = h('select', { class: 'input', style: 'width:auto;max-width:220px', 'aria-label': 'Chat', onchange: () => draw() }, h('option', { value: '' }, 'Every chat'),
    chatIds.map(([id, n]) => h('option', { value: String(id) }, n || '—')));
  const dFrom = h('input', { type: 'date', class: 'input', style: 'width:auto', 'aria-label': 'Links from this day', onchange: () => draw() });
  const dTo = h('input', { type: 'date', class: 'input', style: 'width:auto', 'aria-label': 'Links up to this day', onchange: () => draw() });
  const linkMenu = (e, x) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(x.chat, x.pk) }, { label: 'Copy the address', run: () => waCopyText(x.url, 'Link copied') },
    { label: 'Copy the domain', disabled: !x.domain, run: () => waCopyText(x.domain) }, x.sender_jid ? { label: 'Copy the sender’s JID', run: () => waCopyText(x.sender_jid) } : null, '-',
    { label: `Only ${x.domain || 'this domain'}`, run: () => { st.domain = x.domain; drawRail(); draw(); } },
    { label: 'Only this chat', run: () => { chatSel.value = String(x.chat); draw(); } },
    { label: `Only from ${x.from_me ? 'you' : x.sender}`, run: () => { qi.value = x.from_me ? 'You' : x.sender; draw(); } },
    x.sender_jid ? { label: 'Sender’s page', run: () => go('/wa/person?j=' + enc(x.sender_jid)) } : null]);
  const draw = () => {
    const q = qi.value.trim().toLowerCase();
    const rows = (all.items || []).filter(x => (!st.domain || x.domain === st.domain) && (!st.risky || x.risk) && (!chatSel.value || String(x.chat) === chatSel.value)
      && (!dFrom.value || (x.ts || 0) >= waDayTs(dFrom.value)) && (!dTo.value || (x.ts || 0) < waDayTs(dTo.value, true))
      && (!q || x.url.toLowerCase().includes(q) || (x.title || '').toLowerCase().includes(q) || (x.sender || '').toLowerCase().includes(q) || (q === 'you' && x.from_me)));
    // top domains of what is shown (WAInsight's top-domains chart)
    const byDom = new Map(); for (const x of rows) byDom.set(x.domain || '(no host)', (byDom.get(x.domain || '(no host)') || 0) + 1);
    const top = [...byDom].sort((a, b) => b[1] - a[1]).slice(0, 8), mx = top.length ? top[0][1] : 1;
    chart.replaceChildren(...(top.length > 1 ? top.map(([d, n]) => h('button', { class: 'wa-dbar', title: `${d}: ${n} link${n === 1 ? '' : 's'} · show only these`, onclick: () => { st.domain = d === '(no host)' ? '' : d; drawRail(); draw(); } },
      h('span', { class: 'dn' }, d), h('span', { class: 'bar' }, h('span', { style: `width:${n / mx * 100}%` })), h('span', { class: 'dc' }, n.toLocaleString()))) : []));
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${rows.length.toLocaleString()} of ${all.items.length.toLocaleString()} links`),
      waTable([
        { key: 'ts', label: 'When', date: true, cell: x => h('div', { style: 'min-width:120px' }, fmtFull(x.ts)) },
        { key: 'sender', label: 'Sender', cell: x => h('span', { class: 'wa-word' }, x.from_me ? 'You' : (x.sender || '')) },
        { key: 'chat_name', label: 'Chat', cell: x => h('span', { class: 'wa-word' }, x.chat_name || '') },
        { key: 'url', label: 'Link', cell: x => h('div', { class: 'wa-link-cell' }, x.title ? h('div', { style: 'font-weight:600' }, x.title) : null,
          h('div', { class: 'mono wa-url' }, x.url), x.risk ? h('span', { class: 'badge warn', title: x.risk }, '⚠ ' + x.risk) : null) },
        { key: 'domain', label: 'Domain' },
        { key: 'copy', label: '', sortable: false, cell: x => h('button', { class: 'btn small ghost', title: 'Copy the address (links are never opened by Orchard)', onclick: () => waCopyText(x.url, 'Link copied') }, 'Copy') },
      ], rows, { sortKey: 'ts', onRow: x => waGoChat(x.chat, x.pk), empty: 'No links match.', onMenu: linkMenu }));
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 150); });
  main.replaceChildren(waPageHead('Links', 'Every web address sent or received: link previews WhatsApp stored (ZWAMESSAGEDATAITEM) and addresses inside message text. Orchard never opens them.',
    waCsvBtn('links', () => ({ q: qi.value.trim(), domain: st.domain, risky: st.risky ? '1' : '' }))),
  h('div', { class: 'wa-toolbar' }, qi, chatSel, h('span', { class: 'faint' }, 'From'), dFrom, h('span', { class: 'faint' }, 'to'), dTo, riskChip), chart, out);
  drawRail(); draw();
}

// ------------------------------------------------------------------ locations
async function waLocations(body) {
  const page = h('div', { class: 'page wa-page wa-wide' }, spinner());
  body.append(page);
  let r;
  try { r = await api.get('/api/case/wa/locations'); } catch (e) { page.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  const pts = r.items.filter(x => x.lat != null && x.lon != null);
  const plot = h('div', { class: 'panel wa-plot' });
  let sel = null;
  const drawPlot = () => {
    if (!pts.length) { plot.replaceChildren(h('p', { class: 'muted', style: 'padding:14px' }, 'No coordinates to plot.')); return; }
    let la0 = Math.min(...pts.map(p => p.lat)), la1 = Math.max(...pts.map(p => p.lat)), lo0 = Math.min(...pts.map(p => p.lon)), lo1 = Math.max(...pts.map(p => p.lon));
    const padd = Math.max(0.01, (la1 - la0) * 0.12, (lo1 - lo0) * 0.12);
    la0 -= padd; la1 += padd; lo0 -= padd; lo1 += padd;
    const W = 1000, H = 420, X = lo => 40 + (lo - lo0) / (lo1 - lo0) * (W - 60), Y = la => H - 30 - (la - la0) / (la1 - la0) * (H - 50);
    const NS = 'http://www.w3.org/2000/svg';
    const el = (n, a, t) => { const e = document.createElementNS(NS, n); for (const k in a) e.setAttribute(k, a[k]); if (t != null) e.textContent = t; return e; };
    const s = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'wa-plot-svg', role: 'img', 'aria-label': `${pts.length} locations plotted by latitude and longitude` });
    for (let i = 0; i <= 4; i++) {
      const la = la0 + (la1 - la0) * i / 4, lo = lo0 + (lo1 - lo0) * i / 4;
      s.append(el('line', { x1: 40, x2: W - 20, y1: Y(la), y2: Y(la), class: 'grid' }), el('text', { x: 4, y: Y(la) + 4, class: 'lbl' }, la.toFixed(3)),
        el('line', { x1: X(lo), x2: X(lo), y1: 20, y2: H - 30, class: 'grid' }), el('text', { x: X(lo) - 22, y: H - 10, class: 'lbl' }, lo.toFixed(3)));
    }
    pts.forEach(p => {
      const c = el('circle', { cx: X(p.lon), cy: Y(p.lat), r: sel === p ? 9 : 6, class: 'pt' + (p.from_me ? ' out' : '') + (sel === p ? ' on' : ''), tabindex: '0' });
      c.append(el('title', {}, `${p.title || 'Location'} · ${p.from_me ? 'You' : p.sender} · ${fmtFull(p.ts)} · ${p.lat}, ${p.lon}`));
      c.addEventListener('click', () => { sel = p; drawPlot(); });
      s.append(c);
    });
    plot.replaceChildren(s, h('div', { class: 'faint wa-plot-key' }, h('span', { class: 'pt-key out' }), ' sent  ', h('span', { class: 'pt-key' }), ' received · plotted by coordinates only; no map is downloaded',
      sel ? h('span', { style: 'margin-left:12px;color:var(--text)' }, `${sel.title || 'Location'} · ${sel.lat}, ${sel.lon} · `, h('a', { href: '#', onclick: e => { e.preventDefault(); waGoChat(sel.chat, sel.pk); } }, 'open in chat')) : null));
  };
  drawPlot();
  page.replaceChildren(
    waPageHead('Locations', 'Locations shared in chats, with their coordinates as stored in ZWAMEDIAITEM. The plot uses coordinates only; Orchard downloads no map.',
      waCsvBtn('locations', {}), waCsvBtn('locations-kml', {}, 'KML for Google Earth')),
    plot,
    waTable([
      { key: 'ts', label: 'When', date: true, cell: x => h('div', { style: 'min-width:120px' }, fmtFull(x.ts)) },
      { key: 'sender', label: 'Sender', cell: x => x.from_me ? 'You' : x.sender },
      { key: 'chat_name', label: 'Chat' },
      { key: 'title', label: 'Place' },
      { key: 'lat', label: 'Latitude', num: true, cell: x => h('span', { class: 'mono' }, x.lat == null ? '—' : String(x.lat)) },
      { key: 'lon', label: 'Longitude', num: true, cell: x => h('span', { class: 'mono' }, x.lon == null ? '—' : String(x.lon)) },
      { key: 'act', label: '', sortable: false, cell: x => x.lat == null ? '' : h('span', { class: 'row', style: 'gap:4px;flex-wrap:nowrap' },
        h('button', { class: 'btn small ghost', onclick: () => waCopyText(`${x.lat}, ${x.lon}`, 'Coordinates copied') }, 'Copy'),
        h('a', { class: 'btn small ghost', href: `https://www.openstreetmap.org/?mlat=${x.lat}&mlon=${x.lon}#map=17/${x.lat}/${x.lon}`, target: '_blank', rel: 'noopener noreferrer', title: 'Opens openstreetmap.org (leaves this computer)' }, 'Map')) },
    ], r.items, { sortKey: 'ts', onRow: x => waGoChat(x.chat, x.pk), empty: 'No locations were shared in these chats.',
      onMenu: (e, x) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(x.chat, x.pk) },
        { label: 'Copy coordinates', disabled: x.lat == null, run: () => waCopyText(`${x.lat}, ${x.lon}`, 'Coordinates copied') },
        { label: 'Open in OpenStreetMap (leaves this computer)', disabled: x.lat == null, run: () => window.open(`https://www.openstreetmap.org/?mlat=${x.lat}&mlon=${x.lon}#map=17/${x.lat}/${x.lon}`, '_blank', 'noopener,noreferrer') },
        { label: 'Copy the sender', run: () => waCopyText(x.from_me ? 'You (this phone)' : x.sender || '') }]) }));
}

// ------------------------------------------------------------------ documents
async function waDocuments(body, params) {
  const st = { ext: params.get('ext') || '', risky: params.get('risky') === '1' };
  const page = h('div', { class: 'wa-split' });
  body.append(page);
  const rail = h('nav', { class: 'dlist wa-rail', 'aria-label': 'File types' });
  const main = h('div', { class: 'wa-split-main' }, spinner());
  page.append(rail, main);
  let all;
  try { all = await api.get('/api/case/wa/documents'); } catch (e) { main.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  const drawRail = () => {
    const btn = (label, n, on, ext, warn) => h('button', { class: 'dom' + (warn ? ' warnish' : ''), 'aria-current': on ? 'true' : 'false',
      onclick: () => { st.ext = ext; drawRail(); draw(); } }, h('span', { class: 'dn' }, label), h('span', { class: 'dc' }, n.toLocaleString()));
    rail.replaceChildren(h('div', { class: 'dgroup' }, 'Type'), btn('All documents', all.items.length, !st.ext, ''),
      ...all.exts.map(x => btn(x.ext ? '.' + x.ext : '(no extension)', x.n, st.ext === x.ext, x.ext, x.risky)));
  };
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Search file names', 'aria-label': 'Search file names' });
  const riskChip = h('button', { class: 'chip', 'aria-pressed': String(st.risky), title: 'Installers, scripts and other files that can run code: apk, exe, msi, bat, ps1, jar, scr, ipa, mobileconfig…',
    onclick: () => { st.risky = !st.risky; riskChip.setAttribute('aria-pressed', String(st.risky)); draw(); } }, '⚠ Can run code');
  const out = h('div');
  const draw = () => {
    const q = qi.value.trim().toLowerCase();
    const rows = all.items.filter(x => (!st.ext || x.ext === st.ext) && (!st.risky || x.risky) && (!q || (x.title || '').toLowerCase().includes(q) || (x.name || '').toLowerCase().includes(q)));
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${rows.length.toLocaleString()} of ${all.items.length.toLocaleString()} documents`),
      waTable([
        { key: 'title', label: 'File', cell: x => h('div', null, h('div', { style: 'font-weight:600;overflow-wrap:anywhere' }, x.title || x.name || 'Document',
          x.risky ? h('span', { class: 'badge warn', style: 'margin-left:6px' }, 'can run code') : null),
          x.name && x.name !== x.title ? h('div', { class: 'mono faint', style: 'font-size:11.5px' }, 'stored as ' + x.name) : null) },
        { key: 'ext', label: 'Type' },
        { key: 'size', label: 'Size', num: true, cell: x => x.size ? size(x.size) : '—' },
        { key: 'sender', label: 'Sender', cell: x => x.from_me ? 'You' : x.sender },
        { key: 'chat_name', label: 'Chat' },
        { key: 'ts', label: 'When', date: true, cell: x => h('div', { style: 'min-width:120px' }, fmtFull(x.ts)) },
        { key: 'state', label: 'In backup', cell: x => x.file_id ? h('span', { class: 'badge ok' }, 'yes') : x.rec ? h('span', { class: 'badge ok' }, 'retrieved') : h('span', { class: 'badge bad' }, 'no') },
        { key: 'open', label: '', sortable: false, cell: x => x.file_id ? h('a', { class: 'btn small ghost', href: `/api/raw/${x.file_id}?download=1`, title: 'Save a copy of the file' }, svg(ICON.down), 'Save') : '' },
      ], rows, { sortKey: 'ts', onRow: x => waGoChat(x.chat, x.msg), empty: 'No documents match.',
        onMenu: (e, x) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(x.chat, x.msg) },
          x.file_id || x.rec ? { label: 'Save a copy', run: () => h('a', { href: x.file_id ? `/api/raw/${x.file_id}?download=1` : `${x.rec.url}?download=1` }).click() } : null,
          { label: 'Copy the file name', run: () => waCopyText(x.title || x.name || '') },
          x.path ? { label: 'Copy the file path', run: () => waCopyText(x.path, 'Path copied') } : null,
          x.file_id ? { label: 'Find copies in other chats', run: () => { WA.pendingProp = x.msg; waGoChat(x.chat, x.msg); } } : null,
          x.server === 'downloadable' || x.server === 'expired' ? { label: 'Download from WhatsApp’s server', run: () => waServerOne(x, null) } : null]) }));
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(draw, 150); });
  main.replaceChildren(waPageHead('Documents', 'Every document sent or received, by file type. Files that can run code are marked; they are never opened by Orchard.',
    waCsvBtn('documents', () => ({ q: qi.value.trim(), ext: st.ext, risky: st.risky ? '1' : '' }))), h('div', { class: 'wa-toolbar' }, qi, riskChip), out);
  drawRail(); draw();
}

// ================================================================== WAInsight parity
/* Features matched to WAInsight (github.com/akhil-dara/WAInsight): media from WhatsApp's server everywhere a missing
   file is shown, the chat's stats strip and filtered timeline, the person page, system events, bookmarked messages,
   gallery filters and the keyboard of its pages. */

// ------------------------------------------------------------------ media from WhatsApp's server
function waCaseKey() { return (S.status && S.status.case && S.status.case.folder) || ''; }
const WA_SRV = { downloadable: 'On WhatsApp’s server', expired: 'Link expired', no_key: 'No key on the phone', no_url: 'No link on the phone',
  in_backup: 'In the backup', recovered: 'Retrieved from the server' };

/* Asked once per case until Orchard is closed: the examiner's authority to reach WhatsApp's servers. The reference
   goes into the audit log with every request. Resolves to the reference, or null when cancelled. */
async function waAuthority() {
  if (WA.auth && WA.auth.case === waCaseKey()) return WA.auth.ref;
  if (WA.demo == null || WA.demoCase !== waCaseKey()) {
    try { WA.demo = !!(await api.get('/api/case/wa/recover?limit=0')).demo; WA.demoCase = waCaseKey(); } catch { WA.demo = false; }
  }
  return new Promise(resolve => {
    const ov = $('#overlay');
    const ok = h('input', { type: 'checkbox', 'aria-label': 'My legal authority covers this' });
    const ref = h('input', { class: 'input', placeholder: 'e.g. order or warrant number', 'aria-label': 'Authority reference (recorded in the audit log)' });
    const go1 = h('button', { class: 'btn primary', disabled: true }, 'Continue');
    let done = false;
    const finish = v => {
      if (done) return; done = true;
      ov.hidden = true; ov.replaceChildren(); document.removeEventListener('keydown', onKey, true); window.removeEventListener('hashchange', cancel);
      resolve(v);
    };
    const cancel = () => finish(null);
    const onKey = e => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); cancel(); }
      else if (e.key === 'Enter' && ok.checked && e.target === ref) { e.preventDefault(); go1.click(); }
    };
    ok.onchange = () => { go1.disabled = !ok.checked; };
    go1.onclick = () => { WA.auth = { case: waCaseKey(), ref: ref.value.trim() }; finish(WA.auth.ref); };
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('hashchange', cancel);
    ov.replaceChildren(h('div', { class: 'palette wx', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Download from WhatsApp’s server' }, h('div', { class: 'wx-body' },
      h('div', { class: 'wx-head' }, h('h2', null, 'Download from WhatsApp’s server'),
        h('p', { class: 'muted' }, WA.demo ? 'This is the demo case: WhatsApp’s server is simulated and nothing leaves this computer. A real case contacts WhatsApp’s media servers.'
          : 'This contacts WhatsApp’s media servers from this computer and downloads data held by WhatsApp. The phone and the backup are not touched. Every request is recorded in the audit log and in recovered\\whatsapp\\log.csv in the case folder.')),
      h('label', { class: 'wx-opt', style: 'margin:6px 0' }, ok, ' My legal authority covers retrieving this data from WhatsApp’s servers for this case.'),
      h('label', { class: 'field', style: 'display:block;margin:8px 0 0' }, h('span', { class: 'faint', style: 'display:block;font-size:12.5px;margin-bottom:4px' }, 'Authority reference (recorded in the audit log)'), ref),
      h('p', { class: 'faint', style: 'margin:8px 0 0;font-size:12.5px' }, 'Orchard asks once for this case until it is closed.'),
      h('div', { class: 'wx-foot' }, h('button', { class: 'btn', style: 'margin-left:auto', onclick: cancel }, 'Cancel'), go1))));
    ov.hidden = false;
    ov.onclick = e => { if (e.target === ov) cancel(); };
    ok.focus();
  });
}

/* Start one retrieval job and follow it; onItem gets each item as it finishes (job log lines of level "item"). */
async function waServerRun(body, { onTick, onItem } = {}) {
  const ref = await waAuthority();
  if (ref == null) return null;
  const st = await api.post('/api/case/wa/recover', { ...body, confirm: true, authority: ref });
  WA.serverJob = st.job;
  let since = 0;
  try {
    for (;;) {
      const j = await api.get(`/api/jobs/${st.job}?since=${since}`);
      since = j.log_total;
      for (const l of j.log) if (l.level === 'item' && onItem) { let x = null; try { x = JSON.parse(l.msg); } catch { /* not an item line */ } if (x) onItem(x); }
      if (onTick) onTick(j);
      if (j.status !== 'running') { if (j.status !== 'done') throw new Error(j.error || 'Stopped'); return j.result; }
      await sleep(300);
    }
  } finally { WA.serverJob = null; }
}
function waServerSummary(res) {
  const parts = [`${res.recovered.toLocaleString()} retrieved`];
  if (res.unavailable) parts.push(`${res.unavailable.toLocaleString()} no longer on the server`);
  if (res.failed) parts.push(`${res.failed.toLocaleString()} failed`);
  if (res.skipped_expired) parts.push(`${res.skipped_expired.toLocaleString()} left out (link expired)`);
  return parts.join(', ') + (res.simulated ? ' · simulated server (demo case)' : '');
}
function waResultText(x) { return x.result === 'recovered' ? 'retrieved' : x.result || ''; }

/* One media item, from a bubble, tile, viewer or menu. after() runs once the item was tried. */
async function waServerOne(md, btn, after) {
  if (!md || !md.pk) return;
  const label = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.replaceChildren(spinner(), ' Downloading…'); }
  try {
    const res = await waServerRun({ media: [md.pk] });
    if (!res) return;
    const it = res.items[0];
    if (!it) toast('Nothing was tried: the item is no longer missing or has no link and key.', true);
    else if (it.result === 'recovered') toast(`Retrieved from WhatsApp’s server${res.simulated ? ' (simulated, demo case)' : ''} · SHA-256 ${it.sha256.slice(0, 16)}…`);
    else toast(`Not retrieved: ${it.result}`, true);
    if (after) await after(it);
  } catch (e) { toast(e.message, true); }
  finally { if (btn && document.body.contains(btn)) { btn.disabled = false; btn.textContent = label; } }
}

/* The download control for a file that is not in the backup (bubble, tile): what the server can still give, the link's
   expiry (oe= in the link), and the last try. */
function waServerCtl(md, after, compact) {
  const s = md && md.server, last = md && md.last_try;
  if (!s) return null;
  if (s === 'no_url') return h('span', { class: 'wa-srv faint', title: 'ZWAMEDIAITEM.ZMEDIAURL is empty' }, 'No download link kept on the phone');
  if (s === 'no_key') return h('span', { class: 'wa-srv faint', title: 'ZWAMEDIAITEM.ZMEDIAKEY holds no 32-byte key in field 1' }, 'No decryption key kept on the phone');
  const failed = last && last.result !== 'recovered';
  const exp = md.expires;
  const b = h('button', { class: 'btn small wa-dl', title: (s === 'expired' ? 'The link’s expiry time (oe= in the link) has passed; WhatsApp usually no longer serves it. ' : '')
      + 'Download the file from WhatsApp’s server and decrypt it with the key kept on the phone', onclick: e => { e.stopPropagation(); waServerOne(md, b, after); } },
    failed ? 'Try again' : s === 'expired' ? 'Try anyway' : compact ? 'Download' : 'Download from WhatsApp');
  return h('span', { class: 'wa-srv' }, b,
    !compact && md.size ? h('span', { class: 'faint' }, size(md.size)) : null,
    exp ? h('span', { class: s === 'expired' ? 'wa-srv-exp' : 'faint', title: 'Expiry time in the link (oe=), as WAInsight reads it' }, s === 'expired' ? `link expired ${fmtShort(exp)}` : `link valid until ${fmtShort(exp)}`) : null,
    failed && !compact ? h('span', { class: 'wa-srv-last', title: `Last tried ${last.time || ''}${last.status ? ' · HTTP ' + last.status : ''} · ${last.tries || 1} attempt${last.tries > 1 ? 's' : ''}` }, `Last try: ${last.result}`) : null);
}

/* After a retrieval in the open chat: read the changed messages again and redraw them in place. */
async function waRefreshItems(pks) {
  if (!WA.scroll || !WA.chat) return;
  const chat = WA.chat;
  for (const pk of pks) {
    try {
      const r = await api.get(`/api/case/wa/messages?chat=${chat}&around=${pk}&limit=3`);
      if (WA.chat !== chat) return;
      const fresh = r.items.find(x => x.pk === pk), i = WA.items.findIndex(x => x.pk === pk);
      if (fresh && i >= 0) WA.items[i] = fresh;
    } catch { /* the bubble keeps its old state */ }
  }
  waRenderKeep();
  WA.statsChat = null;
  if (WA.stripEl) waStatsStrip(WA.stripEl);
  if (WA.panel === 'server') waPanelShow('server');
}

// ------------------------------------------------------------------ chat: stats strip, filtered timeline, date pill
async function waStatsStrip(el) {
  const chat = WA.chat;
  let r = WA.stats && WA.statsChat === chat ? WA.stats : null;
  if (!r) {
    try { r = await api.get(`/api/case/wa/x/chatstats?chat=${chat}&tz=${waTz()}`); } catch (e) { el.replaceChildren(h('span', { class: 'err' }, e.message)); return; }
    if (WA.chat !== chat) return;
    WA.stats = r; WA.statsChat = chat;
  }
  const ms = r.media_states || {}, onSrv = (ms.downloadable || 0) + (ms.expired || 0);
  const sep = () => h('span', { class: 'wa-strip-sep', 'aria-hidden': 'true' }, '·');
  const items = [];
  if (r.top.length) items.push(h('span', { title: 'Messages per sender in this chat (system rows left out)' }, h('span', { class: 'faint' }, 'Top: '),
    r.top.slice(0, 3).map((x, i) => [i ? ', ' : '', h('button', { class: 'wa-link-btn', title: `${x.name}: ${x.n.toLocaleString()} messages · open their page`, onclick: () => x.jid && go('/wa/person?j=' + enc(x.jid)) }, x.name), ` ${x.n.toLocaleString()}`])));
  items.push(h('span', null, h('span', { class: 'faint' }, 'You: '), r.mine.toLocaleString()));
  items.push(h('span', null, h('span', { class: 'faint' }, 'Media: '), r.media.toLocaleString()));
  items.push(h('span', { title: 'Days with at least one message, in the time zone shown' }, h('span', { class: 'faint' }, 'Active: '), `${r.active_days.toLocaleString()} day${r.active_days === 1 ? '' : 's'}`));
  if (ms.recovered) items.push(h('span', { class: 'wa-ok' }, `${ms.recovered.toLocaleString()} retrieved from WhatsApp`));
  const out = [];
  items.forEach((x, i) => { if (i) out.push(sep()); out.push(x); });
  if (onSrv) out.push(h('button', { class: 'btn small wa-srv-btn', title: 'Media of this chat that is not in the backup but whose download link and key the phone kept. Download them all (WAInsight: Download all missing media).',
    onclick: () => waServerPanelOpen(true) }, svg(ICON.down), `${onSrv.toLocaleString()} on WhatsApp’s server`));
  el.replaceChildren(...out);
}

const WA_TL_KINDS = [['', 'Any kind'], ['media', 'Photos, videos, audio, documents'], ['image', 'Photos'], ['video', 'Videos'], ['audio', 'Audio'], ['document', 'Documents'],
  ['sticker', 'Stickers'], ['view_once', 'View once'], ['link', 'Links'], ['location', 'Locations'], ['contact', 'Contact cards'], ['deleted', 'Deleted'],
  ['call', 'Calls'], ['poll', 'Polls'], ['event', 'Group events'], ['text', 'Text']];
function waTlQs() {
  if (!WA.tl) return '';
  const p = new URLSearchParams(Object.entries(WA.tl).filter(([, v]) => v !== '' && v != null).map(([k, v]) => [k, String(v)]));
  return p.toString() ? '&' + p : '';
}
/* WAInsight's chat filters: a date range, a sender, a kind and "only media not in the backup" narrow the timeline itself;
   View in full context / Back to filtered view switch between the two. */
function waTlBar() {
  const f = WA.tlForm || (WA.tlForm = { from: '', to: '', sender: '', kind: '', media: '' });
  const r = WA.statsChat === WA.chat ? WA.stats : null;
  const c = (WA.chats || []).find(x => x.id === WA.chat) || {};
  const from = h('input', { type: 'date', class: 'input', value: f.from, 'aria-label': 'From date', title: 'From this day', min: c.first_ts ? waDayStr(c.first_ts) : null, max: c.last_ts ? waDayStr(c.last_ts) : null });
  const to = h('input', { type: 'date', class: 'input', value: f.to, 'aria-label': 'To date', title: 'To this day (included)', min: c.first_ts ? waDayStr(c.first_ts) : null, max: c.last_ts ? waDayStr(c.last_ts) : null });
  const senders = r ? [{ jid: r.owner, name: 'You (this phone)' }].concat(r.sender_list).filter(x => x.jid) : [];
  const sender = h('select', { class: 'input', 'aria-label': 'Sender' }, h('option', { value: '' }, 'Anyone'),
    senders.map(x => h('option', { value: x.jid, selected: f.sender === x.jid }, `${x.name}${x.n ? ` (${x.n.toLocaleString()})` : ''}`)));
  const kind = h('select', { class: 'input', 'aria-label': 'Kind of message' }, WA_TL_KINDS.map(([v, l]) => h('option', { value: v, selected: f.kind === v }, l)));
  const media = h('select', { class: 'input', 'aria-label': 'Media file' }, [['', 'Any file state'], ['missing', 'Media not in the backup'], ['server', 'Media on WhatsApp’s server']]
    .map(([v, l]) => h('option', { value: v, selected: f.media === v }, l)));
  const apply = () => {
    Object.assign(f, { from: from.value, to: to.value, sender: sender.value, kind: kind.value, media: media.value });
    const tl = { since: f.from ? waDayTs(f.from) : '', until: f.to ? waDayTs(f.to, true) : '', sender: f.sender, kind: f.kind, media: f.media };
    WA.tl = Object.values(tl).some(v => v !== '') ? tl : null; WA.tlSaved = null;
    waLoad(null).then(() => waTlSync()).catch(e => toast(e.message, true));
  };
  for (const x of [from, to, sender, kind, media]) x.onchange = apply;
  const clear = h('button', { class: 'btn small ghost', title: 'Clear all filters', onclick: () => { WA.tlForm = null; WA.tl = null; WA.tlSaved = null; waLoad(null).then(() => { waTlRedraw(); }); } }, '✕ Clear all');
  const st = h('span', { class: 'wa-tl-st', 'aria-live': 'polite' });
  const back = h('button', { class: 'btn small', hidden: true, title: 'Back to the filtered messages', onclick: () => { const pk = WA.sel; WA.tl = WA.tlSaved; WA.tlSaved = null; waLoad(pk).then(waTlSync); } }, '‹ Back to filtered view');
  const cal = h('a', { class: 'btn small ghost', href: `#/wa/calendar?chat=${WA.chat}`, title: 'Messages per day in this chat' }, wicon('cal'), 'Days');
  const bar = h('div', { class: 'wa-tl', role: 'group', 'aria-label': 'Filter this chat' }, h('span', { class: 'faint' }, 'From'), from, h('span', { class: 'faint' }, 'to'), to, sender, kind, media, cal, clear, back, st);
  bar.sync = () => {
    const on = !!WA.tl;
    clear.hidden = !(on || WA.tlSaved);
    back.hidden = !WA.tlSaved;
    st.textContent = WA.tlSaved ? 'Full chat shown around the message' : on && WA.pos ? `${WA.pos.total.toLocaleString()} of ${(c.count || 0).toLocaleString()} messages match` : '';
  };
  bar.sync();
  return bar;
}
function waTlSync() { if (WA.tlEl && document.body.contains(WA.tlEl)) WA.tlEl.sync(); }
function waTlRedraw() { if (WA.tlEl && document.body.contains(WA.tlEl)) { const n = waTlBar(); WA.tlEl.replaceWith(n); WA.tlEl = n; } }
function waTlToggle(btn) {
  if (WA.tlEl && document.body.contains(WA.tlEl)) { if (!WA.tl && !WA.tlSaved) { WA.tlEl.remove(); WA.tlEl = null; } else WA.tlEl.querySelector('input,select').focus(); }
  else { WA.tlEl = waTlBar(); WA.stripEl.after(WA.tlEl); WA.tlEl.querySelector('input').focus(); }
  if (btn) btn.classList.toggle('on', !!WA.tlEl);
}
function waFullContext(pk) { WA.tlSaved = WA.tl; WA.tl = null; waLoad(pk).then(() => { waTlSync(); const el = WA.scroll.querySelector(`[data-pk="${pk}"]`); if (el) waPulse(el); }); }

/* The floating "date · n / N" pill while scrolling (WAInsight). n counts from the start of the (filtered) chat. */
function waPillWire(scroll) {
  const pill = h('div', { class: 'wa-pill', 'aria-hidden': 'true' });
  WA.thread.append(pill);
  let t;
  scroll.addEventListener('scroll', () => {
    if (!WA.pos || !WA.items.length) return;
    const a = [...scroll.querySelectorAll('.wa-msg')].find(el => el.offsetTop + el.offsetHeight > scroll.scrollTop + 8);
    if (!a) return;
    const i = WA.items.findIndex(x => x.pk === Number(a.dataset.pk));
    if (i < 0) return;
    pill.textContent = `${fmtDay(WA.items[i].ts)} · ${(WA.pos.index + i + 1).toLocaleString()} / ${WA.pos.total.toLocaleString()}`;
    pill.style.top = (scroll.offsetTop + 8) + 'px';
    pill.classList.add('on');
    clearTimeout(t); t = setTimeout(() => pill.classList.remove('on'), 1200);
  }, { passive: true });
}

/* @mentions in message text become links to the person's page (WAInsight shows them as chips). */
function waText(text) {
  const parts = String(text).split(/(@\d{7,15})(?!\d)/);
  if (parts.length === 1) return waHl(text);
  return parts.map((p, i) => i % 2 ? h('button', { class: 'wa-mention', title: 'Open this person’s page', onclick: e => { e.stopPropagation(); go('/wa/person?j=' + enc(p.slice(1) + '@s.whatsapp.net')); } }, p) : waHl(p));
}

// ------------------------------------------------------------------ side panel: media of the chat, server media of the chat
function waMediaPanel() {
  const chat = WA.chat;
  if (WA.mediaEl && WA.mediaChat === chat) return WA.mediaEl;
  const el = h('div', { class: 'wa-info-pad' }, spinner());
  WA.mediaEl = el; WA.mediaChat = chat;
  api.get(`/api/case/wa/media?chat=${chat}&limit=90`).then(r => {
    if (WA.mediaEl !== el) return;
    el.replaceChildren(h('div', { class: 'row', style: 'justify-content:space-between;gap:8px;margin-bottom:8px' }, h('strong', null, `${r.total.toLocaleString()} media`),
      h('a', { class: 'btn small ghost', href: `#/wa/media?chat=${chat}` }, 'Open the gallery')),
    r.items.length ? h('div', { class: 'wa-pgrid' }, r.items.map(m => {
      const pic = ['image', 'sticker', 'gif'].includes(m.kind);
      const src = m.file_id && pic ? `/api/raw/${m.file_id}` : m.rec && pic ? m.rec.url : m.thumb_id ? `/api/raw/${m.thumb_id}` : null;
      return h('button', { class: 'wa-ptile' + (m.state === 'in_backup' || m.state === 'recovered' ? '' : ' miss'), title: `${KIND_LABEL[m.kind] || m.kind} · ${fmtFull(m.ts)} · ${WA_SRV[m.server] || (m.state === 'thumb_only' ? 'thumbnail only' : m.state)}`,
        onclick: () => waJumpTo(m.msg, { select: true }) }, src ? h('img', { src, alt: '', loading: 'lazy' }) : wicon(KIND_ICON[m.kind] || 'doc'));
    })) : h('p', { class: 'muted' }, 'No media in this chat.'),
    r.total > r.items.length ? h('p', { class: 'faint' }, `The newest ${r.items.length}; the gallery has them all.`) : '');
  }).catch(e => el.replaceChildren(h('p', { class: 'err' }, e.message)));
  return el;
}

function waServerPanelOpen(start) { waEnsurePanel(); WA.serverEl = null; WA.serverStart = !!start; waPanelShow('server'); }
function waServerPanel() {
  const chat = WA.chat;
  if (WA.serverEl && WA.serverChat === chat) return WA.serverEl;
  const el = h('div', { class: 'wa-info-pad' }, spinner());
  WA.serverEl = el; WA.serverChat = chat;
  const autostart = WA.serverStart; WA.serverStart = false;
  Promise.all([api.get(`/api/case/wa/recover?view=overview&chat=${chat}`), api.get(`/api/case/wa/recover?chat=${chat}&limit=300`)]).then(([o, r]) => {
    if (WA.serverEl !== el) return;
    const d = (o.detail && o.detail.counts) || {};
    const prog = h('div');
    const list = h('div', { class: 'wa-srv-list' });
    const rows = new Map();
    const drawRow = x => h('div', { class: 'wa-srv-row' },
      h('button', { class: 'wa-link-btn', onclick: () => x.msg && waJumpTo(x.msg, { select: true }) }, `${KIND_LABEL[x.kind] || x.kind} · ${x.ts ? fmtShort(x.ts) : '—'}`),
      h('span', { class: 'faint' }, x.size ? size(x.size) : ''),
      x.recovered ? h('span', { class: 'badge ok' }, 'retrieved') : h('span', { class: x.state === 'expired' ? 'wa-srv-exp' : 'faint' }, x.state === 'expired' ? 'link expired' : 'on server'),
      x.last && x.last.result !== 'recovered' ? h('span', { class: 'wa-srv-last', title: x.last.time || '' }, x.last.result) : null);
    for (const x of r.items) rows.set(x.media_pk, drawRow(x));
    list.replaceChildren(...rows.values());
    const pending = r.items.filter(x => !x.recovered), live = pending.filter(x => x.state !== 'expired');
    const incl = h('input', { type: 'checkbox' });
    const go1 = h('button', { class: 'btn small primary', disabled: !pending.length }, `Download all ${live.length.toLocaleString()}`);
    incl.onchange = () => { go1.textContent = `Download all ${(incl.checked ? pending : live).length.toLocaleString()}`; go1.disabled = !(incl.checked ? pending : live).length; };
    go1.disabled = !live.length;
    const run = async () => {
      go1.disabled = true;
      const bar = waBar(0), msg = h('span', { class: 'muted' }, 'Starting…'), cancel = h('button', { class: 'btn small' }, 'Cancel');
      prog.replaceChildren(h('div', { class: 'wx-prog', style: 'padding:8px 0' }, bar, h('div', { class: 'row', style: 'justify-content:space-between;gap:8px' }, msg, cancel)));
      const got = [];
      try {
        const res = await waServerRun({ chat, include_expired: incl.checked }, {
          onTick: j => { bar.set(j.progress); msg.textContent = j.message || ''; if (!cancel.onclick) cancel.onclick = () => api.post(`/api/jobs/${j.id}/cancel`, {}).catch(() => {}); },
          onItem: x => { got.push(x.msg); const row = rows.get(x.media_pk); if (row) row.replaceWith(rows.set(x.media_pk, h('div', { class: 'wa-srv-row' }, h('span', null, `${KIND_LABEL[x.kind] || x.kind} #${x.media_pk}`),
            x.result === 'recovered' ? h('span', { class: 'badge ok', title: 'SHA-256 ' + x.sha256 }, 'retrieved') : h('span', { class: 'wa-srv-last' }, x.result))).get(x.media_pk)); } });
        if (!res) { prog.replaceChildren(); go1.disabled = false; return; }
        prog.replaceChildren(h('p', { style: 'margin:6px 0' }, h('strong', null, 'Done: '), waServerSummary(res), '.'));
        WA.serverEl = null;
        await waRefreshItems(got.filter(Boolean).slice(0, 60));
      } catch (e) { prog.replaceChildren(h('p', { class: 'err' }, e.message)); go1.disabled = false; }
    };
    go1.onclick = run;
    const cell = k => h('td', { class: 'num' }, (d[k] || 0).toLocaleString());
    el.replaceChildren(h('h3', null, 'Media from WhatsApp’s server'),
      o.demo ? h('p', { class: 'faint' }, 'Demo case: the server is simulated; nothing leaves this computer.') : null,
      h('table', { class: 'table wa-srv-t' }, h('tbody', null, ['in_backup', 'recovered', 'downloadable', 'expired', 'no_key', 'no_url'].map(k => h('tr', null, h('td', null, WA_SRV[k]), cell(k))))),
      pending.length ? h('div', { class: 'wa-srv-go' }, go1, h('label', { class: 'wx-opt', title: 'Links whose expiry (oe=) has passed usually fail; try them anyway' }, incl, ' include expired links')) : h('p', { class: 'muted' }, 'Nothing left to download for this chat.'),
      prog, r.items.length ? [h('h4', null, 'Files'), list] : null,
      h('p', { class: 'faint', style: 'margin-top:10px' }, 'Files go to recovered\\whatsapp in the case folder, never into the evidence. Each attempt is in the audit log with the SHA-256 of what came back.'),
      h('a', { class: 'btn small ghost', href: '#/wa/recover' }, 'Every chat'));
    if (autostart && live.length) run();
  }).catch(e => el.replaceChildren(h('p', { class: 'err' }, e.message)));
  return el;
}

// ------------------------------------------------------------------ Media from WhatsApp's server: the page
async function waRecover(body) {
  const f = WA.recF || (WA.recF = { kind: '', scope: '', mine: '', q: '', chat: null });
  const page = h('div', { class: 'page wa-page' });
  body.append(page);
  const legend = h('div', { class: 'wa-rec-legend' }), chips = h('div', { class: 'chips' }), table = h('div'), detail = h('div'), files = h('div'), prog = h('div');
  const incl = h('input', { type: 'checkbox' });
  const goAll = h('button', { class: 'btn primary' }, 'Download all matching');
  const retry = h('button', { class: 'btn', hidden: true }, 'Retry the failed ones');
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Filter chats', value: f.q, 'aria-label': 'Filter chats by name' });
  const sel = (key, opts, label) => h('select', { class: 'input', style: 'width:auto', 'aria-label': label, onchange: e => { f[key] = e.target.value; load(); } },
    opts.map(([v, l]) => h('option', { value: v, selected: f[key] === v }, l)));
  const qs = extra => new URLSearchParams(Object.entries({ kind: f.kind, scope: f.scope, mine: f.mine, ...extra }).filter(([, v]) => v !== '' && v != null).map(([k, v]) => [k, String(v)]));
  const bars = c => {
    const t = c.total || 1;
    return h('div', { class: 'wa-rec-bar', role: 'img', 'aria-label': ['in_backup', 'recovered', 'downloadable', 'expired', 'no_key', 'no_url'].map(k => `${WA_SRV[k]} ${c.counts[k]}`).join(', ') },
      ['in_backup', 'recovered', 'downloadable', 'expired', 'no_key', 'no_url'].map(k => c.counts[k] ? h('span', { class: 'seg ' + k, style: `width:${c.counts[k] / t * 100}%` }) : null));
  };
  let o = null;
  const run = async (body2, label) => {
    goAll.disabled = retry.disabled = true;
    const bar = waBar(0), msg = h('span', { class: 'muted' }, 'Starting…'), cancel = h('button', { class: 'btn small' }, 'Cancel');
    const log = h('div', { class: 'wa-rec-log', 'aria-live': 'polite' });
    prog.replaceChildren(h('div', { class: 'panel', style: 'padding:10px 12px;margin:10px 0' }, h('strong', null, label), h('div', { class: 'wx-prog', style: 'padding:6px 0' }, bar,
      h('div', { class: 'row', style: 'justify-content:space-between;gap:8px' }, msg, cancel)), log));
    try {
      const res = await waServerRun(body2, {
        onTick: j => { bar.set(j.progress); msg.textContent = j.message || ''; if (!cancel.onclick) cancel.onclick = () => api.post(`/api/jobs/${j.id}/cancel`, {}).catch(() => {}); },
        onItem: x => log.prepend(h('div', { class: 'wa-rec-li' }, h('span', { class: x.result === 'recovered' ? 'badge ok' : 'badge bad' }, x.result === 'recovered' ? 'retrieved' : 'not retrieved'),
          ` ${KIND_LABEL[x.kind] || x.kind} #${x.media_pk} · ${x.chat || ''}`, x.result !== 'recovered' ? h('span', { class: 'faint' }, ` · ${x.result}`) : '',
          x.sha256 ? h('span', { class: 'mono faint' }, ` · SHA-256 ${x.sha256.slice(0, 16)}…`) : '')) });
      if (!res) { prog.replaceChildren(); return; }
      cancel.remove();
      msg.replaceChildren(h('strong', null, 'Done: '), waServerSummary(res), '. Files are in ', h('span', { class: 'mono' }, 'recovered\\whatsapp'), ' in the case folder; every attempt is in its log.csv and in the audit log.');
      await load(true);
    } catch (e) { msg.textContent = e.message; }
    finally { goAll.disabled = retry.disabled = false; }
  };
  goAll.onclick = () => run({ ...Object.fromEntries(qs()), include_expired: incl.checked }, 'Downloading every matching file');
  retry.onclick = () => run({ ...Object.fromEntries(qs()), failed_only: true, include_expired: true }, 'Trying the failed ones again');
  const drawFiles = async () => {
    files.replaceChildren(spinner());
    let r;
    try { r = await api.get('/api/case/wa/recover?' + qs({ chat: f.chat, limit: 500 })); } catch (e) { files.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
    const one = (x, b) => waServerOne({ pk: x.media_pk }, b, () => load(true));
    files.replaceChildren(h('h3', { class: 'wa-h', style: 'margin-top:14px' }, f.chat ? `Files in ${(o.detail && o.detail.name) || 'this chat'}` : 'Files'),
      waTable([
        { key: 'ts', label: 'When', date: true, cell: x => h('div', { style: 'min-width:120px' }, x.ts ? fmtFull(x.ts) : '—') },
        { key: 'chat_name', label: 'Chat', cell: x => x.chat_name || (x.no_message ? h('span', { class: 'faint' }, 'no message row') : '—') },
        { key: 'kind', label: 'Kind', cell: x => [KIND_LABEL[x.kind] || x.kind, x.view_once ? h('span', { class: 'badge warn', style: 'margin-left:4px' }, 'view once') : null, x.thumb ? h('span', { class: 'faint' }, ' · thumbnail in backup') : null] },
        { key: 'name', label: 'Name', cell: x => h('span', { class: 'mono', style: 'font-size:12px;overflow-wrap:anywhere' }, x.title || x.name || '') },
        { key: 'size', label: 'Size', num: true, cell: x => x.size ? size(x.size) : '—' },
        { key: 'state', label: 'Link', cell: x => x.recovered ? h('span', { class: 'badge ok' }, 'retrieved') : x.state === 'expired' ? h('span', { class: 'wa-srv-exp', title: x.expires ? 'oe= ' + fmtFull(x.expires) : null }, 'expired') : h('span', { title: x.expires ? 'valid until ' + fmtFull(x.expires) : 'the link does not say when it expires' }, 'on server') },
        { key: 'last', label: 'Last try', sort: x => x.last ? x.last.time : '', cell: x => x.last ? h('span', { class: x.last.result === 'recovered' ? '' : 'wa-srv-last', title: x.last.time || '' }, waResultText(x.last)) : h('span', { class: 'faint' }, 'not tried') },
        { key: 'act', label: '', sortable: false, cell: x => x.recovered ? h('a', { class: 'btn small ghost', href: `/api/raw/wa-recovered/${x.media_pk}`, target: '_blank', rel: 'noopener' }, 'Open')
          : (() => { const b = h('button', { class: 'btn small', onclick: () => one(x, b) }, x.last ? 'Try again' : x.state === 'expired' ? 'Try anyway' : 'Download'); return b; })() },
      ], r.items, { sortKey: 'ts', onRow: x => x.msg && x.chat != null && waGoChat(x.chat, x.msg), empty: 'No files match.' }),
      r.total > r.items.length ? h('p', { class: 'faint' }, `Showing ${r.items.length.toLocaleString()} of ${r.total.toLocaleString()}; Download all matching covers every one.`) : '');
  };
  const drawDetail = () => {
    if (!f.chat || !o.detail) { detail.replaceChildren(); return; }
    const dd = o.detail;
    const live = (dd.counts.downloadable || 0) + (dd.counts.expired || 0);
    detail.replaceChildren(h('section', { class: 'panel', style: 'padding:10px 12px;margin-top:12px' },
      h('div', { class: 'row', style: 'justify-content:space-between;gap:8px;flex-wrap:wrap' }, h('h3', { style: 'margin:0' }, dd.name || 'Chat'),
        h('div', { class: 'row', style: 'gap:6px' }, h('button', { class: 'btn small', onclick: () => waGoChat(dd.chat) }, 'Open chat'),
          live ? h('button', { class: 'btn small primary', onclick: () => run({ ...Object.fromEntries(qs()), chat: dd.chat, include_expired: incl.checked }, `Downloading for ${dd.name}`) }, 'Download all for this chat') : null,
          h('button', { class: 'btn small ghost', onclick: () => { f.chat = null; drawAll(); } }, '✕'))),
      waTable([{ key: 'k', label: 'Type', cell: x => x.k === 'view_once' ? 'View once' : KIND_LABEL[x.k] || x.k },
        ...['in_backup', 'recovered', 'downloadable', 'expired', 'no_key', 'no_url'].map(k => ({ key: k, label: WA_SRV[k], num: true }))],
      Object.entries(dd.by_kind).map(([k, v]) => ({ k, ...v })), { sortKey: 'downloadable' })));
  };
  const drawAll = () => {
    const t = o.totals;
    legend.replaceChildren(...['in_backup', 'recovered', 'downloadable', 'expired', 'no_key', 'no_url'].map(k => h('span', { class: 'wa-rec-k' }, h('span', { class: 'sw ' + k }), `${WA_SRV[k]} `, h('strong', null, (t[k] || 0).toLocaleString()))));
    const kinds = [['', 'All']].concat(Object.keys(o.kinds).sort().map(k => [k, k === 'view_once' ? 'View once' : (KIND_LABEL[k] || k) + (k === 'audio' ? '' : 's')]));
    chips.replaceChildren(...kinds.map(([k, l]) => h('button', { class: 'chip', 'aria-pressed': String(f.kind === k), onclick: () => { f.kind = k; load(); } }, l, h('span', { class: 'faint' }, ' ' + (k ? o.kinds[k] : t.total).toLocaleString()))));
    const q = qi.value.trim().toLowerCase(); f.q = qi.value;
    const rows = o.chats.filter(c => !q || (c.name || '').toLowerCase().includes(q));
    table.replaceChildren(waTable([
      { key: 'name', label: 'Chat', cell: c => h('span', { style: 'font-weight:600' }, c.name || '—', c.kind === 'group' ? h('span', { class: 'badge dim', style: 'margin-left:6px' }, 'group') : null) },
      { key: 'total', label: 'Media', num: true },
      { key: 'bar', label: 'Where the files are', sortable: false, cell: bars },
      { key: 'dl', label: 'On server', num: true, sort: c => c.counts.downloadable, cell: c => (c.counts.downloadable || 0).toLocaleString() },
      { key: 'ex', label: 'Expired', num: true, sort: c => c.counts.expired, cell: c => (c.counts.expired || 0).toLocaleString() },
      { key: 'rc', label: 'Retrieved', num: true, sort: c => c.counts.recovered, cell: c => (c.counts.recovered || 0).toLocaleString() },
    ], rows, { sortKey: 'dl', onRow: c => { f.chat = c.chat; load(); }, rowClass: c => c.chat === f.chat ? 'on' : '', empty: 'No chats match.' }));
    const pend = t.downloadable + (incl.checked ? t.expired : 0);
    goAll.textContent = pend ? `Download all ${pend.toLocaleString()} matching` : 'Nothing left to download';
    goAll.disabled = !pend || !!WA.serverJob;
    retry.hidden = !o.failed; retry.textContent = `Retry the ${o.failed.toLocaleString()} failed`;
    drawDetail(); drawFiles();
  };
  const load = async (keep) => {
    if (!keep) table.replaceChildren(spinner());
    try { o = await api.get('/api/case/wa/recover?' + qs({ view: 'overview', chat: f.chat })); } catch (e) { table.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
    WA.demo = o.demo; WA.demoCase = waCaseKey();
    drawAll();
  };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(drawAll, 120); });
  incl.onchange = () => drawAll();
  page.append(waPageHead('Media from WhatsApp’s server',
    'For a photo, video, voice note or document that is not in the backup, the phone often still holds the file’s download link and its decryption key. Orchard downloads the encrypted file from WhatsApp’s media server, checks it against the key (a wrong or altered file is rejected) and decrypts it. Links carry an expiry time; WhatsApp usually stops serving a file after it. Deleted messages are not kept on WhatsApp’s servers and cannot be retrieved this way.'),
  h('div', { class: 'warn-box', style: 'margin:0 0 12px;max-width:980px' }, h('p', { style: 'margin:0' }, h('strong', null, 'This reaches outside the phone. '),
    'Orchard asks you once per case to confirm that your legal authority covers retrieving data from WhatsApp’s servers, and records your reference with every request. Retrieved files are saved in recovered\\whatsapp in the case folder, never in the evidence.')),
  legend, h('div', { class: 'wa-toolbar' }, qi, sel('scope', [['', 'People and groups'], ['people', 'People only'], ['groups', 'Groups only']], 'Chats'),
    sel('mine', [['', 'Sent and received'], ['mine', 'Sent from this phone'], ['others', 'Received']], 'Sender')), chips,
  h('div', { class: 'row', style: 'gap:10px;align-items:center;margin:10px 0;flex-wrap:wrap' }, goAll, retry,
    h('label', { class: 'wx-opt', title: 'Links whose expiry time has passed usually fail; include them anyway' }, incl, ' Include links that have expired')), prog, table, detail, files);
  await load();
}

// ------------------------------------------------------------------ person page (WAInsight: contact detail)
async function waPerson(body, params) {
  const jid = params.get('j') || '';
  const page = h('div', { class: 'page wa-page' }, spinner());
  body.append(page);
  let r;
  try { r = await api.get('/api/case/wa/x/person?j=' + enc(jid)); } catch (e) { page.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
  if (!WA.chats) { try { WA.chats = (await api.get('/api/case/wa/chats')).items; } catch { WA.chats = []; } }
  const kv = (k, v) => v == null || v === '' ? null : [h('dt', null, k), h('dd', null, v)];
  const plat = Object.entries(r.platforms || {}).sort((a, b) => b[1] - a[1]);
  const pTotal = plat.reduce((a, [, n]) => a + n, 0);
  page.replaceChildren(
    h('div', { class: 'wa-person-head' }, waAvatar({ ...r, initials: initials(r.name) }, 'lg'),
      h('div', { style: 'min-width:0;flex:1' }, h('h2', { style: 'margin:0;overflow-wrap:anywhere' }, r.name, r.blocked ? h('span', { class: 'badge bad', style: 'margin-left:8px' }, 'blocked') : null),
        h('div', { class: 'mono faint' }, r.jid), r.number && r.number !== r.name ? h('div', { class: 'mono' }, r.number) : null),
      h('div', { class: 'row', style: 'gap:6px;flex-wrap:wrap' },
        r.direct ? h('button', { class: 'btn small primary', onclick: () => waGoChat(r.direct.chat) }, wicon('chat'), 'Open direct chat') : null,
        h('button', { class: 'btn small ghost', onclick: () => waCopyText(r.jid, 'JID copied') }, 'Copy JID'),
        !r.me ? h('button', { class: 'btn small ghost', onclick: () => waReportDialog({ jid: r.jid, name: r.name }) }, wicon('doc'), 'Report') : null,
        r.direct ? h('button', { class: 'btn small ghost', title: 'Export the direct chat through the Export centre', onclick: () => waExportChats([r.jid], r.name) }, svg(ICON.down), 'Export') : null,
        h('a', { class: 'btn small ghost', href: `#/wa/search?q=&sender=${enc(r.jid)}`, title: 'Every message they sent, with filters' }, wicon('search'), 'Their messages'))),
    h('div', { class: 'wa-person-grid' },
      h('section', { class: 'panel', style: 'padding:12px 14px' }, h('h3', { class: 'wa-h', style: 'margin-top:0' }, 'Identity'),
        h('dl', { class: 'kv' }, kv('Address book', r.address_book), kv('WhatsApp name', r.wa_name), kv('Push name', r.push_name ? `~${r.push_name} (set by them)` : null),
          kv('Name shown', `${r.name}${r.name_source ? ' · from ' + r.name_source : ''}`), kv('Messages', `${(r.messages || 0).toLocaleString()} sent by ${r.me ? 'this phone' : 'them'}`),
          kv('First', r.first ? fmtFull(r.first) : null), kv('Last', r.last ? fmtFull(r.last) : null),
          r.direct ? kv('Direct chat', `${r.direct.sent.toLocaleString()} sent · ${r.direct.received.toLocaleString()} received${r.direct.first ? ` · ${fmtShort(r.direct.first)} to ${fmtShort(r.direct.last)}` : ''}`) : null)),
      h('section', { class: 'panel', style: 'padding:12px 14px' }, h('h3', { class: 'wa-h', style: 'margin-top:0' }, 'Likely WhatsApp clients'),
        h('p', { class: 'faint', style: 'margin:0 0 8px;font-size:12.5px' }, 'Read from the shape of each message ID (', r.platform_source, '). A likelihood, not a fact.'),
        plat.length ? h('dl', { class: 'kv' }, plat.map(([k, n]) => [h('dt', null, k), h('dd', null, `${n.toLocaleString()} message${n === 1 ? '' : 's'} (${Math.round(n / pTotal * 100)}%)`)])) : h('p', { class: 'muted' }, 'No messages to read.'),
        Object.keys(r.kinds || {}).length ? [h('h4', null, 'What they sent'), h('div', { class: 'chips' }, Object.entries(r.kinds).sort((a, b) => b[1] - a[1]).map(([k, n]) => h('span', { class: 'chip', 'aria-pressed': 'false' }, KIND_LABEL[k] || k, h('span', { class: 'faint' }, ' ' + n.toLocaleString()))))] : null)),
    h('h3', { class: 'wa-h' }, `Groups in common (${r.groups.length})`),
    waTable([{ key: 'name', label: 'Group' }, { key: 'admin', label: 'Role', cell: g => [g.admin ? h('span', { class: 'badge warn' }, 'admin') : 'member', g.active === false ? h('span', { class: 'badge dim', style: 'margin-left:6px' }, 'left') : null] },
      { key: 'messages', label: 'Their messages', num: true }, { key: 'last', label: 'Active', date: true, cell: g => g.first ? h('span', { class: 'faint nowrap' }, `${fmtShort(g.first)} to ${fmtShort(g.last)}`) : '—' }],
    r.groups, { sortKey: 'messages', onRow: g => waGoChat(g.chat), empty: 'No groups in common in this database.' }),
    h('h3', { class: 'wa-h' }, `Calls (${r.calls.filter(c => !c.error).length})`),
    r.calls.length && r.calls[0].error ? h('p', { class: 'muted' }, 'Calls could not be read: ' + r.calls[0].error) :
      waTable([{ key: 'ts', label: 'When', date: true, cell: x => fmtFull(x.ts) },
        { key: 'direction', label: 'Direction', cell: x => x.direction === 'in' ? 'Incoming' : x.direction === 'out' ? 'Outgoing' : x.direction || '—' },
        { key: 'duration', label: 'Duration', num: true, cell: x => x.duration == null ? '—' : `${Math.round(x.duration)} s` },
        { key: 'video', label: 'Type', cell: x => x.video == null ? '—' : x.video ? 'Video' : 'Voice' }, { key: 'source', label: 'Source' }],
      r.calls, { sortKey: 'ts', empty: 'No calls with them in this case.' }));
}

// ------------------------------------------------------------------ system events (WAInsight: System Events)
async function waEvents(body, params) {
  const f = { chat: params.get('chat') || '', kind: params.get('kind') || '', code: '', q: '' };
  const page = h('div', { class: 'page wa-page' });
  body.append(page);
  if (!WA.chats) { try { WA.chats = (await api.get('/api/case/wa/chats')).items; } catch { WA.chats = []; } }
  const out = h('div'), chips = h('div', { class: 'chips' }), more = h('button', { class: 'btn', hidden: true });
  const chatSel = h('select', { class: 'input', style: 'width:auto;max-width:260px', 'aria-label': 'Chat' }, h('option', { value: '' }, 'Every chat'),
    WA.chats.filter(c => c.kind === 'group' || c.n_deleted || true).map(c => h('option', { value: String(c.id), selected: f.chat === String(c.id) }, c.name)));
  const qi = h('input', { class: 'input', type: 'search', placeholder: 'Search the stored text', 'aria-label': 'Search events' });
  const codeSel = h('select', { class: 'input', style: 'width:auto', 'aria-label': 'Event code' });
  let items = [], total = 0, tok = 0;
  const load = async (reset) => {
    const my = ++tok;
    const p = new URLSearchParams(Object.entries({ ...f, offset: reset ? 0 : items.length, limit: 300 }).filter(([, v]) => v !== '' && v != null).map(([k, v]) => [k, String(v)]));
    let r;
    try { r = await api.get('/api/case/wa/x/events?' + p); } catch (e) { out.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
    if (my !== tok) return;
    items = reset ? r.items : items.concat(r.items); total = r.total;
    chips.replaceChildren(h('button', { class: 'chip', 'aria-pressed': String(!f.kind), onclick: () => { f.kind = ''; load(true); } }, 'All', h('span', { class: 'faint' }, ' ' + Object.values(r.facets.kinds).reduce((a, n) => a + n, 0).toLocaleString())),
      ...Object.entries(r.facets.kinds).sort((a, b) => b[1] - a[1]).map(([k, n]) => h('button', { class: 'chip', 'aria-pressed': String(f.kind === k), onclick: () => { f.kind = f.kind === k ? '' : k; load(true); } }, KIND_LABEL[k] || k, h('span', { class: 'faint' }, ' ' + n.toLocaleString()))));
    codeSel.replaceChildren(h('option', { value: '' }, 'Any event code'), ...Object.entries(r.facets.codes).map(([c, n]) => h('option', { value: c, selected: f.code === c }, `Code ${c} (${n.toLocaleString()})`)));
    codeSel.hidden = !Object.keys(r.facets.codes).length;
    out.replaceChildren(h('p', { class: 'muted', style: 'margin:0 0 8px' }, `${items.length.toLocaleString()} of ${total.toLocaleString()}`),
      waTable([
        { key: 'ts', label: 'When', date: true, cell: x => h('span', { class: 'nowrap' }, fmtFull(x.ts)) },
        { key: 'chat_name', label: 'Chat' },
        { key: 'label', label: 'Kind', cell: x => [x.label, x.code != null ? h('span', { class: 'mono faint', title: 'ZGROUPEVENTTYPE as stored; iOS keeps no table of their meanings' }, ` code ${x.code}`) : null] },
        { key: 'actor', label: 'By' },
        { key: 'text', label: 'What is stored', cell: x => x.desc ? h('span', { title: 'WhatsApp-Chat-Exporter: a type 6 row whose ZTEXT is not a number is a subject change' }, x.desc) : x.text == null ? h('span', { class: 'faint' }, 'empty') : h('span', { style: 'overflow-wrap:anywhere' }, x.text) },
        { key: 'pk', label: 'Row', num: true, cell: x => h('span', { class: 'mono faint' }, '#' + x.pk) },
      ], items, { sortKey: 'ts', onRow: x => waGoChat(x.chat, x.pk), empty: 'No events match.',
        onMenu: (e, x) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(x.chat, x.pk) }, { label: 'Copy who did it', disabled: !x.actor, run: () => waCopyText(`${x.actor}${x.actor_jid ? ' ' + x.actor_jid : ''}`) },
          { label: 'Copy what is stored', disabled: x.text == null && !x.desc, run: () => waCopyText(x.desc || String(x.text)) },
          { label: 'Copy the row', run: () => waCopyText(`ZWAMESSAGE Z_PK ${x.pk} · type ${x.type}${x.code != null ? ' · ZGROUPEVENTTYPE ' + x.code : ''} · ${fmtFull(x.ts)} · ${x.chat_name} · ${x.text == null ? '' : x.text}`) }]) }));
    more.hidden = items.length >= total; more.textContent = `Load more (${(total - items.length).toLocaleString()} left)`;
  };
  more.onclick = () => load(false);
  chatSel.onchange = () => { f.chat = chatSel.value; load(true); };
  codeSel.onchange = () => { f.code = codeSel.value; load(true); };
  let t; qi.addEventListener('input', () => { clearTimeout(t); t = setTimeout(() => { f.q = qi.value.trim(); load(true); }, 250); });
  page.append(waPageHead('System events', 'Group events, system messages, calls, polls and other rows that are not chat text, newest first. Codes whose meaning is not published are shown as stored; open a row to read it in its chat.',
    h('a', { class: 'btn small ghost', href: '#/wa/groups' }, 'Groups')),
    h('div', { class: 'wa-toolbar' }, qi, chatSel, codeSel), chips, h('div', { style: 'height:8px' }), out, h('div', { style: 'margin-top:12px' }, more));
  await load(true);
}

// ------------------------------------------------------------------ bookmarked messages (WAInsight: Tagged)
async function waTagged(body) {
  const page = h('div', { class: 'page wa-page' }, spinner());
  body.append(page);
  const draw = async () => {
    let r;
    try { r = await api.get('/api/case/wa/x/tagged'); } catch (e) { page.replaceChildren(h('p', { class: 'err' }, e.message)); return; }
    const note = x => {
      const inp = h('input', { class: 'input', value: x.note, placeholder: 'Add a note', 'aria-label': 'Note' });
      const save = async () => { if (inp.value === x.note) return; try { await api.post('/api/case/bookmarks', { kind: 'message', ref: x.ref, note: inp.value }); x.note = inp.value; toast('Note saved'); } catch (e) { toast(e.message, true); } };
      inp.addEventListener('change', save); inp.addEventListener('keydown', e => { if (e.key === 'Enter') inp.blur(); });
      return inp;
    };
    const remove = async x => { try { await api.del(`/api/case/bookmarks/message/${x.ref}`); toast('Bookmark removed'); refreshStatus(); draw(); } catch (e) { toast(e.message, true); } };
    page.replaceChildren(waPageHead('Bookmarked messages', 'WhatsApp messages bookmarked in this case for the report, with your notes. Bookmarks are kept in the case, never in the evidence. Export them, with the days around them, from Export chats.',
      h('a', { class: 'btn small ghost', href: '#/review' }, 'Every bookmark in the case')),
    waTable([
      { key: 'ts', label: 'When', date: true, cell: x => h('span', { class: 'nowrap' }, fmtFull(x.ts)) },
      { key: 'chat_name', label: 'Chat' },
      { key: 'sender', label: 'Sender' },
      { key: 'text', label: 'Message', cell: x => h('span', { style: 'overflow-wrap:anywhere' }, x.text || KIND_LABEL[x.kind] || '') },
      { key: 'tag', label: 'Tag', cell: x => x.tag ? h('span', { class: 'badge warn' }, x.tag) : h('span', { class: 'faint' }, '—') },
      { key: 'note', label: 'Note', sortable: false, cell: note },
      { key: 'act', label: '', sortable: false, cell: x => h('button', { class: 'btn small ghost', title: 'Remove the bookmark', onclick: () => remove(x) }, 'Remove') },
    ], r.items, { sortKey: 'ts', onRow: x => waGoChat(x.chat, x.pk), empty: 'No WhatsApp message is bookmarked yet. Right-click a message and choose Bookmark for the report.',
      onMenu: (e, x) => waMenu(e, [{ label: 'Go to the message', run: () => waGoChat(x.chat, x.pk) }, { label: 'Copy the message', run: () => waCopyText(`[${fmtFull(x.ts)}] ${x.sender}: ${x.text || ''}`) },
        { label: 'Sender’s page', disabled: !x.sender_jid, run: () => go('/wa/person?j=' + enc(x.sender_jid)) }, '-', { label: 'Remove the bookmark', run: () => remove(x) }]) }));
  };
  await draw();
}

// ------------------------------------------------------------------ keyboard on every WhatsApp page (WAInsight's global keys)
document.addEventListener('keydown', e => {
  if (!location.hash.startsWith('#/wa') || !$('#overlay').hidden || WA.menu) return;
  const k = e.key, ctrl = (e.ctrlKey || e.metaKey) && !e.altKey;
  const chatOpen = WA.scroll && document.body.contains(WA.scroll);
  const field = e.target.closest && e.target.closest('input, textarea, select');
  if (ctrl && !e.shiftKey && k.toLowerCase() === 'd') { e.preventDefault(); go('/wa/overview'); return; }
  if (chatOpen) return;  // the chat has its own keys (wa.js)
  if (ctrl && k.toLowerCase() === 'f') {
    const inp = document.querySelector('.wa-body input[type=search]') || document.querySelector('.wa-search');
    if (inp) { e.preventDefault(); inp.focus(); inp.select(); }
    return;
  }
  if (k === 'Escape' && !field && !/^#\/wa\/chats?(\/|\?|$)/.test(location.hash)) { e.preventDefault(); go('/wa/chats'); }
});

// ------------------------------------------------------------------ chat list as a table (WAInsight: List / Table view)
function waChatTable() {
  if (!WA.thread) return;
  WA.scroll = null;
  const items = WA.listItems || WA.chats || [];
  WA.thread.replaceChildren(h('div', { class: 'wa-ctable' },
    h('div', { class: 'row', style: 'justify-content:space-between;gap:8px;margin-bottom:8px' }, h('strong', null, `${items.length.toLocaleString()} chats, as filtered in the list`),
      h('button', { class: 'btn small ghost', onclick: () => { WA.chatTable = false; const b = document.querySelector('.wa-list-head [aria-label="Table view"]'); if (b) { b.classList.remove('on'); b.setAttribute('aria-pressed', 'false'); } if (WA.chat) waOpenChat(WA.chat, null, false); } }, '✕ Close the table')),
    waTable([
      { key: 'name', label: 'Chat', cell: c => h('span', { style: 'font-weight:600' }, c.name, c.kind !== 'individual' ? h('span', { class: 'badge dim', style: 'margin-left:6px' }, c.kind) : null) },
      { key: 'count', label: 'Messages', num: true, cell: c => (c.count || 0).toLocaleString() },
      { key: 'n_media', label: 'Media', num: true }, { key: 'n_docs', label: 'Docs', num: true }, { key: 'n_links', label: 'Links', num: true },
      { key: 'n_deleted', label: 'Deleted', num: true }, { key: 'unread', label: 'Unread', num: true },
      { key: 'first_ts', label: 'First', date: true, cell: c => h('span', { class: 'nowrap faint' }, c.first_ts ? fmtShort(c.first_ts) : '—') },
      { key: 'last_ts', label: 'Last', date: true, cell: c => h('span', { class: 'nowrap' }, c.last_ts ? fmtShort(c.last_ts) : '—') },
    ], items, { sortKey: 'last_ts', onRow: c => { WA.chatTable = false; WA.inPlace = true; waGoChat(c.id); }, empty: 'No chats match.',
      onMenu: (e, c) => waMenu(e, [{ label: 'Open', run: () => { WA.chatTable = false; waGoChat(c.id); } }, c.jid ? { label: 'Copy JID', run: () => waCopyText(c.jid) } : null,
        c.kind === 'individual' ? { label: 'Profile', run: () => go('/wa/person?j=' + enc(c.jid)) } : null, { label: 'Export', run: () => waExportDialog(c.id) }]) })));
}

// ------------------------------------------------------------------ exports through the Export centre (export.py)
/* WAInsight's per-page export buttons, run by the Export centre so every file is hashed and logged like any other export. */
async function waConvIds(jids) {
  if (!WA.convs || WA.convsCase !== waCaseKey()) { WA.convs = (await api.get('/api/case/export/options')).chats; WA.convsCase = waCaseKey(); }
  const want = new Set(jids.filter(Boolean));
  return WA.convs.filter(c => /^WhatsApp/.test(c.app) && want.has(c.ident)).map(c => c.id);
}
async function waExportCentre(spec, title) {
  const ov = $('#overlay');
  const bar = waBar(0), msg = h('p', { class: 'muted wx-note' }, 'Starting…');
  const onKey = e => { if (e.key === 'Escape') close(); };
  const close = () => { ov.hidden = true; ov.replaceChildren(); document.removeEventListener('keydown', onKey); };
  document.addEventListener('keydown', onKey);
  ov.replaceChildren(h('div', { class: 'palette wx', role: 'dialog', 'aria-modal': 'true', 'aria-label': title }, h('div', { class: 'wx-body' },
    h('div', { class: 'wx-head' }, h('h2', null, title), h('p', { class: 'muted' }, 'Made by the Export centre: every file gets a SHA-256 and the export is recorded in the audit log.')),
    h('div', { class: 'wx-prog', style: 'padding:6px 0' }, bar), msg,
    h('div', { class: 'wx-foot' }, h('a', { class: 'btn ghost', href: '#/export', onclick: close }, 'Export centre'), h('button', { class: 'btn', style: 'margin-left:auto', onclick: close }, 'Close')))));
  ov.hidden = false;
  ov.onclick = e => { if (e.target === ov) close(); };
  try {
    const st = await api.post('/api/case/export', { scope_mode: 'chosen', ...spec });
    const j = await waJob(st.job, x => { bar.set(x.progress); msg.textContent = x.message || ''; });
    if (j.status !== 'done') throw new Error(j.error || 'Stopped');
    const r = j.result;
    bar.set(1);
    msg.replaceChildren(`Saved in the case folder as ${String(r.folder || '').replace(/\//g, '\\')}. `,
      r.open ? h('a', { href: '/api/export/f/' + String(r.open).split('/').map(enc).join('/'), target: '_blank', rel: 'noopener' }, 'Open the report') : '');
  } catch (e) { msg.textContent = e.message; }
}
async function waExportChats(jids, name, formats) {
  let ids;
  try { ids = await waConvIds(jids); } catch (e) { toast(e.message, true); return; }
  if (!ids.length) { toast('There is no chat to export for this.', true); return; }
  waExportCentre({ scopes: ['whatsapp'], chats: ids, formats: formats || ['html', 'wa_chats', 'xlsx'], media: true, name }, `Export: ${name}`);
}
