"""Every WhatsApp file in a case: inventory, settings, call log and a search inside all of them.

The inventory comes from the case index (the backup's manifest), so it works even when WhatsApp's
chat database is not in the backup. Opening, parsing and searching use decrypted read-only working
copies in the case folder, never the evidence.

WhatsApp keeps its data in its shared app-group container (AppDomainGroup-group.net.whatsapp.*),
its app container (AppDomain-net.whatsapp.*) and the containers of its extensions
(AppDomainPlugin-net.whatsapp.*). WhatsApp Business uses the same layout under ...WhatsAppSMB...
"""
from __future__ import annotations

import plistlib
import re
import time

from .util import mac_to_unix, open_sqlite_working

CATS = [
    ("chat_db", "Chat database"), ("contacts_db", "Contacts database"), ("calls_db", "Call log database"),
    ("databases", "Other databases"), ("photos", "Photos"), ("videos", "Videos"), ("audio", "Voice notes and audio"),
    ("documents", "Documents"), ("thumbs", "Thumbnails"), ("profile", "Profile pictures"), ("stickers", "Stickers"),
    ("wallpapers", "Wallpapers"), ("settings", "Settings files"), ("caches", "Caches"), ("logs", "Logs"),
    ("other", "Other files"),
]
CAT_LABEL = dict(CATS)
DB_CATS = ("chat_db", "contacts_db", "calls_db", "databases")
MEDIA_CATS = ("photos", "videos", "audio", "documents", "thumbs")
IMG = {"jpg", "jpeg", "png", "heic", "heif", "gif", "webp", "bmp", "tif", "tiff"}
VID = {"mp4", "mov", "m4v", "3gp", "avi", "mkv"}
AUD = {"opus", "ogg", "m4a", "aac", "mp3", "wav", "amr", "caf"}
DOC = {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "zip", "rar", "7z", "apk", "vcf", "rtf",
       "odt", "pages", "numbers", "key", "json", "xml", "html"}
DBX = {"sqlite", "sqlite3", "db", "sqlitedb"}
SIDE = re.compile(r"-(wal|shm|journal)$", re.I)
JID = re.compile(r"^[0-9]{5,20}@(s\.whatsapp\.net|lid)$|^[0-9-]{5,40}@g\.us$")
FILES_SQL = ("SELECT file_id, domain, path, name, size, mtime, btime FROM files WHERE flags=1 AND "
             "(lower(domain) LIKE '%whatsapp%' OR lower(path) LIKE '%whatsapp%')")


def app_of(domain: str) -> str:
    return "WhatsApp Business" if "whatsappsmb" in (domain or "").lower() else "WhatsApp"


def categorize(path: str) -> str:
    p = (path or "").lower()
    name = p.rsplit("/", 1)[-1]
    base = SIDE.sub("", name)
    ext = base.rsplit(".", 1)[-1] if "." in base else ""
    if base == "chatstorage.sqlite":
        return "chat_db"
    if base.startswith("contactsv") and ext in DBX or base == "contacts.sqlite":
        return "contacts_db"
    if base == "callhistory.sqlite":
        return "calls_db"
    if ext in DBX or SIDE.search(name):
        return "databases"
    if "/caches/" in "/" + p:
        return "caches"
    if "sticker" in p:
        return "stickers"
    if "wallpaper" in p:
        return "wallpapers"
    if "/profile/" in "/" + p or "profilepicture" in p:
        return "profile"
    if ext == "thumb" or "thumbnail" in p:
        return "thumbs"
    if ext in IMG:
        return "photos"
    if ext in VID:
        return "videos"
    if ext in AUD:
        return "audio"
    if ext == "plist":
        return "settings"
    if ext == "log" or "/logs/" in "/" + p:
        return "logs"
    if ext in DOC:
        return "documents"
    return "other"


def _referenced_paths(store) -> set | None:
    """Every file path the chat database points to (media, thumbnails, profile and group pictures)."""
    if not store or not store.available:
        return None
    refs = set()
    con = store.db()
    try:
        for table, cols in (("ZWAMEDIAITEM", ("ZMEDIALOCALPATH", "ZTHUMBNAILLOCALPATH", "ZXMPPTHUMBPATH")),
                            ("ZWAPROFILEPICTUREITEM", ("ZPATH",)), ("ZWAGROUPINFO", ("ZPICTUREPATH",))):
            have = store.cols(con, table)
            for c in (c for c in cols if c in have):
                for (v,) in con.execute(f"SELECT {c} FROM {table} WHERE {c} IS NOT NULL AND {c} != ''"):
                    v = str(v).lstrip("/")
                    refs.add(v)
                    refs.add(v[len("Message/"):] if v.startswith("Message/") else "Message/" + v)
    finally:
        con.close()
    return refs


def _is_referenced(path: str, refs: set) -> bool:
    if path in refs:
        return True
    stem = path.rsplit(".", 1)[0] if "." in path.rsplit("/", 1)[-1] else path
    return stem in refs


def inventory(case, store=None, cat: str | None = None, app: str | None = None, q: str | None = None,
              unreferenced: bool = False, offset: int = 0, limit: int = 200) -> dict:
    con = case.connect()
    try:
        rows = [dict(r) for r in con.execute(FILES_SQL + " ORDER BY domain, path")]
        parsed = {r[0] for r in con.execute("SELECT file_id FROM sources")}
    finally:
        con.close()
    refs = _referenced_paths(store)
    totals, apps, unref_n = {}, {}, 0
    ql = (q or "").lower()
    hit = lambda r: not ql or ql in r["path"].lower() or ql in r["domain"].lower() or ql == r["file_id"]  # noqa: E731
    for r in rows:
        r["cat"] = categorize(r["path"])
        r["app"] = app_of(r["domain"])
        r["outside"] = "whatsapp" not in r["domain"].lower()
        r["parsed"] = r["file_id"] in parsed
        r["unreferenced"] = None
        if refs is not None and r["cat"] in MEDIA_CATS and r["path"].startswith("Message/Media/") \
                and r["app"] == store.app:
            r["unreferenced"] = not _is_referenced(r["path"], refs)
            unref_n += r["unreferenced"] and hit(r)
        if not hit(r):  # counts follow the name filter, so each side entry says what it will list
            continue
        t = totals.setdefault(r["cat"], [0, 0])
        t[0] += 1
        t[1] += r["size"] or 0
        apps[r["app"]] = apps.get(r["app"], 0) + 1
    sel = rows
    if cat:
        sel = [r for r in sel if r["cat"] == cat]
    if app:
        sel = [r for r in sel if r["app"] == app]
    if unreferenced:
        sel = [r for r in sel if r["unreferenced"]]
    if q:
        sel = [r for r in sel if hit(r)]
    counted = [r for r in rows if hit(r)]
    return {
        "total": len(counted), "bytes": sum(r["size"] or 0 for r in counted), "apps": apps,
        "cats": [{"id": c, "label": label, "files": totals[c][0], "bytes": totals[c][1]} for c, label in CATS if c in totals],
        "unreferenced": unref_n if refs is not None else None,
        "matched": len(sel), "offset": offset,
        "items": [{**r, "cat_label": CAT_LABEL[r["cat"]]} for r in sel[offset:offset + limit]],
    }


def _files(case, cats=None):
    inv = inventory(case, limit=10 ** 9)["items"]
    return [r for r in inv if not cats or r["cat"] in cats]


# --------------------------------------------------------------------- settings
def _walk(v, path=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _walk(x, f"{path}/{k}" if path else str(k))
    elif isinstance(v, (list, tuple)):
        for i, x in enumerate(v):
            yield from _walk(x, f"{path}[{i}]")
    else:
        yield path, v


def _plist(backup, bf, cap=4 * 1024 * 1024):
    if not bf.size or bf.size > cap:
        return None
    try:
        return plistlib.loads(backup.read_bytes(bf))
    except Exception:
        return None


def account(case, backup) -> list[dict]:
    """WhatsApp identifiers kept in WhatsApp's settings files: JIDs, and values under phone/name/JID keys."""
    out, seen = [], set()
    for r in _files(case, ("settings",)):
        bf = backup.by_id(r["file_id"])
        data = _plist(backup, bf) if bf else None
        if data is None:
            continue
        for key, v in _walk(data):
            if not isinstance(v, str) or not v.strip() or len(v) > 200:
                continue
            leaf = key.rsplit("/", 1)[-1].lower()
            if JID.match(v.strip()) or (any(w in leaf for w in ("jid", "phone", "pushname", "username", "fullname"))
                                        and not leaf.endswith(("date", "time", "count"))):
                sig = (r["file_id"], key, v)
                if sig not in seen:
                    seen.add(sig)
                    out.append({"key": key, "value": v, "app": r["app"], "file_id": r["file_id"], "path": r["path"],
                                "domain": r["domain"]})
    return out[:200]


# --------------------------------------------------------------------- calls
class _Names:
    """jid -> display name through the chat database's naming rules, when there is one."""
    def __init__(self, namer):
        self.namer, self.cache = namer, {}

    def get(self, jid, default=None):
        if not jid or not self.namer:
            return default
        if jid not in self.cache:
            try:
                self.cache[jid] = self.namer(jid)
            except Exception:
                self.cache[jid] = None
        return self.cache[jid] or default


def _first(cols, *names):
    for n in names:
        if n in cols:
            return n
    return None


def calls(case, backup, namer=None) -> dict:
    """WhatsApp calls from two places: the iPhone's own call history (CallKit) and WhatsApp's call log."""
    names = _Names(namer)
    items, sources = [], []
    con = case.connect()
    try:
        for r in con.execute("SELECT c.*, s.path AS spath FROM calls c LEFT JOIN sources s ON s.id = c.source_id "
                             "WHERE c.app LIKE 'WhatsApp%' ORDER BY c.ts DESC"):
            r = dict(r)
            items.append({"ts": r["ts"], "app": r["app"], "source": "iOS call history", "who": r["address"],
                          "name": r["name"] or names.get(r["address"] or ""), "direction": r["direction"],
                          "duration": r["duration"], "video": None, "outcome": "answered" if r["answered"] else "not answered",
                          "group": None, "participants": [], "table": r["src_table"], "row": r["src_rowid"],
                          "file": r["spath"]})
        if items:
            sources.append({"label": "iOS call history (CallHistory.storedata)", "calls": len(items)})
    finally:
        con.close()
    for f in _files(case, ("calls_db",)):
        if SIDE.search(f["name"] or f["path"]):
            continue
        bf = backup.by_id(f["file_id"])
        if not bf:
            continue
        try:
            got = _wa_call_log(backup, bf, names)
        except Exception as e:
            sources.append({"label": f"{f['app']} call log ({f['path']})", "error": f"{type(e).__name__}: {e}"})
            continue
        for g in got:
            g.update(app=f["app"], file=f["path"])
        items.extend(got)
        sources.append({"label": f"{f['app']} call log ({f['path']})", "calls": len(got), "file_id": f["file_id"]})
    items.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return {"items": items, "sources": sources}


def _wa_call_log(backup, bf, names) -> list[dict]:
    """Read WhatsApp's CallHistory.sqlite by whatever columns it has; codes stay raw."""
    con = open_sqlite_working(backup.extract_sqlite(bf))
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        cols = {t: [r[1] for r in con.execute(f'PRAGMA table_info("{t}")')] for t in tables}
        ev = "ZWACDCALLEVENT" if "ZWACDCALLEVENT" in cols else next(
            (t for t in tables if "CALLEVENT" in t.upper() and "PARTICIPANT" not in t.upper() and "ZDATE" in cols[t]), None)
        if not ev:
            return []
        ec = cols[ev]
        agg = next((t for t in tables if "AGGREGATE" in t.upper() and "CALL" in t.upper()), None)
        link = _first(ec, "ZAGGREGATECALLEVENT") if agg else None
        video_col = _first(cols.get(agg, []), "ZVIDEO", "ZISVIDEO", "ZVIDEOCALL") if agg else None
        video_ev = _first(ec, "ZVIDEO", "ZISVIDEO", "ZVIDEOCALL")
        incoming = _first(ec, "ZINCOMING", "ZISINCOMING") or (_first(cols.get(agg, []), "ZINCOMING", "ZISINCOMING") if agg else None)
        part = next((t for t in tables if "PARTICIPANT" in t.upper()), None)
        parts: dict = {}
        if part:
            pc = cols[part]
            fk = next((c for c in pc if re.match(r"^Z\d+PARTICIPANTS$", c) or c in ("ZCALLEVENT", "ZEVENT")), None)
            jc = next((c for c in pc if "JID" in c), None)
            oc = _first(pc, "ZOUTCOME")
            if fk and jc:
                for r in con.execute(f'SELECT "{fk}", "{jc}"{", " + oc if oc else ""} FROM "{part}"'):
                    parts.setdefault(r[0], []).append({"jid": r[1], "name": names.get(r[1] or ""),
                                                       "outcome": r[2] if oc else None})
        out = []
        for r in con.execute(f'SELECT * FROM "{ev}"'):
            r = dict(r)
            av = {}
            if link and r.get(link) is not None:
                a = con.execute(f'SELECT * FROM "{agg}" WHERE Z_PK=?', (r[link],)).fetchone()
                av = dict(a) if a else {}
            video = r.get(video_ev) if video_ev else av.get(video_col) if video_col else None
            inc = r.get(incoming) if incoming in r else av.get(incoming) if incoming else None
            ps = parts.get(r.get("Z_PK"), [])
            group = r.get("ZGROUPJIDSTRING") or None
            who = ps[0]["jid"] if len(ps) == 1 else (r.get("ZGROUPCALLCREATORUSERJIDSTRING") or None)
            out.append({"ts": mac_to_unix(r.get("ZDATE")), "source": "WhatsApp call log", "who": who,
                        "name": names.get(who or ""), "direction": None if inc is None else ("in" if inc else "out"),
                        "duration": r.get("ZDURATION"), "video": None if video is None else bool(video),
                        "outcome": None if r.get("ZOUTCOME") is None else f"code {r['ZOUTCOME']}",
                        "group": group, "participants": ps, "call_id": r.get("ZCALLIDSTRING"),
                        "table": ev, "row": r.get("Z_PK")})
        return out
    finally:
        con.close()


# --------------------------------------------------------------------- deep search
def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def _snip(text: str, q: str, width: int = 90) -> str:
    t = re.sub(r"\s+", " ", text)
    i = t.lower().find(q.lower())
    if i < 0:
        return t[:width]
    a = max(0, i - width // 2)
    return ("…" if a else "") + t[a:a + width] + ("…" if a + width < len(t) else "")


def deep_search(case, backup, q: str, limit: int = 400, budget: float = 30.0) -> dict:
    """Find `q` in every WhatsApp file: names and paths, every text column of every database,
    every string in settings files and the text of small text files."""
    q = (q or "").strip()
    if len(q) < 2:
        return {"items": [], "searched": {}, "complete": True, "reason": "Type at least 2 characters to search the files."}
    t0, hits = time.monotonic(), []
    searched = {"files": 0, "databases": 0, "tables": 0, "settings": 0, "text": 0}
    complete = True
    inv = _files(case)
    ql = q.lower()
    for r in inv:
        if ql in r["path"].lower():
            hits.append({"kind": "file", "file_id": r["file_id"], "path": r["path"], "app": r["app"],
                         "where": "file name or path", "snip": r["path"]})
    searched["files"] = len(inv)
    pat = _like(q)
    for r in inv:
        if len(hits) >= limit or time.monotonic() - t0 > budget:
            complete = False
            break
        is_text = r["path"].lower().endswith((".txt", ".json", ".log", ".xml", ".csv", ".vcf", ".html"))
        if not ((r["cat"] in DB_CATS and not SIDE.search(r["path"])) or r["cat"] == "settings" or is_text) \
                or not r["size"]:
            continue
        bf = backup.by_id(r["file_id"])
        if not bf or not bf.size:
            continue
        if r["cat"] in DB_CATS and not SIDE.search(r["path"]):
            searched["databases"] += 1
            try:
                con = open_sqlite_working(backup.extract_sqlite(bf))
            except Exception:
                continue
            try:
                tabs = [x[0] for x in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
                for t in tabs:
                    try:
                        info = list(con.execute(f'PRAGMA table_info("{t}")'))
                    except Exception:
                        continue
                    tcols = [c[1] for c in info if not c[2] or re.search(r"CHAR|TEXT|CLOB|STRING", c[2], re.I)]
                    if not tcols:
                        continue
                    searched["tables"] += 1
                    where = " OR ".join(f'"{c}" LIKE ? ESCAPE \'\\\'' for c in tcols)
                    alias = next((c[1] for c in info if c[5] == 1 and (c[2] or "").upper() == "INTEGER"), None)
                    pk = alias or "rowid"  # an INTEGER PRIMARY KEY (Core Data's Z_PK) is the rowid
                    sel = ", ".join(f'"{c}"' for c in tcols)
                    for head in ("rowid AS __k", None):
                        try:
                            rows = list(con.execute(
                                f'SELECT {head + ", " if head else ""}{sel} FROM "{t}" WHERE {where} LIMIT 25',
                                [pat] * len(tcols)))
                            break
                        except Exception:
                            rows = []
                    for row in rows:
                        d = dict(row)
                        key = d.pop("__k", None)
                        col = next((c for c in tcols if isinstance(d.get(c), str) and ql in d[c].lower()), tcols[0])
                        hits.append({"kind": "row", "file_id": r["file_id"], "path": r["path"], "app": r["app"],
                                     "table": t, "column": col, "row": key, "pk": pk,
                                     "where": f"{t} · {pk} {key} · {col}" if key is not None else f"{t} · {col}",
                                     "snip": _snip(str(d.get(col) or ""), q)})
                        if len(hits) >= limit:
                            break
            finally:
                con.close()
        elif r["cat"] == "settings":
            data = _plist(backup, bf)
            if data is None:
                continue
            searched["settings"] += 1
            for key, v in _walk(data):
                s = v if isinstance(v, str) else str(v) if isinstance(v, (int, float)) else None
                if (s and ql in s.lower()) or ql in key.lower():
                    hits.append({"kind": "setting", "file_id": r["file_id"], "path": r["path"], "app": r["app"],
                                 "where": key, "snip": _snip(f"{key} = {s if s is not None else type(v).__name__}", q)})
        elif is_text and bf.size <= 2 * 1024 * 1024:
            searched["text"] += 1
            try:
                text = backup.read_bytes(bf).decode("utf-8", "replace")
            except Exception:
                continue
            i = text.lower().find(ql)
            if i >= 0:
                line = text.count("\n", 0, i) + 1
                hits.append({"kind": "text", "file_id": r["file_id"], "path": r["path"], "app": r["app"],
                             "where": f"line {line}", "snip": _snip(text[max(0, i - 200):i + 200], q)})
    return {"items": hits[:limit], "searched": searched, "complete": complete and len(hits) < limit,
            "seconds": round(time.monotonic() - t0, 2)}
