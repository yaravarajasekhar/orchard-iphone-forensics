"""Export one, several or all WhatsApp chats, fast: into one offline ZIP (WhatsApp page) or into an Export centre
export (export.py) through `export_to_sink`.

Each chat gets: chat.html (looks like WhatsApp: bubbles, quotes, reactions, forwarded, deleted, calls, group events,
media inline that opens on click, local time and UTC), chat.txt (WhatsApp's own "Export chat" text format, local
time), chat.csv (UTF-8 with BOM) and chat.json (schema "orchard.whatsapp.chat"), plus media/.

Media is decrypted from the backup by several threads straight into memory (large files are
streamed), so nothing is copied to disk twice. Media goes into the ZIP uncompressed (photos, videos
and voice notes are compressed already); pages and CSVs are deflated. Every file's SHA-256 is computed
while it is written and listed in manifest.csv; the ZIP's own SHA-256 goes into the case audit log.

Layout for one chat:
    <name>/index.html (the chat)  chat.txt  chat.csv  chat.json  media/  README.txt  manifest.csv
Layout for several chats:
    <name>/index.html (list of chats)  all_messages.csv  README.txt  manifest.csv
    <name>/chats/<NNN>_<chat>/index.html  chat.txt  chat.csv  chat.json  media/
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import threading
import time
import zipfile
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait

from .export import DEFAULT_TZ, case_tz, local_iso, local_text, safe_name, tz_label, tz_short, utc_text
from .hashindex import workers as default_workers
from .util import iso, now_iso
from .wa import CSV_HEADER, STATUS, TYPE_LABEL, _csv_row

PROCESS_MIN_MESSAGES = 30_000  # below this, starting worker processes costs more than it saves

IN_MEMORY = 8 * 1024 * 1024  # files up to this size are decrypted by worker threads into memory
TEXT = zipfile.ZIP_DEFLATED
RAW = zipfile.ZIP_STORED
CHAT_SCHEMA = "orchard.whatsapp.chat"
CSV_EXTRA = ["time_local", "sent_utc", "quoted_stanza_id", "reactions", "forward_score_field17", "bookmarked",
             "exported_file"]


class Cancelled(Exception):
    pass


def _dir_name(i: int, chat: dict) -> str:
    return safe_name(f"{i:03d}_{chat['name'] or chat.get('jid') or 'chat'}", 32)


def _media_name(it: dict, m: dict, fid: str, suffix: str) -> str:
    return safe_name(f"{it['pk']}{suffix}_{(m.get('name') or fid)}", 48)


def _keep_bookmarked(rows: list, around_days: int) -> list:
    """Only bookmarked messages, or those within `around_days` days of one (same chat)."""
    marked = sorted(it["ts"] for it in rows if it.get("bookmarked") and it.get("ts") is not None)
    if not around_days:
        return [it for it in rows if it.get("bookmarked")]
    span = around_days * 86400
    merged: list[list[float]] = []
    for t in marked:
        if merged and t - span <= merged[-1][1]:
            merged[-1][1] = t + span
        else:
            merged.append([t - span, t + span])
    import bisect
    starts = [a for a, _b in merged]
    out = []
    for it in rows:
        ts = it.get("ts")
        if it.get("bookmarked"):
            out.append(it)
        elif ts is not None and merged:
            k = bisect.bisect_right(starts, ts) - 1
            if k >= 0 and ts <= merged[k][1]:
                out.append(it)
    return out


# ---------------------------------------------------------------- one chat: page, text, CSV, JSON
CHAT_CSS = """
*{box-sizing:border-box}
body{margin:0;font:14.2px/1.4 "Segoe UI","Helvetica Neue",system-ui,-apple-system,Roboto,"Noto Sans","Noto Color Emoji",sans-serif;
  color:#111b21;background:#efeae2}
a{color:#027eb5}
.top{position:sticky;top:0;z-index:2;display:flex;align-items:center;gap:12px;padding:10px 18px;background:#008069;color:#fff}
.top .av{width:40px;height:40px;border-radius:50%;display:grid;place-items:center;font-weight:600;color:#fff;flex:none;
  border:2px solid rgba(255,255,255,.6)}
.top h1{margin:0;font-size:17px;font-weight:600}.top p{margin:1px 0 0;font-size:12.5px;opacity:.85}
.top .back{color:#fff;text-decoration:none;font-size:20px;margin-right:2px}
.info{max-width:920px;margin:12px auto 0;padding:10px 14px;background:#fff8d6;border-radius:8px;font-size:12px;color:#54656f;
  box-shadow:0 1px .5px rgba(11,20,26,.13)}
.info b{color:#3b4a54}.info code{font-family:Consolas,"Cascadia Mono",monospace;font-size:11.5px;overflow-wrap:anywhere}
main.chat{max-width:920px;margin:0 auto;padding:8px 18px 40px}
.day{text-align:center;margin:14px 0 8px}
.day span{display:inline-block;background:#fff;color:#54656f;font-size:12.5px;padding:5px 12px;border-radius:7.5px;
  box-shadow:0 1px .5px rgba(11,20,26,.13)}
.sys{text-align:center;margin:6px 0}
.sys span{display:inline-block;max-width:80%;background:#ffeecd;color:#54656f;font-size:12.5px;padding:5px 12px;border-radius:7.5px;
  box-shadow:0 1px .5px rgba(11,20,26,.13)}
.sys small{display:block;font-size:11px;opacity:.8}
.row{display:flex;flex-direction:column;align-items:flex-start;margin:2px 0}
.row.out{align-items:flex-end}
.row.first{margin-top:8px}
.b{position:relative;max-width:min(78%,620px);min-width:90px;padding:6px 8px 5px 9px;border-radius:7.5px;background:#fff;
  box-shadow:0 1px .5px rgba(11,20,26,.13);overflow-wrap:anywhere}
.out .b{background:#d9fdd3}
.row.first.in .b{border-top-left-radius:0}.row.first.out .b{border-top-right-radius:0}
.who{font-size:12.8px;font-weight:600;margin-bottom:2px}
.who small{font-weight:400;color:#667781;margin-left:6px}
.fwd{font-size:12.5px;font-style:italic;color:#667781;margin-bottom:2px}
.q{display:block;margin:2px -3px 5px;padding:5px 8px;border-left:4px solid #06cf9c;border-radius:5px;background:rgba(11,20,26,.05);
  color:#54656f;font-size:12.8px;text-decoration:none;max-height:5.2em;overflow:hidden}
.q b{display:block;font-size:12.5px}.q.miss{font-style:italic}
.txt{white-space:pre-wrap}
.del{font-style:italic;color:#667781}
.media img{display:block;max-width:100%;max-height:360px;border-radius:6px;margin:2px 0}
.media video{display:block;max-width:100%;max-height:360px;border-radius:6px}
.media audio{display:block;width:280px;max-width:100%;margin:2px 0}
.sticker img{max-width:150px;background:transparent}
.card{display:block;padding:8px 10px;margin:2px 0 4px;background:rgba(11,20,26,.05);border-radius:6px;color:#111b21;text-decoration:none}
.card b{display:block}.card small{color:#667781}
.card pre{white-space:pre-wrap;font-size:11.5px;margin:6px 0 0}
.lp{border-left:3px solid #06cf9c}
.note{font-size:12px;color:#8a6d00;margin:2px 0}
.lab{display:inline-block;font-size:11px;font-weight:600;color:#54656f;background:rgba(11,20,26,.07);padding:0 6px;border-radius:8px;margin:0 0 3px}
.meta{float:right;margin:4px 0 -4px 12px;font-size:11px;color:#667781;white-space:nowrap;text-align:right;line-height:1.25}
.meta .u{display:block;font-size:10px;opacity:.85}
.tk{letter-spacing:-3px;margin-left:3px;color:#8696a0}.tk.r{color:#53bdeb}
.pk{color:#8696a0;text-decoration:none;margin-left:4px}
.bm{color:#b26a00;font-weight:600;margin-right:4px}
.clr{clear:both}
.rx{margin:-6px 10px 2px;display:flex;gap:3px;flex-wrap:wrap}
.rx span{background:#fff;border-radius:12px;padding:1px 6px;font-size:13px;box-shadow:0 1px 2px rgba(11,20,26,.2)}
.rx small{font-size:11px;color:#54656f;margin-left:2px}
.target:target .b,.target:target span{outline:2px solid #53bdeb}
footer{max-width:920px;margin:0 auto 30px;padding:10px 18px;color:#667781;font-size:12px}
@media print{
  body{background:#fff}.top{position:static;-webkit-print-color-adjust:exact;print-color-adjust:exact}
  .b,.day span,.sys span,.rx span,.info{-webkit-print-color-adjust:exact;print-color-adjust:exact;box-shadow:none;border:1px solid #d1d7db}
  .row{break-inside:avoid}a{text-decoration:none}
  @page{size:A4;margin:14mm 12mm}
}
"""


def _tz(meta: dict) -> int:
    try:
        return int(meta.get("tz_minutes"))
    except (TypeError, ValueError):
        return DEFAULT_TZ


def _long_day(ts, tz: int) -> str:
    from .export import _dt_of
    d = _dt_of(ts, tz)
    return d.strftime("%A, %d %B %Y").replace(" 0", " ") if d else "Date not stored"


def _initials(name: str) -> str:
    parts = [p for p in "".join(c if c.isalnum() else " " for c in (name or "?")).split() if p]
    return ((parts[0][0] if parts else "?") + (parts[-1][0] if len(parts) > 1 else "")).upper()


def _who(store, ctx, jid) -> str:
    if not jid:
        return "Unknown"
    try:
        if ctx and ctx.get("names") is not None:
            return store.name_for(jid, ctx["names"])["name"]
    except Exception:
        pass
    return jid


def chat_html(chat, rows, media_rel, store, meta, back: str | None = None, ctx=None) -> str:
    """One chat as an offline page that looks like WhatsApp. No scripts and no network: media are relative links."""
    e = html.escape
    tz = _tz(meta)
    group = chat.get("kind") == "group"
    src = getattr(store, "src", None) or {}
    pks = {it["pk"] for it in rows}
    parts = []
    day = None
    prev_sender = None
    for it in rows:
        d = local_text(it["ts"], tz)[:10] if it["ts"] else ""
        if d != day:
            day = d
            prev_sender = None
            parts.append(f'<div class="day"><span>{e(_long_day(it["ts"], tz))}</span></div>')
        t_loc = local_text(it["ts"], tz)[11:] if it["ts"] else "—"
        t_utc = utc_text(it["ts"])
        when = f'{t_loc} {tz_short(tz)} · {t_utc} UTC' if it["ts"] else "time not stored"
        kind = it["kind"]
        m = it.get("media") or {}
        code = it.get("type")
        if kind in ("event", "system", "disappearing", "channel_event", "privacy_event", "ai_feedback", "call"):
            if kind == "call":
                label = f'📞 Call {"from this phone" if it["from_me"] else "from " + it["sender"]["name"]}'
            elif it.get("event_text"):
                label = it["event_text"]
            else:
                label = f'{it["sender"]["name"]} · {it.get("type_label") or TYPE_LABEL.get(kind, kind)}'
                if it.get("event") is not None:
                    label += f' (event code {it["event"]}, as stored)'
                if it.get("text"):
                    label += f': {it["text"]}'
            raw = f'message type {code}' + (f' · {it["type_source"]}' if it.get("type_source") else "")
            parts.append(f'<div class="sys target" id="m{it["pk"]}"><span>{e(label)}<small>{e(when)} · {e(raw)} · '
                         f'#{it["pk"]}</small></span></div>')
            prev_sender = None
            continue
        side = "out" if it["from_me"] else "in"
        sender_key = (side, it["sender"].get("jid"))
        first = sender_key != prev_sender
        prev_sender = sender_key
        body = []
        if group and not it["from_me"] and first:
            num = it["sender"].get("number") or ""
            body.append(f'<div class="who" style="color:{e(it["sender"].get("color") or "#06cf9c")}">{e(it["sender"]["name"])}'
                        f'{"<small>" + e(num) + "</small>" if num and num != it["sender"]["name"] else ""}</div>')
        labels = []
        if it.get("view_once"):
            labels.append("View once")
        if it.get("video_note"):
            labels.append("Video note")
        if kind == "poll":
            labels.append("Poll")
        if kind in ("album", "scheduled_event", "status_mention"):
            labels.append(it.get("type_label") or TYPE_LABEL.get(kind, kind))
        if labels:
            body.append("".join(f'<span class="lab">{e(x)}</span> ' for x in labels))
        if it.get("forward_score") is not None or it.get("forwarder"):
            body.append(f'<div class="fwd">↪ Forwarded <small>(ZMETADATA field 17 = {e(str(it.get("forward_score")))}, as stored)'
                        f'</small></div>')
        q = it.get("quote")
        if q:
            if q.get("missing"):
                body.append(f'<div class="q miss">Reply to a message that is not in this database '
                            f'<small>(ID {e(str(q.get("id")))})</small></div>')
            else:
                qt = q.get("text") or TYPE_LABEL.get(q.get("kind"), q.get("kind") or "")
                qwho = "You" if q.get("from_me") else (q.get("sender") or "")
                href = f'#m{q["pk"]}' if q.get("pk") in pks else None
                inner = f'<b style="color:{e(q.get("color") or "#06cf9c")}">{e(qwho)}</b>{e(str(qt)[:300])}'
                body.append(f'<a class="q" href="{href}">{inner}</a>' if href else f'<div class="q">{inner}</div>')
        full = media_rel.get(m.get("file_id"))
        thumb = media_rel.get(m.get("thumb_id"))
        shown = full or thumb
        if kind in ("image", "sticker", "gif") and shown:
            cls = "media sticker" if kind == "sticker" else "media"
            body.append(f'<div class="{cls}"><a href="{e(full or thumb)}" target="_blank"><img loading="lazy" src="{e(shown)}" alt="'
                        f'{e(TYPE_LABEL.get(kind, kind))}"></a></div>')
            if not full:
                body.append('<div class="note">Thumbnail only: the full picture is not in the backup.</div>')
        elif kind == "video" and full:
            body.append(f'<div class="media"><video controls preload="metadata" src="{e(full)}"'
                        f'{" poster=" + chr(34) + e(thumb) + chr(34) if thumb else ""}></video></div>'
                        f'<a class="card" href="{e(full)}" target="_blank"><small>Open the video</small></a>')
        elif kind == "video" and thumb:
            body.append(f'<div class="media"><a href="{e(thumb)}" target="_blank"><img loading="lazy" src="{e(thumb)}" alt="Video">'
                        '</a></div><div class="note">Thumbnail only: the video is not in the backup.</div>')
        elif kind == "audio" and full:
            dur = m.get("duration")
            lab = ("Voice message" if m.get("voice") else "Audio") + (f" ({int(dur) // 60}:{int(dur) % 60:02d})" if dur else "")
            body.append(f'<div class="media"><small>{e(lab)}</small><audio controls preload="none" src="{e(full)}"></audio></div>')
        elif kind == "document" and full:
            size = m.get("size")
            body.append(f'<a class="card" href="{e(full)}" target="_blank"><b>📄 {e(m.get("title") or m.get("name") or "Document")}</b>'
                        f'<small>{e(m.get("name") or "")}{" · " + format(int(size), ",") + " bytes" if isinstance(size, (int, float)) else ""}'
                        f' · click to open</small></a>')
        elif m and m.get("state") in ("missing", "thumb_only", "recovered") and kind not in ("location", "contact"):
            what = TYPE_LABEL.get(kind, kind)
            note = ("retrieved from WhatsApp's server; the file is in the case's recovered/whatsapp folder"
                    if m.get("state") == "recovered" else "not in the backup")
            body.append(f'<div class="card"><b>{e(what)}</b><small>{e(note)}{" · " + e(m.get("name")) if m.get("name") else ""}</small></div>')
        if kind == "location" and m:
            body.append(f'<div class="card"><b>📍 {e(m.get("title") or "Location")}</b><small>{e(str(m.get("lat")))}, '
                        f'{e(str(m.get("lon")))} (latitude, longitude as stored)</small></div>')
        if kind == "contact" and m:
            body.append(f'<div class="card"><b>👤 {e(m.get("vcard_name") or "Contact card")}</b>'
                        f'{"<pre>" + e(m.get("vcard")) + "</pre>" if m.get("vcard") else ""}</div>')
        text = it.get("text")
        if kind == "document" and text in (m.get("title"), m.get("name")):
            text = None
        if kind == "deleted":
            body.append('<div class="txt del">🚫 This message was deleted</div>')
            text = None
        elif kind in ("image", "video") and not text:
            text = m.get("title")
        if text:
            body.append(f'<div class="txt">{"📊 " if kind == "poll" else ""}{e(text)}</div>')
        lk = it.get("link")
        if lk and (lk.get("title") or lk.get("summary") or lk.get("url")):
            body.append(f'<div class="card lp"><b>{e(lk.get("title") or "")}</b><small>{e(lk.get("summary") or "")}</small>'
                        f'<br><small>{e(lk.get("url") or "")}</small></div>')
        tick = it.get("tick")
        tk = {0: '<span class="tk">🕓</span>', 1: '<span class="tk">✓</span>', 2: '<span class="tk">✓✓</span>',
              3: '<span class="tk r">✓✓</span>'}.get(tick, "")
        st = it.get("status")
        st_title = f'status code {st}' + (f' ({STATUS.get(st)}, as commonly published)' if STATUS.get(st) else '') if st is not None else ""
        body.append(f'<span class="meta" title="{e(st_title)}">{"<span class=bm>Bookmarked</span>" if it.get("bookmarked") else ""}'
                    f'{"★ " if it.get("starred") else ""}{e(t_loc)}{tk}<a class="pk" href="#m{it["pk"]}">#{it["pk"]}</a>'
                    f'<span class="u">{e(t_utc[11:] + " UTC" if it["ts"] else "")}</span></span><div class="clr"></div>')
        rx = ""
        if it.get("reactions"):
            groups: dict = {}
            for r in it["reactions"]:
                groups.setdefault(r.get("emoji") or "?", []).append(r)
            rx = '<div class="rx">' + "".join(
                f'<span title="{e("; ".join(_who(store, ctx, r.get("jid")) + (" at " + utc_text(r["ts"]) + " UTC" if r.get("ts") else "") for r in rs))}">'
                f'{e(em)}{"<small>" + str(len(rs)) + "</small>" if len(rs) > 1 else ""}</span>' for em, rs in groups.items()) + "</div>"
        parts.append(f'<div class="row {side}{" first" if first else ""} target" id="m{it["pk"]}">'
                     f'<div class="b">{"".join(body)}</div>{rx}</div>')
    name = chat.get("name") or chat.get("jid") or "Chat"
    color = chat.get("color") or "#25d366"
    head_back = f'<a class="back" href="{e(back)}" title="All exported chats">‹</a>' if back else ""
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(name)} - WhatsApp chat export</title><style>{CHAT_CSS}</style></head><body>
<header class="top">{head_back}<div class="av" style="background:{e(color)}">{e(_initials(name))}</div><div><h1>{e(name)}</h1>
<p>{e(chat.get('number') or chat.get('jid') or '')} · {"group" if group else "chat"} · {len(rows):,} messages shown</p></div></header>
<div class="info"><b>Case</b> {e(str(meta.get('case_number') or '—'))} · <b>exhibit</b> {e(str(meta.get('exhibit') or '—'))} ·
<b>examiner</b> {e(str(meta.get('examiner') or '—'))}<br><b>Times</b> in {e(tz_label(tz))}, with UTC under each time ·
each message shows its ZWAMESSAGE row number (#), status codes on hover<br><b>Source</b> {e(str(src.get('path') or ''))} in
{e(str(src.get('domain') or ''))} · working copy SHA-256 <code>{e(str(src.get('working_sha256') or ''))}</code><br>
<b>Exported</b> {e(utc_text(time.time()))} UTC by Orchard {e(str(meta.get('version') or ''))}. Click a picture, video or document to open it.</div>
<main class="chat">{''.join(parts) or '<div class="sys"><span>No messages in this export.</span></div>'}</main>
<footer>Chat ID {e(chat.get('jid') or '')} · ZWACHATSESSION row {e(str(chat.get('id')))} · Orchard {e(str(meta.get('version') or ''))}.
Values and codes whose meaning is not published are shown as stored.</footer></body></html>"""


_OMIT = {"image": "image omitted", "video": "video omitted", "audio": "audio omitted", "sticker": "sticker omitted",
         "gif": "GIF omitted", "document": "document omitted", "contact": "Contact card omitted"}
LRM = "‎"


def chat_txt(chat, rows, media_rel, meta) -> str:
    """WhatsApp's own "Export chat" text format (iPhone): [DD/MM/YYYY, HH:MM:SS] Name: text, in the case time zone."""
    tz = _tz(meta)
    out = []
    title = chat.get("name") or chat.get("jid") or "Chat"
    for it in rows:
        d = local_text(it["ts"], tz)
        stamp = f"[{d[8:10]}/{d[5:7]}/{d[0:4]}, {d[11:19]}]" if d else "[time not stored]"
        kind = it["kind"]
        m = it.get("media") or {}
        if kind in ("event", "system", "disappearing", "channel_event", "privacy_event", "ai_feedback"):
            text = it.get("event_text") or (f"{it['sender']['name']}: {it.get('type_label') or TYPE_LABEL.get(kind, kind)}"
                                            + (f" (event code {it['event']})" if it.get("event") is not None else "")
                                            + (f": {it['text']}" if it.get("text") else ""))
            out.append(f"{stamp} {title}: {LRM}{text}")
            continue
        who = it["sender"]["name"]
        lines = []
        if kind == "call":
            lines.append(f"{LRM}Call (WhatsApp message type {it.get('type')})")
        elif kind == "deleted":
            lines.append(f"{LRM}This message was deleted.")
        else:
            full = media_rel.get(m.get("file_id"))
            if kind in _OMIT:
                if full:
                    lines.append(f"{LRM}<attached: {full}>")
                elif kind == "contact" and m.get("vcard_name"):
                    lines.append(f"{LRM}Contact card: {m['vcard_name']}")
                else:
                    lines.append(f"{LRM}{_OMIT[kind]}")
            if kind == "location" and m:
                lines.append(f"{LRM}Location: {m.get('lat')},{m.get('lon')}" + (f" ({m['title']})" if m.get("title") else ""))
            text = it.get("text")
            if kind == "document" and text in (m.get("title"), m.get("name")):
                text = None
            if kind in ("image", "video") and not text:
                text = m.get("title")
            if text:
                lines.append(("Poll: " if kind == "poll" else "") + str(text))
        if not lines:
            lines.append(f"{LRM}{TYPE_LABEL.get(kind, kind)}")
        out.append(f"{stamp} {who}: " + "\r\n".join(lines).replace("\r\n", "\n").replace("\n", "\r\n"))
    return "\r\n".join(out) + ("\r\n" if out else "")


def _csv_rows(rows, media_rel, tz) -> list[list]:
    out = []
    for it in rows:
        m = it.get("media") or {}
        q = it.get("quote") or {}
        rx = "; ".join(f"{r.get('emoji')} {r.get('jid') or ''}".strip() for r in it.get("reactions") or [])
        out.append(_csv_row(it) + [local_text(it["ts"], tz), iso(it.get("sent_ts")) or "", q.get("id") or "", rx,
                                   "" if it.get("forward_score") is None else it["forward_score"],
                                   "yes" if it.get("bookmarked") else "",
                                   media_rel.get(m.get("file_id")) or media_rel.get(m.get("thumb_id")) or ""])
    return out


def chat_json(chat, rows, media_rel, store, meta) -> str:
    tz = _tz(meta)
    src = getattr(store, "src", None) or {}
    msgs = []
    for it in rows:
        o = {k: v for k, v in it.items() if k not in ("cursor",)}
        o["time_utc"], o["time_local"], o["time_unix"] = iso(it["ts"]), local_iso(it["ts"], tz), it["ts"]
        o["sent_utc"] = iso(it.get("sent_ts"))
        o["status_meaning"] = STATUS.get(it.get("status"))
        o["type_code"] = it.get("type")
        if it.get("media"):
            m = dict(it["media"])
            m["exported_file"] = media_rel.get(m.get("file_id"))
            m["exported_thumbnail"] = media_rel.get(m.get("thumb_id"))
            o["media"] = m
        msgs.append(o)
    doc = {"schema": CHAT_SCHEMA, "schema_version": 1, "generated_utc": now_iso(), "tool": f"Orchard {meta.get('version') or ''}",
           "case": {k: meta.get(k) for k in ("case_number", "exhibit", "examiner")},
           "source": {k: src.get(k) for k in ("domain", "path", "file_id", "working_sha256")},
           "time_zone": {"label": tz_label(tz), "offset_minutes": tz},
           "notes": ["status, type_code and event are stored codes; status_meaning is the commonly published meaning.",
                     "forward_score is ZMETADATA field 17 as stored."],
           "chat": {k: v for k, v in chat.items() if k not in ("last", "avatar")},
           "messages": msgs}
    return json.dumps(doc, ensure_ascii=False, indent=1, default=str)


def _render(store, ctx, i, chat, folder, single, include_media, meta, only=None, around_days=0, since=None, until=None,
            back=None) -> dict:
    """One chat's page, text, CSV, JSON and media list. Runs in this process or in a worker process."""
    rows = store.all_messages(chat["id"], ctx)
    if only == "bookmarked":
        rows = _keep_bookmarked(rows, around_days)
    if since is not None or until is not None:
        rows = [it for it in rows if it.get("ts") is not None and (since is None or it["ts"] >= since)
                and (until is None or it["ts"] < until)]
    media_rel: dict[str, str] = {}
    media: list[tuple[str, str]] = []
    if include_media:
        for it in rows:
            m = it.get("media") or {}
            for fid, suffix in ((m.get("file_id"), ""), (m.get("thumb_id"), "_thumbnail")):
                if not fid or fid in media_rel:
                    continue
                name = _media_name(it, m, fid, suffix)
                media_rel[fid] = "media/" + name
                media.append((fid, folder + "media/" + name))
    tz = _tz(meta)
    lines = _csv_rows(rows, media_rel, tz)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_HEADER + CSV_EXTRA)
    w.writerows(lines)
    every = ""
    if not single:
        b2 = io.StringIO()
        csv.writer(b2, lineterminator="\r\n").writerows([chat["name"], chat.get("jid") or ""] + ln for ln in lines)
        every = b2.getvalue()
    if back is None and not single:
        back = "../../index.html"
    page = chat_html(chat, rows, media_rel, store, meta, back=back, ctx=ctx)
    return {"i": i, "folder": folder, "csv": "﻿" + buf.getvalue(), "html": page, "every": every, "media": media,
            "txt": chat_txt(chat, rows, media_rel, meta), "json": chat_json(chat, rows, media_rel, store, meta),
            "n": len(rows), "m": len(media_rel)}


def index_html(listing, meta, src, n_msgs: int, chat_page: str = "index.html") -> str:
    """The list of exported chats. listing: [(chat, folder, messages, media files)]."""
    e = html.escape
    tz = _tz(meta)
    rows = "".join(
        f'<tr><td><a href="{e(folder)}{chat_page}">{e(c["name"] or "")}</a></td><td>{e(c.get("jid") or "")}</td>'
        f'<td>{"group" if c.get("kind") == "group" else "chat"}</td><td class="n">{n:,}</td><td class="n">{m:,}</td>'
        f'<td>{e(local_text(c.get("last_ts"), tz)[:16]) if c.get("last_ts") else ""}</td></tr>'
        for c, folder, n, m in listing)
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>WhatsApp export: {len(listing)} chats</title>
<style>body{{margin:0;font:14px/1.45 "Segoe UI",system-ui,-apple-system,sans-serif;background:#efeae2;color:#111b21}}
header{{padding:14px 22px;background:#008069;color:#fff}} header h1{{margin:0 0 4px;font-size:18px}}
header p{{margin:2px 0;font-size:12.5px;opacity:.9}} header code{{font-size:11.5px;overflow-wrap:anywhere}}
main{{max-width:1000px;margin:14px auto;padding:0 16px 40px}}
table{{border-collapse:collapse;width:100%;background:#fff;border-radius:8px;overflow:hidden;box-shadow:0 1px .5px rgba(11,20,26,.13)}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid #e9edef}} th{{color:#54656f;font-weight:600;font-size:12.5px;background:#f7f8fa}}
.n{{text-align:right;font-variant-numeric:tabular-nums}} a{{color:#027eb5}}
@media print{{header,th{{-webkit-print-color-adjust:exact;print-color-adjust:exact}} tr{{break-inside:avoid}}}}</style>
</head><body><header><h1>WhatsApp export: {len(listing):,} chats, {n_msgs:,} messages</h1>
<p>Case {e(str(meta.get('case_number') or ''))} · exhibit {e(str(meta.get('exhibit') or ''))} · examiner {e(str(meta.get('examiner') or ''))} · times in {e(tz_label(tz))}</p>
<p>Source: {e(str(src.get('path') or ''))} in {e(str(src.get('domain') or ''))} · working copy SHA-256 <code>{e(str(src.get('working_sha256') or ''))}</code></p>
<p>Exported {e(utc_text(time.time()))} UTC by Orchard {e(str(meta.get('version') or ''))}. manifest.csv lists the SHA-256 of every file.</p>
</header><main><table><thead><tr><th>Chat</th><th>ID</th><th>Kind</th><th class="n">Messages</th><th class="n">Media files</th><th>Last message ({e(tz_short(tz))})</th></tr></thead>
<tbody>{rows}</tbody></table></main></body></html>"""


_W: dict = {}


def _worker_init(case_folder: str, variant: str | None):
    from .case import Case
    from .wa import Store
    st = Store(Case(case_folder), variant)
    _W["store"], _W["ctx"] = st, st.bulk_context()


def _worker_render(args):
    return _render(_W["store"], _W["ctx"], *args)


def export_chats(store, backup, chat_ids=None, include_media: bool = True, meta: dict | None = None,
                 progress=None, cancel: threading.Event | None = None, nworkers: int | None = None,
                 processes: int | None = None, only: str | None = None, around_days: int = 0) -> dict:
    """Write the export and return {"path", "sha256", "chats", "messages", "media", "bytes", "seconds"}.

    chat_ids: a list of chat ids (in the order to export), or None for every chat.
    nworkers: threads that read media (default: by CPU count). processes: worker processes that render
    pages (default: by CPU count, used only for big exports; 0 = render here).
    only="bookmarked" keeps bookmarked messages, with around_days > 0 also every message within that many
    days of one; chats left empty are not exported."""
    meta = dict(meta or {})
    if meta.get("tz_minutes") is None:
        meta["tz_minutes"] = case_tz(store.case.load_meta())
    t0 = time.monotonic()
    every = store.chats("all")
    by_id = {c["id"]: c for c in every}
    if chat_ids is None:
        chats = sorted(every, key=lambda c: -(c.get("last_ts") or 0))
    else:
        missing = [i for i in chat_ids if i not in by_id]
        if missing:
            raise KeyError(f"No such chat: {missing[0]}")
        chats = [by_id[i] for i in dict.fromkeys(chat_ids)]
    if not chats:
        raise ValueError("Choose at least one chat to export.")
    single = len(chats) == 1
    stamp = now_iso().replace(":", "").replace("-", "")[:15]
    label = chats[0]["name"] if single else ("all_chats" if chat_ids is None else f"{len(chats)}_chats")
    base = safe_name(f"WhatsApp_{label}_{stamp}", 70)
    from .export import guard
    exports = store.case.folder / "exports"
    exports.mkdir(exist_ok=True)
    out_dir = None
    for n in range(1, 1000):  # a new folder each time: exports never replace earlier ones
        cand = exports / (f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}_{base}" + ("" if n == 1 else f"-{n}"))
        try:
            cand.mkdir()
        except FileExistsError:
            continue
        out_dir = cand
        break
    if out_dir is None:
        raise FileExistsError("Could not find a free folder name in exports/.")
    guard(store.case, out_dir)
    zpath = out_dir / (base + ".zip")
    part = zpath.with_name(zpath.name + ".part")
    manifest: list[tuple[str, int, str]] = []
    total_msgs = sum(c.get("count") or 0 for c in chats) or 1
    state = {"msgs": 0, "media_done": 0, "media_total": 0}

    def tick(phase, frac, msg):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if progress:
            progress(phase, frac, msg)

    z = zipfile.ZipFile(part, "w", allowZip64=True)
    try:
        def put_text(arc: str, text: str):
            data = text.encode("utf-8")
            z.writestr(zipfile.ZipInfo(f"{base}/{arc}", time.gmtime()[:6]), data, compress_type=TEXT, compresslevel=6)
            manifest.append((arc, len(data), hashlib.sha256(data).hexdigest()))

        # ---------------------------------------------------------------- pages and tables
        media_jobs: dict[str, list[str]] = {}   # file_id -> every place in the ZIP it goes
        all_csv = io.StringIO()
        csv.writer(all_csv, lineterminator="\r\n").writerow(["chat", "chat_jid"] + CSV_HEADER + CSV_EXTRA)
        listing = {}
        want_media = include_media and backup is not None
        tasks = [(i, chat, "" if single else f"chats/{_dir_name(i, chat)}/", single, want_media, meta, only, around_days)
                 for i, chat in enumerate(chats, start=1)]

        def take(r):
            if only and not r["n"]:
                state["msgs"] += chats[r["i"] - 1].get("count") or 0
                return
            put_text(r["folder"] + "chat.csv", r["csv"])
            put_text(r["folder"] + "index.html", r["html"])
            put_text(r["folder"] + "chat.txt", r["txt"])
            put_text(r["folder"] + "chat.json", r["json"])
            all_csv.write(r["every"])
            for fid, arc in r["media"]:
                media_jobs.setdefault(fid, []).append(arc)
            chat = chats[r["i"] - 1]
            listing[r["i"]] = (chat, r["folder"], r["n"], r["m"])
            state["msgs"] += r["n"]
            tick("pages", min(1.0, state["msgs"] / total_msgs), f"Chat {len(listing):,} of {len(chats):,}: {chat['name']}")

        nproc = min(8, os.cpu_count() or 1) if processes is None else processes
        auto = processes is None
        done_i: set = set()
        if nproc > (2 if auto else 0) and len(chats) > 1 and (total_msgs >= PROCESS_MIN_MESSAGES or not auto):
            px = None
            try:  # pages are CPU work: render chats in several processes at once
                px = ProcessPoolExecutor(max_workers=nproc, initializer=_worker_init,
                                         initargs=(str(store.case.folder), store.src.get("artifact")))
                futs = [px.submit(_worker_render, t) for t in tasks]
                for fu in futs:
                    r = fu.result()
                    take(r)
                    done_i.add(r["i"])
            except Cancelled:
                raise
            except Exception:  # any trouble with worker processes: finish in this process
                pass
            finally:
                if px is not None:
                    px.shutdown(wait=True, cancel_futures=True)
        ctx = None
        for t in tasks:
            if t[0] in done_i:
                continue
            if ctx is None:
                ctx = store.bulk_context()
            take(_render(store, ctx, *t))

        # ---------------------------------------------------------------- media, in parallel
        state["media_total"] = len(media_jobs)
        media_bytes = 0
        if media_jobs:
            bfs = {}
            for fid in media_jobs:
                bf = backup.by_id(fid)
                if bf and bf.is_file:
                    bfs[fid] = bf
            order = sorted(bfs, key=lambda f: media_jobs[f][0])
            total_bytes = sum(bfs[f].size or 0 for f in order) or 1

            def read(fid):
                if cancel is not None and cancel.is_set():
                    return fid, None, None
                bf = bfs[fid]
                if (bf.size or 0) > IN_MEMORY:
                    return fid, None, "stream"
                data = b"".join(backup.iter_plain(bf))
                return fid, data, hashlib.sha256(data).hexdigest()

            n = nworkers or default_workers()
            pending = set()
            it = iter(order)
            with ThreadPoolExecutor(max_workers=n) as ex:
                def refill():
                    while len(pending) < n * 2:
                        fid = next(it, None)
                        if fid is None:
                            return
                        pending.add(ex.submit(read, fid))
                refill()
                while pending:
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for fu in done:
                        pending.discard(fu)
                        fid, data, digest = fu.result()
                        if data is None and digest is None:
                            continue
                        for arc in media_jobs[fid]:
                            info = zipfile.ZipInfo(f"{base}/{arc}", time.gmtime()[:6])
                            info.compress_type = RAW
                            if data is not None:
                                z.writestr(info, data)
                                manifest.append((arc, len(data), digest))
                            else:  # large: stream it through, hashing as it goes
                                h, size = hashlib.sha256(), 0
                                with z.open(info, "w", force_zip64=True) as w:
                                    for chunk in backup.iter_plain(bfs[fid]):
                                        w.write(chunk)
                                        h.update(chunk)
                                        size += len(chunk)
                                manifest.append((arc, size, h.hexdigest()))
                        media_bytes += bfs[fid].size or 0
                        state["media_done"] += 1
                        tick("media", min(1.0, media_bytes / total_bytes),
                             f"Media {state['media_done']:,} of {len(order):,}")
                    refill()

        # ---------------------------------------------------------------- overview, readme, manifest
        listing = [listing[k] for k in sorted(listing)]
        if not listing:
            raise ValueError("No bookmarked messages in the chosen chats." if only else "Nothing to export.")
        n_msgs = sum(x[2] for x in listing)
        if not single:
            put_text("all_messages.csv", "\ufeff" + all_csv.getvalue())
            put_text("index.html", index_html(listing, meta, store.src, n_msgs))
        what = (f"Chat: {chats[0]['name']} ({chats[0].get('jid')})\n" if single else
                f"Chats: {len(listing)}{' (every chat in the database)' if chat_ids is None and not only else ''}\n")
        if only == "bookmarked":
            what += ("Messages: bookmarked ones only\n" if not around_days else
                     f"Messages: bookmarked ones and every message within {around_days} day(s) of one\n")
        put_text("README.txt",
                 f"Offline export of WhatsApp chats, made by Orchard {meta.get('version', '')}.\n{what}"
                 f"Messages: {n_msgs}\nMedia files: {len(media_jobs) if include_media else 'not included'}\n"
                 f"Case: {meta.get('case_number', '')}  Exhibit: {meta.get('exhibit', '')}  Examiner: {meta.get('examiner', '')}\n"
                 f"Source database: {store.src['domain']}/{store.src['path']} (backup file {store.src['file_id']})\n"
                 f"Working copy SHA-256: {store.src['working_sha256']}\nGenerated: {now_iso()}\n"
                 f"Times: UTC and {tz_label(_tz(meta))}. Open index.html in any browser; it needs no network.\n"
                 "Each chat: index.html (looks like WhatsApp), chat.txt (WhatsApp's own export format, local time),\n"
                 "chat.csv (opens in Excel) and chat.json (schema orchard.whatsapp.chat).\n"
                 "manifest.csv lists the SHA-256 of every file in this folder.\n")
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["file", "size", "sha256"])
        for arc, size, digest in sorted(manifest):
            w.writerow([arc, size, digest])
        data = buf.getvalue().encode("utf-8")
        z.writestr(zipfile.ZipInfo(f"{base}/manifest.csv", time.gmtime()[:6]), data, compress_type=TEXT)
        z.close()
    except BaseException:
        z.close()
        part.unlink(missing_ok=True)
        try:
            out_dir.rmdir()
        except OSError:
            pass
        raise
    try:
        tick("seal", 0.5, "Hashing the export")
        h = hashlib.sha256()
        with open(part, "rb") as f:
            for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
                h.update(chunk)
        if zpath.exists():
            raise FileExistsError(f"{zpath.name} already exists")
        os.rename(part, zpath)
    except BaseException:
        part.unlink(missing_ok=True)
        try:
            out_dir.rmdir()
        except OSError:
            pass
        raise
    return {"path": str(zpath), "name": f"{out_dir.name}/{zpath.name}", "sha256": h.hexdigest(), "bytes": zpath.stat().st_size,
            "chats": len(listing), "messages": n_msgs, "media": len(media_jobs) if include_media else 0,
            "seconds": round(time.monotonic() - t0, 2)}


def export_to_sink(store, backup, sink, prefix: str, chat_ids=None, include_media: bool = True, meta: dict | None = None,
                   progress=None, cancel: threading.Event | None = None, only: str | None = None, around_days: int = 0,
                   since: float | None = None, until: float | None = None, nworkers: int | None = None) -> dict:
    """Write chats into an Export centre export (export.py sink) under `prefix` (e.g. "whatsapp/"):
    index.html, then <NNN>_<chat>/chat.html, chat.txt, chat.csv, chat.json and media/.
    progress(fraction, message); chats left empty by the limits are not written."""
    meta = dict(meta or {})
    if meta.get("tz_minutes") is None:
        meta["tz_minutes"] = case_tz(store.case.load_meta())
    every = store.chats("all")
    by_id = {c["id"]: c for c in every}
    chats = (sorted(every, key=lambda c: -(c.get("last_ts") or 0)) if chat_ids is None
             else [by_id[i] for i in dict.fromkeys(chat_ids) if i in by_id])
    src_label = f"WhatsApp {store.src.get('domain')}/{store.src.get('path')}"

    def tick(frac, msg):
        if cancel is not None and cancel.is_set():
            from .export import Cancelled as XCancelled
            raise XCancelled()
        if progress:
            progress(frac, msg)

    ctx = store.bulk_context()
    listing, media_jobs = [], {}
    limited = bool(only or since is not None or until is not None)
    for i, chat in enumerate(chats, start=1):
        tick(0.5 * i / max(1, len(chats)), f"WhatsApp chat {i:,} of {len(chats):,}: {chat['name']}")
        folder = f"{prefix}{_dir_name(i, chat)}/"
        r = _render(store, ctx, i, chat, folder, False, include_media and backup is not None, meta, only, around_days,
                    since, until, "../index.html")
        if limited and not r["n"]:
            continue
        src = f"{src_label}, chat {chat.get('jid') or chat['id']}"
        sink.write(folder + "chat.html", r["html"].encode("utf-8"), source=src)
        sink.write(folder + "chat.txt", r["txt"].encode("utf-8"), source=src)
        sink.write(folder + "chat.csv", r["csv"].encode("utf-8"), source=src)
        sink.write(folder + "chat.json", r["json"].encode("utf-8"), source=src)
        for fid, arc in r["media"]:
            media_jobs.setdefault(fid, []).append(arc)
        listing.append((chat, folder[len(prefix):], r["n"], r["m"]))
    n_msgs = sum(x[2] for x in listing)
    if listing:
        sink.write(prefix + "index.html", index_html(listing, meta, store.src, n_msgs, "chat.html").encode("utf-8"),
                   source=f"List of the exported WhatsApp chats ({src_label})")
    done = 0
    if media_jobs and backup is not None:
        bfs = {}
        for fid in media_jobs:
            bf = backup.by_id(fid)
            if bf and bf.is_file:
                bfs[fid] = bf
        order = sorted(bfs, key=lambda f: media_jobs[f][0])

        def read(fid):
            if cancel is not None and cancel.is_set():
                return fid, None
            if (bfs[fid].size or 0) > IN_MEMORY:
                return fid, None
            return fid, b"".join(backup.iter_plain(bfs[fid]))

        n = nworkers or default_workers()
        with ThreadPoolExecutor(max_workers=n) as ex:
            for start in range(0, len(order), n * 4):  # bounded memory: a few batches in flight
                for fid, data in ex.map(read, order[start:start + n * 4]):
                    bf = bfs[fid]
                    for arc in media_jobs[fid]:
                        what = f"WhatsApp media {bf.domain}/{bf.relative_path} (backup file {fid})"
                        sink.write(arc, data if data is not None else backup.iter_plain(bf), source=what)
                    done += 1
                    tick(0.5 + 0.5 * done / max(1, len(order)), f"WhatsApp media {done:,} of {len(order):,}")
    return {"chats": len(listing), "messages": n_msgs, "media": done}

