"""Per-person and per-group WhatsApp reports: one static HTML page that prints cleanly to PDF.

Every number comes from the chat database (and, for calls, the call logs), with the source database,
its SHA-256 and the time of generation printed at the end. The examiner picks the sections.
"""
from __future__ import annotations

import html

from .parsers.common import norm_identifier
from .util import iso, now_iso, safe_component
from .wa import MAC_EPOCH, TYPE_LABEL, TYPES, fmt_number, mac_to_unix, message_metadata

PERSON_SECTIONS = [("summary", "Identity"), ("activity", "Activity by month"), ("groups", "Groups in common"),
                   ("media", "Media exchanged"), ("calls", "Calls"), ("deleted", "Deleted messages"),
                   ("locations", "Locations"), ("documents", "Documents"), ("reactions", "Reactions"),
                   ("forwards", "Forwarded messages")]
GROUP_SECTIONS = [("summary", "Group"), ("members", "Members"), ("activity", "Activity by month"),
                  ("senders", "Top senders"), ("media", "Media"), ("deleted", "Deleted messages"),
                  ("locations", "Locations"), ("documents", "Documents"), ("former", "Former members"),
                  ("reactions", "Reactions"), ("forwards", "Forwarded messages")]

CSS = """
*{box-sizing:border-box} body{margin:0;font:13.5px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;color:#1d232b;background:#fff}
main{max-width:980px;margin:0 auto;padding:28px 32px 48px}
h1{font-size:22px;margin:0 0 2px} h2{font-size:15px;margin:26px 0 8px;padding-bottom:4px;border-bottom:1px solid #d8dde3}
.sub{color:#5d6773;margin:0 0 4px} table{border-collapse:collapse;width:100%;margin:4px 0}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid #e7eaee;vertical-align:top} th{color:#5d6773;font-weight:600;font-size:12px}
.n{text-align:right;font-variant-numeric:tabular-nums} .mono{font-family:Consolas,"SF Mono",monospace;font-size:12px;overflow-wrap:anywhere}
.kv{display:grid;grid-template-columns:max-content 1fr;gap:4px 18px} .kv dt{color:#5d6773} .kv dd{margin:0}
.muted{color:#5d6773} .bars{width:100%;height:auto} footer{margin-top:30px;padding-top:10px;border-top:1px solid #d8dde3;color:#5d6773;font-size:12px}
@media print{main{padding:0} h2{break-after:avoid} tr{break-inside:avoid}}
"""


def _e(x) -> str:
    return html.escape("" if x is None else str(x))


def _when(ts) -> str:
    return iso(ts)[:16].replace("T", " ") if ts else ""


def _bars(months: list[tuple[str, int, int]]) -> str:
    """Monthly messages as a static SVG (received below, sent above the line would be busy; stacked bars)."""
    if not months:
        return '<p class="muted">No messages.</p>'
    w, h, pad = 900, 160, 26
    peak = max(a + b for _m, a, b in months) or 1
    bw = min(42, max(2, (w - pad) / len(months)))
    parts = []
    for i, (m, a, b) in enumerate(months):
        x = pad + i * bw
        ha = (a / peak) * (h - 30)
        hb = (b / peak) * (h - 30)
        parts.append(f'<rect x="{x:.1f}" y="{h - 18 - ha:.1f}" width="{bw * .8:.1f}" height="{ha:.1f}" fill="#7a8796"><title>{_e(m)}: {a} received</title></rect>')
        parts.append(f'<rect x="{x:.1f}" y="{h - 18 - ha - hb:.1f}" width="{bw * .8:.1f}" height="{hb:.1f}" fill="#c98a14"><title>{_e(m)}: {b} sent by the phone</title></rect>')
        if len(months) <= 24 or i % max(1, len(months) // 12) == 0:
            parts.append(f'<text x="{x:.1f}" y="{h - 4}" font-size="10" fill="#5d6773">{_e(m[2:])}</text>')
    parts.append(f'<text x="0" y="12" font-size="10" fill="#5d6773">{peak}</text>')
    return (f'<svg class="bars" viewBox="0 0 {w} {h}" role="img" aria-label="Messages per month">{"".join(parts)}</svg>'
            '<p class="muted">Grey: received. Amber: sent from this phone. Months in UTC.</p>')


def _months(con, where: str, args: tuple) -> list[tuple[str, int, int]]:
    rows = con.execute(f"SELECT strftime('%Y-%m', ZMESSAGEDATE + {MAC_EPOCH}, 'unixepoch') mo, "
                       f"SUM(ZISFROMME = 0), SUM(ZISFROMME = 1) FROM ZWAMESSAGE WHERE {where} AND ZMESSAGEDATE IS NOT NULL "
                       f"GROUP BY mo ORDER BY mo", args).fetchall()
    if not rows:
        return []
    have = {r[0]: (r[1] or 0, r[2] or 0) for r in rows}
    y, m = map(int, rows[0][0].split("-"))
    ye, me = map(int, rows[-1][0].split("-"))
    out = []
    while (y, m) <= (ye, me):
        k = f"{y:04d}-{m:02d}"
        a, b = have.get(k, (0, 0))
        out.append((k, a, b))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def _media_rows(store, con, where: str, args: tuple, kinds: tuple) -> list[dict]:
    mc = store.cols(con, "ZWAMEDIAITEM")
    if not mc:
        return []
    on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
    codes = [k for k, v in TYPES.items() if v in kinds]
    cols = store.sel(con, "ZWAMEDIAITEM", ["ZTITLE", "ZMEDIALOCALPATH", "ZFILESIZE", "ZLATITUDE", "ZLONGITUDE"], "mi")
    q = (f"SELECT m.Z_PK AS pk, m.ZMESSAGEDATE AS date, m.ZISFROMME AS from_me, m.ZMESSAGETYPE AS type, m.ZCHATSESSION AS chat, "
         f"{cols} FROM ZWAMESSAGE m LEFT JOIN ZWAMEDIAITEM mi ON {on} WHERE m.Z_PK IN (SELECT Z_PK FROM ZWAMESSAGE WHERE {where}) "
         f"AND m.ZMESSAGETYPE IN ({','.join('?' * len(codes)) or 'NULL'}) ORDER BY m.ZMESSAGEDATE")
    return [dict(r) for r in con.execute(q, (*args, *codes))]


def _kind_counts(con, where: str, args: tuple) -> list[tuple[str, int]]:
    rows = con.execute(f"SELECT ZMESSAGETYPE, COUNT(*) FROM ZWAMESSAGE WHERE {where} GROUP BY ZMESSAGETYPE", args).fetchall()
    out = {}
    for t, n in rows:
        k = TYPES.get(t, "other")
        out[k] = out.get(k, 0) + n
    return sorted(out.items(), key=lambda x: -x[1])


def _footer(store, meta, version) -> str:
    src = store.src or {}
    return (f'<footer>Source: {_e(src.get("path"))} in {_e(src.get("domain"))} (backup file {_e(src.get("file_id"))}), '
            f'working copy SHA-256 <span class="mono">{_e(src.get("working_sha256"))}</span>. Case {_e(meta.get("case_number"))}, '
            f'exhibit {_e(meta.get("exhibit"))}, examiner {_e(meta.get("examiner"))}. Generated {_e(now_iso())} by Orchard {_e(version)}. '
            'Times are UTC. Status and type codes are as stored in the database.</footer>')


def _stamp() -> str:
    """A file-name time stamp to the millisecond, so two reports built in the same second never share a name."""
    import datetime as _dt
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H%M%S.%f")[:-3]


def person(store, jid: str, sections=None, meta=None, version="", calls=None) -> tuple[str, str]:
    """(file name, html) for one person."""
    meta = meta or {}
    want = set(sections or [s for s, _ in PERSON_SECTIONS])
    con = store.db()
    try:
        names, members = store._names(con), store._members(con)
        owner = store.owner(con)
        nm = store.name_for(jid, names)
        n = names.get(jid, {})
        sessions = {s["id"]: s for s in store._chat_names(con)}
        direct = next((sid for sid, s in sessions.items() if s["kind"] == "individual" and s["jid"] == jid), None)
        their_rows = [pk for pk, m in members.items() if m["jid"] == jid]
        # their messages anywhere + the 1:1 chat both ways
        if their_rows:
            mine_where = f"(ZCHATSESSION IS ? OR ZGROUPMEMBER IN ({','.join('?' * len(their_rows))}))"
            mine_args = (direct, *their_rows)
        else:
            mine_where, mine_args = "ZCHATSESSION IS ?", (direct,)
        out = [f'<h1>{_e(nm["name"])}</h1><p class="sub">{_e(fmt_number(jid))} · <span class="mono">{_e(jid)}</span></p>']
        if "summary" in want:
            r = con.execute(f"SELECT COUNT(*), SUM(ZISFROMME = 1), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE "
                            f"WHERE ZCHATSESSION IS ?", (direct,)).fetchone() if direct else (0, 0, None, None)
            gm = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZGROUPMEMBER IN ({','.join('?' * len(their_rows)) or 'NULL'})",
                             their_rows).fetchone()[0]
            blocked = bool(store.has(con, "ZWABLACKLISTITEM") and con.execute(
                "SELECT 1 FROM ZWABLACKLISTITEM WHERE ZJID = ?", (jid,)).fetchone())
            out.append('<h2>Identity</h2><dl class="kv">'
                       f'<dt>Name shown</dt><dd>{_e(nm["name"])} <span class="muted">(from {_e(nm["source"] or "the number")})</span></dd>'
                       f'<dt>Address book</dt><dd>{_e(store.idents.get(norm_identifier(jid) or "") or "—")}</dd>'
                       f'<dt>WhatsApp push name</dt><dd>{_e(n.get("push") or "—")}</dd>'
                       f'<dt>Blocked on this phone</dt><dd>{"yes" if blocked else "no"}</dd>'
                       f'<dt>Direct chat</dt><dd>{r[0] or 0} messages ({(r[0] or 0) - (r[1] or 0)} from them, {r[1] or 0} from this phone)'
                       f'{", " + _when(mac_to_unix(r[2])) + " to " + _when(mac_to_unix(r[3])) if r[2] else ""}</dd>'
                       f'<dt>In groups</dt><dd>{gm} messages written by them</dd></dl>')
        if "activity" in want:
            out.append("<h2>Activity by month</h2>" + _bars(_months(con, mine_where, mine_args)))
        if "groups" in want:
            rows = []
            for sid, s in sessions.items():
                if s["kind"] != "group":
                    continue
                ids = [pk for pk, m in members.items() if m["session"] == sid and m["jid"] == jid]
                if not ids:
                    continue
                c = con.execute(f"SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE ZGROUPMEMBER IN "
                                f"({','.join('?' * len(ids))})", ids).fetchone()
                active = [members[i]["active"] for i in ids]
                rows.append(f'<tr><td>{_e(s["name"])}</td><td class="n">{c[0]}</td><td>{_when(mac_to_unix(c[1]))}</td>'
                            f'<td>{_when(mac_to_unix(c[2]))}</td><td>{"member" if any(a is not False for a in active) else "left"}</td>'
                            f'<td>{"admin" if any(members[i]["admin"] for i in ids) else ""}</td></tr>')
            out.append("<h2>Groups in common</h2>" + (
                '<table><thead><tr><th>Group</th><th class="n">Their messages</th><th>First</th><th>Last</th><th>Status</th><th></th></tr></thead>'
                f'<tbody>{"".join(rows)}</tbody></table>' if rows else '<p class="muted">None in this database.</p>'))
        if "media" in want:
            kc = _kind_counts(con, mine_where, mine_args)
            out.append("<h2>Messages by kind</h2><table><tbody>" + "".join(
                f'<tr><td>{_e(TYPE_LABEL.get(k, k))}</td><td class="n">{v}</td></tr>' for k, v in kc) + "</tbody></table>")
        if "calls" in want:
            mine = [c for c in (calls or []) if c.get("who") == jid or any(p.get("jid") == jid for p in c.get("participants") or [])]
            out.append("<h2>Calls</h2>" + ('<table><thead><tr><th>When</th><th>Direction</th><th class="n">Seconds</th><th>Type</th><th>Source</th></tr></thead><tbody>'
                       + "".join(f'<tr><td>{_when(c["ts"])}</td><td>{_e(c.get("direction") or "—")}</td><td class="n">{_e(round(c["duration"]) if c.get("duration") is not None else "")}</td>'
                                 f'<td>{"video" if c.get("video") else "voice" if c.get("video") is False else "—"}</td><td>{_e(c.get("source"))}</td></tr>' for c in mine)
                       + "</tbody></table>" if mine else '<p class="muted">No WhatsApp calls with them in the call logs read.</p>'))
        if "deleted" in want:
            rows = con.execute(f"SELECT Z_PK, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION FROM ZWAMESSAGE WHERE {mine_where} "
                               f"AND ZMESSAGETYPE = 14 ORDER BY ZMESSAGEDATE", mine_args).fetchall()
            out.append("<h2>Deleted messages</h2>" + ('<table><thead><tr><th>When</th><th>By</th><th>Chat</th><th class="n">Row</th></tr></thead><tbody>' + "".join(
                f'<tr><td>{_when(mac_to_unix(r[1]))}</td><td>{"this phone" if r[2] else _e(nm["name"])}</td>'
                f'<td>{_e((sessions.get(r[3]) or {}).get("name"))}</td><td class="n">{r[0]}</td></tr>' for r in rows) + "</tbody></table>"
                if rows else '<p class="muted">None.</p>'))
        for key, kinds, title in (("locations", ("location",), "Locations"), ("documents", ("document",), "Documents")):
            if key in want:
                rows = _media_rows(store, con, mine_where, mine_args, kinds)
                out.append(f"<h2>{title}</h2>" + (_media_table(rows, sessions, key) if rows else '<p class="muted">None.</p>'))
        if "reactions" in want:
            out.append(_reactions_html(store, con, mine_where, mine_args, sessions, lambda r: "this phone" if r["ZISFROMME"] else nm["name"]))
        if "forwards" in want:
            out.append(_forwards_html(store, con, mine_where, mine_args, sessions, lambda r: "this phone" if r["ZISFROMME"] else nm["name"]))
        out.append(_footer(store, meta, version))
        title = f"WhatsApp report: {nm['name']}"
        return (safe_component(f"WhatsApp_person_{nm['name']}_{_stamp()}") + ".html",
                _page(title, "".join(out)))
    finally:
        con.close()


def _media_table(rows, sessions, key) -> str:
    if key == "locations":
        body = "".join(f'<tr><td>{_when(mac_to_unix(r["date"]))}</td><td>{"this phone" if r["from_me"] else "them"}</td>'
                       f'<td>{_e((sessions.get(r["chat"]) or {}).get("name"))}</td><td class="mono">{_e(r.get("ZLATITUDE"))}, {_e(r.get("ZLONGITUDE"))}</td>'
                       f'<td>{_e(r.get("ZTITLE") or "")}</td></tr>' for r in rows)
        return ('<table><thead><tr><th>When</th><th>From</th><th>Chat</th><th>Coordinates</th><th>Label</th></tr></thead>'
                f"<tbody>{body}</tbody></table>")
    body = "".join(f'<tr><td>{_when(mac_to_unix(r["date"]))}</td><td>{"this phone" if r["from_me"] else "them"}</td>'
                   f'<td>{_e((sessions.get(r["chat"]) or {}).get("name"))}</td><td>{_e(r.get("ZTITLE") or (r.get("ZMEDIALOCALPATH") or "").rsplit("/", 1)[-1])}</td>'
                   f'<td class="n">{_e(r.get("ZFILESIZE") or "")}</td></tr>' for r in rows)
    return ('<table><thead><tr><th>When</th><th>From</th><th>Chat</th><th>Name</th><th class="n">Bytes</th></tr></thead>'
            f"<tbody>{body}</tbody></table>")


def _reactions_html(store, con, where: str, args: tuple, sessions: dict, by) -> str:
    """Reactions stored on the messages (ZWAMESSAGEINFO.ZRECEIPTINFO field 7, as iLEAPP decodes it). Who reacted is
    not established for iOS, so the JID stored in the reaction entry is shown as stored, not as "reacted by"."""
    rows = [dict(r) for r in con.execute(
        f"SELECT Z_PK, ZMESSAGEDATE, ZISFROMME, ZCHATSESSION, ZGROUPMEMBER, ZFROMJID, ZPUSHNAME, ZMESSAGEINFO FROM ZWAMESSAGE "
        f"WHERE {where} AND ZMESSAGEINFO IS NOT NULL", args)] if "ZMESSAGEINFO" in store.cols(con, "ZWAMESSAGE") else []
    rx = store._reactions(con, rows) if rows else {}
    lines, counts = [], {}
    for r in rows:
        for x in rx.get(r["Z_PK"], []):
            counts[x.get("emoji") or "?"] = counts.get(x.get("emoji") or "?", 0) + 1
            lines.append((x.get("ts") or 0, f'<tr><td>{_when(x.get("ts"))}</td><td>{_e(x.get("emoji") or "")}</td>'
                                            f'<td>{_e(by(r))}</td><td>{_e((sessions.get(r["ZCHATSESSION"]) or {}).get("name"))}</td>'
                                            f'<td class="mono">{_e(x.get("jid") or "")}</td><td>{_e(x.get("shape"))}</td>'
                                            f'<td class="n">{r["Z_PK"]}</td></tr>'))
    if not lines:
        return '<h2>Reactions</h2><p class="muted">No reactions stored on these messages.</p>'
    lines.sort(key=lambda t: t[0])
    return ('<h2>Reactions</h2><p class="muted">From ZWAMESSAGEINFO.ZRECEIPTINFO (field 7, decoded as iLEAPP does). '
            'Who reacted is not recorded in a known field; the JID column is the value stored in the reaction entry. '
            f'By emoji: {_e(", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])))}.</p>'
            '<table><thead><tr><th>Reaction time</th><th>Emoji</th><th>On a message by</th><th>Chat</th><th>JID stored</th>'
            '<th>Shape</th><th class="n">Row</th></tr></thead><tbody>' + "".join(t[1] for t in lines) + "</tbody></table>")


def _forwards_html(store, con, where: str, args: tuple, sessions: dict, by) -> str:
    """Messages whose ZWAMEDIAITEM.ZMETADATA carries field 17 (observed by iLEAPP as a forward count, no vendor source)."""
    mc = store.cols(con, "ZWAMEDIAITEM")
    rows = []
    if "ZMETADATA" in mc:
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        for r in con.execute(f"SELECT m.Z_PK, m.ZMESSAGEDATE, m.ZISFROMME, m.ZCHATSESSION, m.ZGROUPMEMBER, m.ZFROMJID, m.ZPUSHNAME, "
                             f"m.ZMESSAGETYPE, mi.ZMETADATA FROM ZWAMESSAGE m JOIN ZWAMEDIAITEM mi ON {on} WHERE m.Z_PK IN "
                             f"(SELECT Z_PK FROM ZWAMESSAGE WHERE {where}) AND mi.ZMETADATA IS NOT NULL ORDER BY m.ZMESSAGEDATE", args):
            md = message_metadata(r["ZMETADATA"])
            if md.get("forward_score") is not None:
                rows.append((dict(r), md))
    if not rows:
        return '<h2>Forwarded messages</h2><p class="muted">No messages with a stored forward count.</p>'
    return ('<h2>Forwarded messages</h2><p class="muted">Messages whose ZWAMEDIAITEM.ZMETADATA has field 17, which iLEAPP '
            'observed to be a forward count (no vendor source). Values are shown as stored.</p>'
            '<table><thead><tr><th>When</th><th>By</th><th>Chat</th><th>Kind</th><th class="n">Field 17</th><th class="n">Row</th></tr></thead><tbody>'
            + "".join(f'<tr><td>{_when(mac_to_unix(r["ZMESSAGEDATE"]))}</td><td>{_e(by(r))}</td>'
                      f'<td>{_e((sessions.get(r["ZCHATSESSION"]) or {}).get("name"))}</td>'
                      f'<td>{_e(TYPE_LABEL.get(TYPES.get(r["ZMESSAGETYPE"]), r["ZMESSAGETYPE"]))}</td>'
                      f'<td class="n">{_e(md["forward_score"])}</td><td class="n">{r["Z_PK"]}</td></tr>' for r, md in rows)
            + "</tbody></table>")


def _former_html(store, con, g: dict, chat_id: int) -> str:
    """Members marked inactive (ZWAGROUPMEMBER.ZISACTIVE = 0), and member rows that messages point to but that are
    no longer in ZWAGROUPMEMBER (shown as the stored row number)."""
    left = [m for m in g["members"] if m["active"] is False]
    members = store._members(con)
    gone = [r for r in con.execute("SELECT ZGROUPMEMBER, COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE "
                                   "WHERE ZCHATSESSION = ? AND ZGROUPMEMBER IS NOT NULL GROUP BY ZGROUPMEMBER", (chat_id,))
            if r[0] not in members]
    if not left and not gone:
        return '<h2>Former members</h2><p class="muted">None recorded.</p>'
    body = "".join(f'<tr><td>{_e(m["name"])}</td><td>{_e(m["number"])}</td><td>ZISACTIVE = 0</td><td class="n">{m["messages"]}</td></tr>'
                   for m in left)
    body += "".join(f'<tr><td class="muted">unknown</td><td></td><td>member row {r[0]} not in ZWAGROUPMEMBER '
                    f'({_when(mac_to_unix(r[2]))} to {_when(mac_to_unix(r[3]))})</td><td class="n">{r[1]}</td></tr>' for r in gone)
    return ('<h2>Former members</h2><table><thead><tr><th>Name</th><th>Number</th><th>Why listed</th><th class="n">Messages</th>'
            f'</tr></thead><tbody>{body}</tbody></table>')


def group(store, chat_id: int, sections=None, meta=None, version="") -> tuple[str, str]:
    meta = meta or {}
    want = set(sections or [s for s, _ in GROUP_SECTIONS])
    g = next((x for x in store.groups() if x["id"] == chat_id), None)
    if not g:
        raise KeyError(chat_id)
    con = store.db()
    try:
        sessions = {s["id"]: s for s in store._chat_names(con)}
        where, args = "ZCHATSESSION = ?", (chat_id,)
        out = [f'<h1>{_e(g["subject"])}</h1><p class="sub">Group · <span class="mono">{_e(g["jid"])}</span></p>']
        if "summary" in want:
            out.append('<h2>Group</h2><dl class="kv">'
                       f'<dt>Created</dt><dd>{_when(g["created"]) or "—"}{" by " + _e(g["creator"]) if g["creator"] else ""}</dd>'
                       f'<dt>Subject set</dt><dd>{_when(g["subject_ts"]) or "—"}{" by " + _e(g["subject_by"]) if g["subject_by"] else ""}</dd>'
                       f'<dt>Messages</dt><dd>{g["messages"]} ({g["mine"]} from this phone), {_when(g["first"])} to {_when(g["last"])}</dd>'
                       f'<dt>Members</dt><dd>{len(g["members"])} rows ({g["admins"]} admins)</dd>'
                       f'<dt>Archived</dt><dd>{"yes" if g["archived"] else "no"}</dd></dl>')
        if "members" in want:
            out.append('<h2>Members</h2><table><thead><tr><th>Name</th><th>Number</th><th>Admin</th><th>Status</th><th class="n">Messages</th></tr></thead><tbody>'
                       + "".join(f'<tr><td>{_e(m["name"])}</td><td>{_e(m["number"])}</td><td>{"yes" if m["admin"] else ""}</td>'
                                 f'<td>{"left" if m["active"] is False else "member"}</td><td class="n">{m["messages"]}</td></tr>' for m in g["members"])
                       + "</tbody></table>")
        if "activity" in want:
            out.append("<h2>Activity by month</h2>" + _bars(_months(con, where, args)))
        if "senders" in want:
            top = sorted(g["members"], key=lambda m: -m["messages"])[:15]
            out.append('<h2>Top senders</h2><table><tbody>' + "".join(
                f'<tr><td>{_e(m["name"])}</td><td class="n">{m["messages"]}</td></tr>' for m in top) + "</tbody></table>")
        if "media" in want:
            out.append("<h2>Messages by kind</h2><table><tbody>" + "".join(
                f'<tr><td>{_e(TYPE_LABEL.get(k, k))}</td><td class="n">{v}</td></tr>' for k, v in _kind_counts(con, where, args)) + "</tbody></table>")
        if "deleted" in want:
            names, members = store._names(con), store._members(con)
            rows = [dict(r) for r in con.execute(
                "SELECT Z_PK, ZMESSAGEDATE, ZISFROMME, ZGROUPMEMBER, ZFROMJID, ZPUSHNAME FROM ZWAMESSAGE WHERE ZCHATSESSION = ? "
                "AND ZMESSAGETYPE = 14 ORDER BY ZMESSAGEDATE", (chat_id,))]
            out.append("<h2>Deleted messages</h2>" + ('<table><thead><tr><th>When</th><th>By</th><th class="n">Row</th></tr></thead><tbody>' + "".join(
                f'<tr><td>{_when(mac_to_unix(r["ZMESSAGEDATE"]))}</td><td>{_e(store._sender(r, names, members)["name"])}</td><td class="n">{r["Z_PK"]}</td></tr>'
                for r in rows) + "</tbody></table>" if rows else '<p class="muted">None.</p>'))
        for key, kinds, title in (("locations", ("location",), "Locations"), ("documents", ("document",), "Documents")):
            if key in want:
                rows = _media_rows(store, con, where, args, kinds)
                out.append(f"<h2>{title}</h2>" + (_media_table(rows, sessions, key) if rows else '<p class="muted">None.</p>'))
        if "former" in want:
            out.append(_former_html(store, con, g, chat_id))
        if want & {"reactions", "forwards"}:
            names, members = store._names(con), store._members(con)
            by = lambda r: store._sender(r, names, members)["name"]  # noqa: E731
            if "reactions" in want:
                out.append(_reactions_html(store, con, where, args, sessions, by))
            if "forwards" in want:
                out.append(_forwards_html(store, con, where, args, sessions, by))
        out.append(_footer(store, meta, version))
        return (safe_component(f"WhatsApp_group_{g['subject']}_{_stamp()}") + ".html",
                _page(f"WhatsApp report: {g['subject']}", "".join(out)))
    finally:
        con.close()


def _page(title: str, body: str) -> str:
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{_e(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>")
