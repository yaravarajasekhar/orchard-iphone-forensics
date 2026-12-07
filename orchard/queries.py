"""Read-side queries used by the UI. All paginated so the UI stays instant."""
from __future__ import annotations

import datetime as dt
import json
import plistlib
import re
import sqlite3

from . import nska
from .util import open_sqlite_ro, open_sqlite_working

PAGE = 300


def _rows(cur) -> list[dict]:
    return [dict(r) for r in cur.fetchall()]


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def meta(con) -> dict:
    out = {}
    for r in con.execute("SELECT key, value FROM meta"):
        k, v = r["key"], r["value"]
        if k.startswith("device."):
            out.setdefault("device", {})[k[7:]] = _j(v, v)
        else:
            out[k] = v
    return out


def overview(con) -> dict:
    m = meta(con)
    counts = {
        "messages": con.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
        "conversations": con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
        "calls": con.execute("SELECT COUNT(*) FROM calls").fetchone()[0],
        "contacts": con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
        "files": con.execute("SELECT COUNT(*) FROM files WHERE flags=1").fetchone()[0],
        "bytes": con.execute("SELECT COALESCE(SUM(size),0) FROM files WHERE flags=1").fetchone()[0],
        "media": con.execute("SELECT COUNT(*) FROM messages WHERE attachments != '[]'").fetchone()[0],
        "flagged": con.execute("SELECT COUNT(*) FROM messages WHERE flags IS NOT NULL").fetchone()[0],
        "bookmarks": con.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0],
    }
    by_app = _rows(con.execute("SELECT app, COUNT(*) AS n FROM messages GROUP BY app ORDER BY n DESC"))
    days = _rows(con.execute("""
        SELECT date(ts, 'unixepoch') AS day, COUNT(*) AS n FROM messages WHERE ts IS NOT NULL
        GROUP BY day ORDER BY day"""))
    call_days = _rows(con.execute("""
        SELECT date(ts, 'unixepoch') AS day, COUNT(*) AS n FROM calls WHERE ts IS NOT NULL
        GROUP BY day ORDER BY day"""))
    span = con.execute("SELECT MIN(ts), MAX(ts) FROM (SELECT ts FROM messages UNION ALL SELECT ts FROM calls)").fetchone()
    top = _rows(con.execute("""SELECT id, app, title, msg_count, last_ts, media_count, flagged_count, is_group
        FROM conversations ORDER BY msg_count DESC LIMIT 6"""))
    return {"meta": m, "counts": counts, "by_app": by_app, "days": days, "call_days": call_days,
            "span": list(span) if span else [None, None], "top": top,
            "artifacts": _rows(con.execute("SELECT * FROM artifacts ORDER BY id")),
            "system": _rows(con.execute("SELECT * FROM system_artifacts")),
            "apps": apps(con)}


CHAT_PARSERS = {"net.whatsapp.WhatsApp": "whatsapp", "net.whatsapp.WhatsAppSMB": "whatsapp_business"}


def apps(con) -> list[dict]:
    order = "CASE verdict WHEN 'excluded' THEN 0 WHEN 'present' THEN 1 WHEN 'settings_only' THEN 2 ELSE 3 END"
    out = _rows(con.execute(f"SELECT * FROM apps ORDER BY {order}, name"))
    arts = {r["id"]: r for r in _rows(con.execute("SELECT * FROM artifacts"))}
    for a in out:
        a["domains"] = _j(a["domains"], [])
        # "parsed" means messages were actually read, not merely that a parser exists for the app
        art = arts.get(CHAT_PARSERS.get(a["bundle_id"], ""))
        a["parsed"] = 1 if art and art["status"] == "parsed" and (art["records"] or 0) > 0 else 0
        a["chat_records"] = art["records"] if art else None
        a["chat_status"] = art["status"] if art else None
        a["chat_note"] = art["note"] if art else None
    return out


def conversations(con, q: str | None = None, app: str | None = None) -> list[dict]:
    sql = "SELECT * FROM conversations WHERE 1=1"
    args = []
    if app:
        sql += " AND app = ?"
        args.append(app)
    if q:
        sql += " AND (title LIKE ? OR ident LIKE ? OR participants LIKE ?)"
        args += [f"%{q}%"] * 3
    sql += " ORDER BY last_ts DESC"
    out = _rows(con.execute(sql, args))
    for c in out:
        c["participants"] = _j(c["participants"], [])
        c["extra"] = _j(c["extra"], {})
        if c.get("preview") is None:  # cases indexed before previews were stored
            last = con.execute("SELECT body, kind, direction FROM messages WHERE conv_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                               (c["id"],)).fetchone()
            c["preview"] = (last["body"] or f"[{last['kind']}]") if last else ""
            c["preview_out"] = bool(last and last["direction"] == "out")
        c["preview_out"] = bool(c.get("preview_out"))
    return out


def _msg(r: dict, bookmarks: set) -> dict:
    r["attachments"] = _j(r.get("attachments"), [])
    r["extra"] = _j(r.get("extra"), {})
    r["flags"] = r["flags"].split(",") if r.get("flags") else []
    r["bookmarked"] = r["id"] in bookmarks
    return r


def messages(con, conv: int, after=None, before=None, around=None, limit=PAGE) -> dict:
    limit = max(1, min(int(limit or PAGE), 2000))
    bms = {r[0] for r in con.execute("SELECT ref FROM bookmarks WHERE kind='message'")}
    cols = "id, conv_id, app, ts, direction, sender, sender_name, body, kind, status, attachments, extra, flags"
    if around:
        pivot = con.execute("SELECT ts, id FROM messages WHERE id=?", (around,)).fetchone()
        if not pivot:
            return {"items": [], "has_before": False, "has_after": False}
        half = limit // 2
        a = _rows(con.execute(f"SELECT {cols} FROM messages WHERE conv_id=? AND (ts, id) < (?, ?) "
                              f"ORDER BY ts DESC, id DESC LIMIT ?", (conv, pivot["ts"], pivot["id"], half)))
        b = _rows(con.execute(f"SELECT {cols} FROM messages WHERE conv_id=? AND (ts, id) >= (?, ?) "
                              f"ORDER BY ts, id LIMIT ?", (conv, pivot["ts"], pivot["id"], half + 1)))
        items = list(reversed(a)) + b
        has_before, has_after = len(a) == half, len(b) == half + 1
    elif before:
        ts, mid = before
        a = _rows(con.execute(f"SELECT {cols} FROM messages WHERE conv_id=? AND (ts, id) < (?, ?) "
                              f"ORDER BY ts DESC, id DESC LIMIT ?", (conv, ts, mid, limit)))
        items = list(reversed(a))
        has_before, has_after = len(a) == limit, True
    else:
        if after:
            ts, mid = after
            items = _rows(con.execute(f"SELECT {cols} FROM messages WHERE conv_id=? AND (ts, id) > (?, ?) "
                                      f"ORDER BY ts, id LIMIT ?", (conv, ts, mid, limit)))
            has_before = True
        else:
            items = _rows(con.execute(f"SELECT {cols} FROM messages WHERE conv_id=? ORDER BY COALESCE(ts, 0), id LIMIT ?",
                                      (conv, limit)))
            has_before = False
        has_after = len(items) == limit
    return {"items": [_msg(r, bms) for r in items], "has_before": has_before, "has_after": has_after}


_FTS_SAFE = re.compile(r'[^\w\s@.+-]', re.UNICODE)


def fts_query(q: str) -> str:
    terms = [t for t in _FTS_SAFE.sub(" ", q).split() if t]
    return " ".join(f'"{t}"*' for t in terms)


def search(con, q: str, limit=200) -> dict:
    fq = fts_query(q or "")
    if not fq:
        return {"messages": [], "contacts": [], "calls": [], "items": []}
    from . import indic  # Indian scripts: the word index splits words at vowel signs (see indic.py)
    fallback = indic.needs_fallback(q)
    msgs, its = indic.search_text(con, q, limit) if fallback else (None, [])
    if msgs is None:
        msgs = _rows(con.execute(f"""
        SELECT m.id, m.conv_id, m.app, m.ts, m.direction, m.sender_name, m.kind,
               snippet(messages_fts, 0, '\u0002', '\u0003', '…', 14) AS snippet, c.title AS conv_title
        FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid JOIN conversations c ON c.id = m.conv_id
        WHERE messages_fts MATCH ? ORDER BY m.ts DESC LIMIT ?""", (fq, limit)))
    like = f"%{q}%"
    cts = _rows(con.execute("SELECT id, name, org, phones, emails FROM contacts WHERE name LIKE ? OR phones LIKE ? "
                            "OR emails LIKE ? OR org LIKE ? LIMIT 20", (like, like, like, like)))
    cls = _rows(con.execute("SELECT * FROM calls WHERE address LIKE ? OR name LIKE ? ORDER BY ts DESC LIMIT 20",
                            (like, like)))
    for c in cts:
        c["phones"] = _j(c["phones"], [])
        c["emails"] = _j(c["emails"], [])
    if has_items(con) and not fallback:
        its = _rows(con.execute("""
            SELECT i.id, i.kind, i.ts, i.title, i.url, snippet(items_fts, -1, '\u0002', '\u0003', '…', 14) AS snippet
            FROM items_fts JOIN items i ON i.id = items_fts.rowid
            WHERE items_fts MATCH ? ORDER BY i.ts DESC LIMIT 50""", (fq,)))
    return {"messages": msgs, "contacts": cts, "calls": cls, "items": its}


def message_detail(con, mid: int) -> dict | None:
    r = con.execute("SELECT * FROM messages WHERE id=?", (mid,)).fetchone()
    if not r:
        return None
    d = _msg(dict(r), {x[0] for x in con.execute("SELECT ref FROM bookmarks WHERE kind='message'")})
    src = con.execute("SELECT * FROM sources WHERE id=?", (d["source_id"],)).fetchone()
    d["source"] = dict(src) if src else None
    conv = con.execute("SELECT id, title, app, ident, is_group FROM conversations WHERE id=?", (d["conv_id"],)).fetchone()
    d["conversation"] = dict(conv) if conv else None
    return d


def calls(con, q=None, direction=None) -> list[dict]:
    sql = "SELECT * FROM calls WHERE 1=1"
    args = []
    if q:
        sql += " AND (address LIKE ? OR name LIKE ?)"
        args += [f"%{q}%"] * 2
    if direction:
        sql += " AND direction = ?"
        args.append(direction)
    return _rows(con.execute(sql + " ORDER BY ts DESC", args))


def contacts(con, q=None) -> list[dict]:
    from .parsers.common import norm_identifier
    sql = "SELECT * FROM contacts"
    args = []
    if q:
        sql += " WHERE name LIKE ? OR phones LIKE ? OR emails LIKE ? OR org LIKE ?"
        args = [f"%{q}%"] * 4
    out = _rows(con.execute(sql + " ORDER BY name COLLATE NOCASE", args))
    per_ident: dict[str, int] = {}
    for r in con.execute("SELECT sender, COUNT(*) AS n FROM messages WHERE sender IS NOT NULL GROUP BY sender"):
        k = norm_identifier(r["sender"])
        if k:
            per_ident[k] = per_ident.get(k, 0) + r["n"]
    call_ident: dict[str, int] = {}
    for r in con.execute("SELECT address, COUNT(*) AS n FROM calls GROUP BY address"):
        k = norm_identifier(r["address"])
        if k:
            call_ident[k] = call_ident.get(k, 0) + r["n"]
    for c in out:
        c["phones"] = _j(c["phones"], [])
        c["emails"] = _j(c["emails"], [])
        keys = {norm_identifier(i.get("value")) for i in c["phones"] + c["emails"]} - {None}
        c["message_count"] = sum(per_ident.get(k, 0) for k in keys)
        c["call_count"] = sum(call_ident.get(k, 0) for k in keys)
    return out


def domains(con) -> list[dict]:
    rows = _rows(con.execute("""SELECT domain, COUNT(*) AS files, COALESCE(SUM(size),0) AS bytes FROM files
        WHERE flags=1 GROUP BY domain ORDER BY domain"""))
    for r in rows:
        d = r["domain"]
        r["group"] = ("Apps" if d.startswith("AppDomain-") else "App groups" if d.startswith("AppDomainGroup-")
                      else "App extensions" if d.startswith("AppDomainPlugin-") else "System")
    return rows


def list_dir(con, domain: str, parent: str) -> dict:
    parent = parent.strip("/")
    files = _rows(con.execute("SELECT * FROM files WHERE domain=? AND parent=? ORDER BY flags DESC, name COLLATE NOCASE",
                              (domain, parent)))
    # directories that exist only implicitly
    prefix = parent + "/" if parent else ""
    # files below each sub-folder, counted in one pass (one query per folder took seconds on big folders)
    below: dict[str, list] = {}
    for r in con.execute("SELECT path, size FROM files WHERE domain=? AND path LIKE ? AND flags=1", (domain, prefix + "%")):
        p = r["path"]
        if not p.startswith(prefix):  # LIKE ignores case and treats _ and % as wildcards
            continue
        rest = p[len(prefix):]
        if "/" in rest:
            c = below.setdefault(rest.split("/", 1)[0], [0, 0])
            c[0] += 1
            c[1] += r["size"] or 0
    have = {f["name"] for f in files if f["flags"] == 2}
    for s in sorted(set(below) - have):
        files.insert(0, {"file_id": None, "domain": domain, "path": prefix + s, "name": s, "parent": parent,
                         "flags": 2, "size": None, "mtime": None})
    for f in files:
        if f["flags"] == 2:
            f["child_files"], f["child_bytes"] = below.get(f["name"], (0, 0))
    return {"domain": domain, "parent": parent, "items": files}


def find_files(con, q: str, limit=200) -> list[dict]:
    return _rows(con.execute("SELECT * FROM files WHERE flags=1 AND (path LIKE ? OR domain LIKE ?) ORDER BY size DESC LIMIT ?",
                             (f"%{q}%", f"%{q}%", limit)))


def timeline(con, start=None, end=None, kinds=None, limit=500, offset=0) -> list[dict]:
    kinds = kinds or ["message", "call"]
    # each source is read in time order through its own index and stops after offset+limit rows, so a page
    # never sorts the whole case (one sort over every message, call and record took seconds on big phones)
    rng, rng_args = "", []
    if start:
        rng += " AND {ts} >= ?"
        rng_args.append(float(start))
    if end:
        rng += " AND {ts} <= ?"
        rng_args.append(float(end))
    n = int(limit) + int(offset)
    parts, args = [], []

    def part(sql, ts, where=""):
        parts.append(f"SELECT * FROM ({sql} WHERE {where}{ts} IS NOT NULL{rng.format(ts=ts)} ORDER BY {ts} LIMIT {n})")
        args.extend(rng_args)
    if "message" in kinds:
        part("""SELECT 'message' AS kind, m.id AS ref, m.ts AS ts, m.app AS app,
            CASE WHEN m.direction='out' THEN 'Sent' WHEN m.direction='system' THEN 'Event' ELSE 'Received' END AS action,
            COALESCE(c.title, '') AS who, COALESCE(m.body, '[' || m.kind || ']') AS detail, m.conv_id AS conv_id
            FROM messages m LEFT JOIN conversations c ON c.id=m.conv_id""", "m.ts")
    if "call" in kinds:
        part("""SELECT 'call' AS kind, id AS ref, ts AS ts, app AS app,
            CASE direction WHEN 'out' THEN 'Outgoing call' WHEN 'in' THEN 'Incoming call' ELSE 'Missed call' END AS action,
            COALESCE(name, address) AS who, call_type || ' · ' || CAST(CAST(duration AS INTEGER) AS TEXT) || ' s' AS detail,
            NULL AS conv_id FROM calls""", "ts")
    if "file" in kinds:
        part("""SELECT 'file' AS kind, rowid AS ref, mtime AS ts, domain AS app, 'File modified' AS action, name AS who,
            path AS detail, NULL AS conv_id FROM files""", "mtime", "flags=1 AND ")
    if "item" in kinds and has_items(con):
        part("""SELECT 'item' AS kind, id AS ref, ts AS ts, kind AS app, COALESCE(ts_label, '') AS action,
            COALESCE(title, '') AS who, COALESCE(url, substr(body, 1, 200), '') AS detail, NULL AS conv_id FROM items""",
             "ts")
    if not parts:
        return []
    sql = "SELECT * FROM (" + " UNION ALL ".join(parts) + ") ORDER BY ts LIMIT ? OFFSET ?"
    return _rows(con.execute(sql, args + [int(limit), int(offset)]))


def bookmarks(con) -> list[dict]:
    out = []
    for b in _rows(con.execute("SELECT * FROM bookmarks ORDER BY created")):
        if b["kind"] == "message":
            m = con.execute("""SELECT m.id, m.ts, m.app, m.direction, m.sender_name, m.body, m.kind, m.conv_id,
                c.title AS conv_title FROM messages m JOIN conversations c ON c.id=m.conv_id WHERE m.id=?""",
                            (b["ref"],)).fetchone()
            b["item"] = dict(m) if m else None
        elif b["kind"] == "call":
            c = con.execute("SELECT * FROM calls WHERE id=?", (b["ref"],)).fetchone()
            b["item"] = dict(c) if c else None
        elif b["kind"] == "item":
            b["item"] = item_detail(con, b["ref"])
        out.append(b)
    return out


# --------------------------------------------------------------- previews
def sniff(head: bytes, name: str = "") -> str:
    n = name.lower()
    if head.startswith(b"SQLite format 3\x00"):
        return "sqlite"
    if head.startswith(b"bplist00") or (head.lstrip().startswith(b"<?xml") and b"plist" in head[:400]):
        return "plist"
    if head.startswith(b"\x89PNG") or head[:3] == b"\xff\xd8\xff" or head[:6] in (b"GIF87a", b"GIF89a") \
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftyphevc"):
        return "heic"
    if head[4:8] == b"ftyp":
        return "video"
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"OggS") or n.endswith((".opus", ".m4a", ".mp3", ".caf", ".aac", ".amr")):
        return "audio"
    if not head:
        return "empty"
    sample = head[:4096]
    try:
        txt = sample.decode("utf-8")
        ctrl = sum(1 for ch in txt if ord(ch) < 9 or 13 < ord(ch) < 32)
        if ctrl <= len(txt) * 0.02:
            return "text"
    except UnicodeDecodeError:
        pass
    return "binary"


MIME = {"image": None, "pdf": "application/pdf", "video": "video/mp4", "audio": "audio/ogg"}


def image_mime(head: bytes) -> str:
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if head[:3] == b"GIF":
        return "image/gif"
    if head[:4] == b"RIFF":
        return "image/webp"
    return "application/octet-stream"


def _plain(o, depth=0):
    if depth > 40:
        return "…"
    if isinstance(o, dict):
        return {str(k): _plain(v, depth + 1) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v, depth + 1) for v in o[:2000]]
    if isinstance(o, (bytes, bytearray)):
        b = bytes(o)
        if b.startswith(b"bplist00"):
            try:
                return {"$embedded_plist": _plain(plistlib.loads(b), depth + 1)}
            except Exception:
                pass
        return {"$bytes": len(b), "hex": b[:64].hex()}
    if isinstance(o, dt.datetime):
        return o.isoformat()
    if isinstance(o, plistlib.UID):
        return {"$uid": o.data}
    return o


def preview_plist(data: bytes) -> dict:
    pl = plistlib.loads(data)
    out = {"type": "plist", "value": _plain(pl)}
    if isinstance(pl, dict) and pl.get("$archiver") == "NSKeyedArchiver":
        try:
            out["unarchived"] = _plain(nska.unarchive(pl))
        except Exception:
            pass
    return out


def hexdump(b: bytes, width=16) -> str:
    lines = []
    for i in range(0, len(b), width):
        chunk = b[i:i + width]
        hx = " ".join(f"{x:02x}" for x in chunk)
        asc = "".join(chr(x) if 32 <= x < 127 else "." for x in chunk)
        lines.append(f"{i:08x}  {hx:<{width * 3}} {asc}")
    return "\n".join(lines)


def sqlite_tables(path) -> list[dict]:
    con = open_sqlite_working(path)
    out = []
    for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
        try:
            n = con.execute(f'SELECT COUNT(*) FROM "{r[0]}"').fetchone()[0]
        except sqlite3.DatabaseError:
            n = None
        out.append({"name": r[0], "rows": n})
    con.close()
    return out


def sqlite_rows(path, table: str, offset=0, limit=100, focus=None) -> dict:
    """A page of a table in rowid order; with `focus` (a rowid), the page that holds that row."""
    con = open_sqlite_working(path)
    names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if table not in names:
        raise ValueError("no such table")
    if focus is not None:
        pos = con.execute(f'SELECT COUNT(*) FROM "{table}" WHERE rowid < ?', (int(focus),)).fetchone()[0]
        offset = pos - pos % int(limit)
    cur = con.execute(f'SELECT rowid AS __rowid, * FROM "{table}" ORDER BY rowid LIMIT ? OFFSET ?', (int(limit), int(offset)))
    cols = [d[0] for d in cur.description]
    rows = []
    for r in cur.fetchall():
        row = []
        for v in r:
            if isinstance(v, (bytes, bytearray)):
                b = bytes(v)
                row.append({"$bytes": len(b), "hex": b[:48].hex(), "plist": b.startswith(b"bplist00")})
            else:
                row.append(v)
        rows.append(row)
    total = con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    con.close()
    return {"columns": cols, "rows": rows, "total": total, "offset": offset, "focus": focus}


# ------------------------------------------- other iOS artifacts (Safari, Notes, Photos, ...)
ITEM_KINDS = {"safari_history": "Safari history", "safari_bookmark": "Safari bookmark", "safari_tab": "Safari tab",
              "note": "Note", "photo": "Photo or video", "calendar_event": "Calendar event", "reminder": "Reminder",
              "voicemail": "Voicemail", "wifi_network": "Wi-Fi network", "account": "Account",
              "app_installed": "Installed app", "permission": "App permission", "data_usage": "Network data use",
              "bluetooth_device": "Bluetooth device", "sim": "SIM record", "setting": "Device setting",
              "text_replacement": "Text replacement", "interaction": "Interaction", "recent": "Recent address",
              "voice_memo": "Voice memo", "maps_history": "Maps history", "health_steps": "Steps",
              "health_workout": "Workout"}


def _item_fields() -> dict:
    from .parsers import accounts, calendar, notes, photos, reminders, safari, voicemail, wifi
    from .parsers import device, health, maps, people, voicememos
    out = {}
    for mod in (safari, notes, photos, calendar, reminders, voicemail, wifi, accounts, device, people, voicememos,
                maps, health):
        out.update(mod.FIELDS)
    return out


def has_items(con) -> bool:
    """Cases indexed before these artifacts were parsed have no items table until they are indexed again."""
    return con.execute("SELECT 1 FROM sqlite_master WHERE name='items'").fetchone() is not None


def _item(r: dict, bookmarks: set) -> dict:
    r["data"] = _j(r.get("data"), {})
    r["flags"] = r["flags"].split(",") if r.get("flags") else []
    r["bookmarked"] = r["id"] in bookmarks
    return r


def items(con, kind: str, q: str | None = None, flag: str | None = None, offset=0, limit=200) -> dict:
    """One page of records of one kind, newest first (records without a time last)."""
    limit = max(1, min(int(limit or 200), 1000))
    offset = max(0, int(offset or 0))
    if not has_items(con):
        return {"items": [], "total": 0, "offset": 0, "limit": limit, "flags": {}}
    where, args = "i.kind = ?", [kind]
    if flag:
        where += " AND (',' || i.flags || ',') LIKE ?"
        args.append(f"%,{flag},%")
    join = ""
    fq = fts_query(q or "")
    if fq:
        join = "JOIN items_fts ON items_fts.rowid = i.id"
        where += " AND items_fts MATCH ?"
        args.append(fq)
    total = con.execute(f"SELECT COUNT(*) FROM items i {join} WHERE {where}", args).fetchone()[0]
    rows = _rows(con.execute(f"SELECT i.* FROM items i {join} WHERE {where} "
                             f"ORDER BY i.ts IS NULL, i.ts DESC, i.id DESC LIMIT ? OFFSET ?", args + [limit, offset]))
    bms = {r[0] for r in con.execute("SELECT ref FROM bookmarks WHERE kind='item'")}
    out = []
    for r in rows:
        r = _item(r, bms)
        r["data"].pop("raw", None)  # the stored row is in the detail view
        out.append(r)
    counts = {}
    for r in con.execute("SELECT flags, COUNT(*) AS n FROM items WHERE kind=? AND flags IS NOT NULL GROUP BY flags", (kind,)):
        for f in r["flags"].split(","):
            counts[f] = counts.get(f, 0) + r["n"]
    return {"items": out, "total": total, "offset": offset, "limit": limit, "flags": counts,
            "all": con.execute("SELECT COUNT(*) FROM items WHERE kind=?", (kind,)).fetchone()[0]}


def item_detail(con, iid: int) -> dict | None:
    if not has_items(con):
        return None
    r = con.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    if not r:
        return None
    d = _item(dict(r), {x[0] for x in con.execute("SELECT ref FROM bookmarks WHERE kind='item'")})
    src = con.execute("SELECT * FROM sources WHERE id=?", (d["source_id"],)).fetchone()
    d["source"] = dict(src) if src else None
    data = d["data"]
    spec = _item_fields().get(d["kind"], [])
    known = {k for k, _l, _t in spec}
    d["fields"] = [{"key": k, "label": label, "type": typ, "value": data.get(k)} for k, label, typ in spec
                   if data.get(k) not in (None, "", [])]
    d["fields"] += [{"key": k, "label": k, "type": None, "value": v} for k, v in data.items()
                    if k not in known and k != "raw" and v not in (None, "", [])]
    return d
