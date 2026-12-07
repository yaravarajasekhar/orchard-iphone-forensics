"""Export centre: one place to export any part of a case in the formats examiners and courts use.

Every export goes into its own new folder, CASE/exports/<UTC time>_<name>/, never inside acquisition/ and never
over an existing file. Each file's SHA-256 is computed while it is written and listed in manifest.csv (path, size,
SHA-256, source, export time); the export, the manifest's SHA-256 and every file's SHA-256 go in the audit log.

Formats: an offline HTML report that prints to a paginated PDF from any browser, WhatsApp chats (WhatsApp-looking
pages, WhatsApp's own text format, CSV, JSON; wa_export.py), CSV (UTF-8 with BOM, for Excel), JSON (with a schema
name and version), XLSX (written here with zipfile and XML: no extra library), KML, ICS, VCF, and an evidence
package: one ZIP with the selected exports, manifest.csv, the audit log and a README.

Times are given in UTC and in the case's time zone (a fixed offset, default India Standard Time, UTC+05:30).
Codes and values whose meaning is not published are exported as stored.
"""
from __future__ import annotations

import csv
import datetime as _dt
import hashlib
import html
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path

from . import __version__, queries
from .util import UTC, hash_file, human_size, iso, long_path, now_iso

SCHEMA_ID = "orchard.export"
SCHEMA_VERSION = 1
DEFAULT_TZ = 330  # minutes east of UTC: India Standard Time

SCOPES = [("whatsapp", "WhatsApp"), ("messages", "iMessage and SMS"), ("calls", "Calls"), ("contacts", "Contacts"),
          ("photos", "Photos and videos"), ("locations", "Locations"), ("web", "Safari (history, bookmarks, tabs)"),
          ("notes", "Notes"), ("calendar", "Calendar and reminders"), ("other", "Other device records"),
          ("bookmarks", "Bookmarked items")]
FORMATS = [("html", "Report (HTML, prints to PDF)"), ("wa_chats", "WhatsApp chats (pages, text, CSV, JSON)"),
           ("csv", "CSV (opens in Excel)"), ("json", "JSON"), ("xlsx", "Excel workbook (XLSX)"),
           ("kml", "KML (Google Earth)"), ("ics", "Calendar (ICS)"), ("vcf", "Contacts (VCF)"),
           ("package", "Evidence package (one ZIP)")]
WEB_KINDS = ("safari_history", "safari_bookmark", "safari_tab")
CAL_KINDS = ("calendar_event", "reminder")
OWN_KINDS = {"photo": "photos", "note": "notes", **{k: "web" for k in WEB_KINDS}, **{k: "calendar" for k in CAL_KINDS}}
ITEM_TITLES = {"photo": "Photos and videos", "note": "Notes", "safari_history": "Safari history",
               "safari_bookmark": "Safari bookmarks", "safari_tab": "Safari tabs", "calendar_event": "Calendar events",
               "reminder": "Reminders", "voicemail": "Voicemail", "wifi_network": "Wi-Fi networks", "account": "Accounts",
               "app_installed": "Installed apps", "permission": "App permissions", "data_usage": "Network data use",
               "bluetooth_device": "Bluetooth devices", "sim": "SIM records", "setting": "Device settings",
               "text_replacement": "Text replacements", "interaction": "Interactions", "recent": "Recent addresses",
               "voice_memo": "Voice memos", "maps_history": "Maps history", "health_steps": "Health: steps",
               "health_workout": "Health: workouts"}
MAX_AUDIT_FILES = 1000      # files listed one by one in the audit entry; manifest.csv (hashed in the entry) lists all
HTML_MAX_ROWS = 50_000      # rows per section in the HTML report; the rest are in a CSV next to it
THUMB_MAX = 3000            # pictures shown in one HTML report


class Cancelled(Exception):
    pass


# ------------------------------------------------------------------ time
def tz_label(minutes: int) -> str:
    m = int(minutes)
    s = "+" if m >= 0 else "-"
    a = abs(m)
    lab = f"UTC{s}{a // 60:02d}:{a % 60:02d}"
    return lab + " (IST)" if m == 330 else lab


def tz_short(minutes: int) -> str:
    return "IST" if int(minutes) == 330 else tz_label(minutes)


def case_tz(meta: dict) -> int:
    """The case's time zone as minutes east of UTC (case.json "time_zone_minutes"), India Standard Time if unset."""
    try:
        v = int((meta or {}).get("time_zone_minutes"))
        return v if -720 <= v <= 840 else DEFAULT_TZ
    except (TypeError, ValueError):
        return DEFAULT_TZ


def _dt_of(ts, minutes: int = 0):
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(float(ts), _dt.timezone(_dt.timedelta(minutes=int(minutes))))
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def utc_text(ts) -> str:
    d = _dt_of(ts)
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else ""


def local_text(ts, minutes: int) -> str:
    d = _dt_of(ts, minutes)
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else ""


def local_iso(ts, minutes: int) -> str | None:
    d = _dt_of(ts, minutes)
    return d.isoformat(timespec="seconds") if d else None


def parse_day(text, minutes: int, end: bool = False) -> float | None:
    """'YYYY-MM-DD' at 00:00 in the given zone (the next day's 00:00 when end=True), as Unix seconds."""
    if not text:
        return None
    d = _dt.datetime.strptime(str(text)[:10], "%Y-%m-%d").replace(tzinfo=_dt.timezone(_dt.timedelta(minutes=int(minutes))))
    if end:
        d += _dt.timedelta(days=1)
    return d.timestamp()


# ------------------------------------------------------------------ Windows-safe names
_BAD = set('<>:"/\\|?*')
_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"COM{i}" for i in range(10)),
             *(f"LPT{i}" for i in range(10))}


def safe_name(name, maxlen: int = 60) -> str:
    """One file or folder name that Windows, macOS and Linux all accept, at most `maxlen` characters."""
    s = "".join("_" if (c in _BAD or ord(c) < 32 or c == "\x7f") else c for c in str(name or ""))
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > maxlen:
        stem, dot, ext = s.rpartition(".")
        if dot and 0 < len(ext) <= 8 and stem:
            s = stem[:maxlen - len(ext) - 1].rstrip() + "." + ext
        else:
            s = s[:maxlen]
    s = s.rstrip(" .") or "_"
    if s.split(".", 1)[0].upper().rstrip(" ") in _RESERVED:
        s = "_" + s
    return s


def safe_rel(rel: str, maxlen: int = 72) -> str:
    parts = [safe_name(p, maxlen) for p in str(rel).replace("\\", "/").split("/") if p not in ("", ".", "..")]
    return "/".join(parts) or "_"


# ------------------------------------------------------------------ sinks: where files go
class _HashWriter:
    """A write-only stream that hashes and counts what passes through (ZipFile accepts it: it needs no seek)."""

    def __init__(self, f):
        self.f, self.h, self.n = f, hashlib.sha256(), 0

    def write(self, b):
        b = bytes(b)
        self.f.write(b)
        self.h.update(b)
        self.n += len(b)
        return len(b)

    def flush(self):
        self.f.flush()


class _Sink:
    """Base: unique, Windows-safe relative paths and a manifest entry per file."""
    STORED = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".mp4", ".mov", ".m4a", ".opus", ".mp3", ".aac",
              ".zip", ".xlsx", ".pdf", ".3gp", ".m4v", ".caf", ".amr"}

    def __init__(self):
        self.entries: list[dict] = []
        self._taken: set[str] = set()

    def claim(self, rel: str) -> str:
        """A safe relative path not used yet in this export (compared without case, as on Windows)."""
        rel = safe_rel(rel)
        stem, dot, ext = rel.rpartition(".")
        if not dot or "/" in ext:
            stem, ext = rel, ""
        cand, n = rel, 1
        while cand.lower() in self._taken:
            n += 1
            cand = f"{stem}_{n}.{ext}" if ext else f"{stem}_{n}"
        self._taken.add(cand.lower())
        return cand

    def _record(self, rel, size, digest, source):
        e = {"path": rel, "size": size, "sha256": digest, "source": source or "", "exported_utc": now_iso()}
        self.entries.append(e)
        return e

    def write(self, rel: str, data, source: str = "") -> dict:
        """Write bytes (or an iterable of byte chunks) and return the manifest entry."""
        with self.open(rel, source) as w:
            if isinstance(data, (bytes, bytearray)):
                w.write(data)
            else:
                for chunk in data:
                    w.write(chunk)
        return self.entries[-1]


class DirSink(_Sink):
    def __init__(self, root: Path):
        super().__init__()
        self.root = Path(root)
        self.created: list[Path] = []

    def open(self, rel: str, source: str = ""):
        sink = self
        rel = self.claim(rel)
        p = self.root / rel

        class _Ctx:
            def __enter__(self):
                p.parent.mkdir(parents=True, exist_ok=True)
                self.f = open(long_path(p), "xb")  # x: never replace a file that is already there
                sink.created.append(p)
                self.w = _HashWriter(self.f)
                return self.w

            def __exit__(self, et, ev, tb):
                self.f.close()
                if et is None:
                    sink._record(rel, self.w.n, self.w.h.hexdigest(), source)
                return False
        return _Ctx()

    def abort(self):
        for p in reversed(self.created):
            try:
                p.unlink()
            except OSError:
                pass


class ZipSink(_Sink):
    """Files written straight into one ZIP (the evidence package), under a top folder of the same name."""

    def __init__(self, path: Path, top: str):
        super().__init__()
        self.path = Path(path)
        self.part = self.path.with_name(self.path.name + ".part")
        self.top = top
        self.z = zipfile.ZipFile(long_path(self.part), "x", allowZip64=True)

    def open(self, rel: str, source: str = ""):
        sink = self
        rel = self.claim(rel)
        info = zipfile.ZipInfo(f"{self.top}/{rel}", time.gmtime()[:6])
        ext = os.path.splitext(rel)[1].lower()
        info.compress_type = zipfile.ZIP_STORED if ext in self.STORED else zipfile.ZIP_DEFLATED

        class _Ctx:
            def __enter__(self):
                self.f = sink.z.open(info, "w", force_zip64=True)
                self.w = _HashWriter(self.f)
                return self.w

            def __exit__(self, et, ev, tb):
                self.f.close()
                if et is None:
                    sink._record(rel, self.w.n, self.w.h.hexdigest(), source)
                return False
        return _Ctx()

    def close(self) -> Path:
        self.z.close()
        if self.path.exists():
            raise FileExistsError(f"{self.path.name} already exists")
        os.rename(long_path(self.part), long_path(self.path))
        return self.path

    def abort(self):
        try:
            self.z.close()
        except Exception:
            pass
        try:
            os.unlink(long_path(self.part))
        except OSError:
            pass


def new_folder(case, name: str) -> Path:
    """CASE/exports/<UTC time>_<name>/, created new (a -2, -3 … suffix if that name exists), never in acquisition/."""
    base = case.folder / "exports"
    base.mkdir(exist_ok=True)
    stem = f"{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}_{safe_name(name, 40).replace(' ', '_')}"
    for n in range(1, 1000):
        p = base / (stem if n == 1 else f"{stem}-{n}")
        try:
            p.mkdir()
        except FileExistsError:
            continue
        guard(case, p)
        return p
    raise FileExistsError("Could not find a free folder name in exports/.")


def guard(case, p: Path) -> None:
    """Refuse any output path that is not inside CASE/exports or that lies inside the evidence."""
    rp = Path(os.path.realpath(p))
    exports = Path(os.path.realpath(case.folder / "exports"))
    bad = [Path(os.path.realpath(case.folder / "acquisition"))]
    root = ((case.load_meta().get("evidence") or {}).get("backup_root"))
    if root:
        bad.append(Path(os.path.realpath(root)))
    if exports not in rp.parents and rp != exports:
        raise PermissionError("Exports are written only inside the case's exports folder.")
    for b in bad:
        if rp == b or b in rp.parents:
            raise PermissionError("Orchard never writes inside the evidence (acquisition) folder.")


# ------------------------------------------------------------------ tables
class Table:
    """One section: data columns (key, label, type) for CSV/JSON/XLSX and a compact HTML view.

    Types: text, int, num, time (Unix seconds; written in UTC and the case time zone), raw (as stored)."""

    def __init__(self, key, title, columns, rows, scope, source, note="", hcols=None):
        self.key, self.title, self.columns, self.rows = key, title, columns, rows
        self.scope, self.source, self.note = scope, source, note
        self.hcols = hcols or [(k, lab, t) for k, lab, t in columns[:8]]


SRC_COLS = [("source_file", "Source file", "text"), ("source_table", "Source table", "text"),
            ("source_row", "Source row", "raw"), ("source_sha256", "Working copy SHA-256", "text")]
MARK_COLS = [("bookmark_tag", "Bookmark tag", "text"), ("examiner_note", "Examiner note", "text")]


def _j(v, default):
    try:
        return json.loads(v) if v else default
    except (TypeError, ValueError):
        return default


def _plain(v):
    """A stored value as one cell: lists joined, objects as JSON, everything else unchanged."""
    if v is None:
        return None
    if isinstance(v, (list, tuple)):
        if all(isinstance(x, (str, int, float)) or x is None for x in v):
            return "; ".join("" if x is None else str(x) for x in v)
        return json.dumps(v, ensure_ascii=False, default=str)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False, default=str)
    return v


class _Ctx:
    def __init__(self, con, opts):
        self.con = con
        self.opts = opts
        self.src = {r["id"]: dict(r) for r in con.execute("SELECT * FROM sources")}
        bcols = {r[1] for r in con.execute("PRAGMA table_info(bookmarks)")}
        tag = "tag" if "tag" in bcols else "NULL AS tag"
        self.marks = {(r["kind"], r["ref"]): (r["tag"], r["note"])
                      for r in con.execute(f"SELECT kind, ref, {tag}, note FROM bookmarks")}
        tags = list(opts.get("tags") or [])  # "" stands for bookmarks without a tag
        self.tagged = {k for k, (t, _n) in self.marks.items() if not tags or (t or "") in tags}

    def keep(self, kind, ref, ts) -> bool:
        o = self.opts
        if o.get("tagged_only") and (kind, ref) not in self.tagged:
            return False
        if o.get("since") is not None or o.get("until") is not None:
            if ts is None:
                return False
            if o.get("since") is not None and ts < o["since"]:
                return False
            if o.get("until") is not None and ts >= o["until"]:
                return False
        return True

    def source(self, row) -> dict:
        s = self.src.get(row.get("source_id")) or {}
        return {"source_file": f"{s.get('domain')}/{s.get('path')}" if s else None,
                "source_table": row.get("src_table"), "source_row": row.get("src_rowid"),
                "source_sha256": s.get("working_sha256")}

    def mark(self, kind, ref) -> dict:
        t, n = self.marks.get((kind, ref), (None, None))
        return {"bookmark_tag": t if t else ("bookmarked" if (kind, ref) in self.marks else None), "examiner_note": n or None}


def _messages_table(cx: _Ctx, whatsapp: bool) -> Table:
    con, o = cx.con, cx.opts
    where = ["m.app LIKE 'WhatsApp%'" if whatsapp else "m.app NOT LIKE 'WhatsApp%'"]
    args: list = []
    if o.get("chats"):
        where.append(f"m.conv_id IN ({','.join('?' * len(o['chats']))})")
        args += list(o["chats"])
    rows = []
    for r in con.execute(f"SELECT m.*, c.title AS conv_title, c.ident AS conv_ident FROM messages m "
                         f"LEFT JOIN conversations c ON c.id = m.conv_id WHERE {' AND '.join(where)} "
                         f"ORDER BY m.ts IS NULL, m.ts, m.id", args):
        r = dict(r)
        if not cx.keep("message", r["id"], r["ts"]):
            continue
        extra = _j(r.get("extra"), {})
        atts = _j(r.get("attachments"), [])
        rows.append({"id": r["id"], "time": r["ts"], "app": r["app"], "chat": r["conv_title"], "chat_id": r["conv_ident"],
                     "direction": r["direction"], "sender": r["sender"], "sender_name": r["sender_name"], "kind": r["kind"],
                     "text": r["body"], "status": r["status"],
                     "attachments": "; ".join(str(a.get("name") or a.get("path") or a.get("file_id") or "") for a in atts
                                              if isinstance(a, dict)) or None,
                     "flags": r["flags"], "read": r["read_ts"], "delivered": r["delivered_ts"],
                     "deleted": extra.get("deleted_ts") if isinstance(extra, dict) else None,
                     "stored_values": json.dumps(extra, ensure_ascii=False) if extra else None,
                     **cx.mark("message", r["id"]), **cx.source(r),
                     "_images": [a for a in atts if isinstance(a, dict) and a.get("file_id")
                                 and str(a.get("mime") or "").startswith("image/")]})
    cols = [("id", "Record #", "int"), ("time", "Time", "time"), ("app", "App", "text"), ("chat", "Chat", "text"),
            ("chat_id", "Chat ID", "text"), ("direction", "Direction", "text"), ("sender", "Sender ID", "text"),
            ("sender_name", "Sender", "text"), ("kind", "Type", "text"), ("text", "Text", "text"),
            ("status", "Status (as stored)", "raw"), ("attachments", "Attachments", "text"), ("flags", "Flags", "text"),
            ("read", "Read", "time"), ("delivered", "Delivered", "time"), ("deleted", "Deleted", "time"),
            ("stored_values", "Other stored values (JSON)", "raw")] + MARK_COLS + SRC_COLS
    hcols = [("time", "Time", "time"), ("chat", "Chat", "text"), ("sender_name", "From", "text"),
             ("text", "Text", "text"), ("kind", "Type", "text"), ("_ref", "Source", "ref")]
    title = "WhatsApp messages" if whatsapp else "iMessage and SMS messages"
    return Table("whatsapp_messages" if whatsapp else "messages", title, cols, rows,
                 "whatsapp" if whatsapp else "messages", "case.db messages (from the app's database)", hcols=hcols)


def _chats_table(cx: _Ctx, whatsapp: bool) -> Table:
    o = cx.opts
    where = ["app LIKE 'WhatsApp%'" if whatsapp else "app NOT LIKE 'WhatsApp%'"]
    args: list = []
    if o.get("chats"):
        where.append(f"id IN ({','.join('?' * len(o['chats']))})")
        args += list(o["chats"])
    rows = []
    for r in cx.con.execute(f"SELECT * FROM conversations WHERE {' AND '.join(where)} ORDER BY last_ts DESC", args):
        r = dict(r)
        rows.append({"id": r["id"], "app": r["app"], "title": r["title"], "ident": r["ident"],
                     "group": "yes" if r["is_group"] else "no", "participants": _plain(_j(r["participants"], [])),
                     "first": r["first_ts"], "last": r["last_ts"], "messages": r["msg_count"], "media": r["media_count"],
                     **cx.source(r)})
    cols = [("id", "Chat #", "int"), ("app", "App", "text"), ("title", "Name", "text"), ("ident", "Chat ID", "text"),
            ("group", "Group", "text"), ("participants", "Participants", "text"), ("first", "First message", "time"),
            ("last", "Last message", "time"), ("messages", "Messages", "int"), ("media", "With attachments", "int")] + SRC_COLS
    hcols = [("title", "Name", "text"), ("app", "App", "text"), ("ident", "Chat ID", "text"), ("messages", "Messages", "int"),
             ("first", "First", "time"), ("last", "Last", "time")]
    return Table("whatsapp_chats" if whatsapp else "chats", "WhatsApp chats" if whatsapp else "iMessage and SMS chats",
                 cols, rows, "whatsapp" if whatsapp else "messages", "case.db conversations", hcols=hcols)


def _calls_table(cx: _Ctx) -> Table:
    rows = []
    for r in cx.con.execute("SELECT * FROM calls ORDER BY ts IS NULL, ts, id"):
        r = dict(r)
        if not cx.keep("call", r["id"], r["ts"]):
            continue
        rows.append({"id": r["id"], "time": r["ts"], "app": r["app"], "direction": r["direction"], "address": r["address"],
                     "name": r["name"], "answered": r["answered"], "duration": r["duration"], "call_type": r["call_type"],
                     "location": r["location"], **cx.mark("call", r["id"]), **cx.source(r)})
    cols = [("id", "Record #", "int"), ("time", "Time", "time"), ("app", "App", "text"), ("direction", "Direction", "text"),
            ("address", "Number or ID", "text"), ("name", "Name", "text"), ("answered", "Answered (as stored)", "raw"),
            ("duration", "Duration (seconds)", "num"), ("call_type", "Call type", "text"),
            ("location", "Location (as stored)", "text")] + MARK_COLS + SRC_COLS
    hcols = [("time", "Time", "time"), ("app", "App", "text"), ("direction", "Direction", "text"), ("name", "Name", "text"),
             ("address", "Number or ID", "text"), ("duration", "Seconds", "num"), ("_ref", "Source", "ref")]
    return Table("calls", "Calls", cols, rows, "calls", "case.db calls (CallHistory and app call logs)", hcols=hcols)


def _contacts_table(cx: _Ctx) -> Table:
    rows = []
    if not cx.opts.get("tagged_only"):
        for r in cx.con.execute("SELECT * FROM contacts ORDER BY name COLLATE NOCASE, id"):
            r = dict(r)
            ph, em = _j(r["phones"], []), _j(r["emails"], [])
            rows.append({"id": r["id"], "name": r["name"], "org": r["org"],
                         "phones": "; ".join(f"{p.get('label') + ': ' if p.get('label') else ''}{p.get('value')}" for p in ph),
                         "emails": "; ".join(f"{p.get('label') + ': ' if p.get('label') else ''}{p.get('value')}" for p in em),
                         "created": r["created"], "modified": r["modified"], "note": r["note"],
                         "_phones": ph, "_emails": em, **cx.source({**r, "src_table": "ABPerson"})})
    cols = [("id", "Record #", "int"), ("name", "Name", "text"), ("org", "Organisation", "text"), ("phones", "Phone numbers", "text"),
            ("emails", "E-mail addresses", "text"), ("created", "Created", "time"), ("modified", "Modified", "time"),
            ("note", "Note", "text")] + SRC_COLS
    hcols = [("name", "Name", "text"), ("org", "Organisation", "text"), ("phones", "Phone numbers", "text"),
             ("emails", "E-mail", "text"), ("modified", "Modified", "time")]
    return Table("contacts", "Contacts", cols, rows, "contacts", "case.db contacts (AddressBook.sqlitedb)",
                 note="Contacts cannot be bookmarked, so they are left out of exports limited to bookmarked items."
                 if cx.opts.get("tagged_only") else "", hcols=hcols)


def _items_table(cx: _Ctx, kind: str, scope: str) -> Table | None:
    if not queries.has_items(cx.con):
        return None
    spec = queries._item_fields().get(kind, [])
    known = {k for k, _l, _t in spec}
    rows, extra_keys = [], {}
    for r in cx.con.execute("SELECT * FROM items WHERE kind=? ORDER BY ts IS NULL, ts, id", (kind,)):
        r = dict(r)
        if not cx.keep("item", r["id"], r["ts"]):
            continue
        d = _j(r["data"], {})
        if not isinstance(d, dict):
            d = {"value": d}
        stored = d.pop("raw", None)
        row = {"id": r["id"], "time": r["ts"], "time_meaning": r["ts_label"], "title": r["title"], "body": r["body"],
               "url": r["url"], "flags": r["flags"], "file_id": r["file_id"]}
        details = []
        for k, label, typ in spec:
            v = d.get(k)
            if typ == "files" and isinstance(v, list):
                v = "; ".join(str(x.get("name") or x.get("path") or "") if isinstance(x, dict) else str(x) for x in v) or None
            row["f_" + k] = v if typ == "time" else _plain(v)
            if v not in (None, "", []) and len(details) < 6:
                details.append((label, local_text(v, cx.opts["tz"]) + " " + tz_short(cx.opts["tz"]) if typ == "time" else _plain(v)))
        for k, v in d.items():
            if k not in known:
                extra_keys.setdefault(k, None)
                row["x_" + k] = _plain(v)
        row["stored_row"] = json.dumps(stored, ensure_ascii=False, default=str) if stored is not None else None
        row["_details"] = details
        row.update(cx.mark("item", r["id"]))
        row.update(cx.source(r))
        rows.append(row)
    cols = [("id", "Record #", "int"), ("time", "Time", "time"), ("time_meaning", "Time meaning", "text"),
            ("title", "Title", "text"), ("body", "Text", "text"), ("url", "Address (URL)", "text"), ("flags", "Flags", "text")]
    cols += [("f_" + k, label, "time" if typ == "time" else ("num" if typ == "num" else ("raw" if typ == "raw" else "text")))
             for k, label, typ in spec]
    cols += [("x_" + k, f"{k} (as stored)", "raw") for k in extra_keys]
    cols += [("stored_row", "Stored row (JSON, as read)", "raw"), ("file_id", "Backup file ID", "text")] + MARK_COLS + SRC_COLS
    hcols = [("time", "Time", "time"), ("title", "Title", "text"), ("_body", "Text or address", "text"),
             ("_details", "Details", "details"), ("_ref", "Source", "ref")]
    if kind == "photo":
        hcols.insert(0, ("_thumb", "Picture", "thumb"))
    for row in rows:
        row["_body"] = row.get("url") or row.get("body")
    label = queries.ITEM_KINDS.get(kind, kind)
    return Table(kind, ITEM_TITLES.get(kind, label), cols, rows, scope, f"case.db items ({label})", hcols=hcols)


def _locations_table(cx: _Ctx) -> Table:
    from . import geo
    rows = []
    for p in geo.points(cx.con)["items"]:
        if not cx.keep(p["ref_kind"], p["ref"], p["ts"]):
            continue
        rows.append({"n": p["n"], "time": p["ts"], "time_meaning": p["ts_label"], "source": p["source"], "title": p["title"],
                     "place": p.get("place"), "lat": p["lat"], "lon": p["lon"], "record": f"{p['ref_kind']} {p['ref']}",
                     "source_file": p.get("src_file"), "source_table": p.get("src_table"), "source_row": p.get("src_rowid"),
                     "source_sha256": None})
    cols = [("n", "#", "int"), ("time", "Time", "time"), ("time_meaning", "Time meaning", "text"), ("source", "From", "text"),
            ("title", "Title", "text"), ("place", "Place or chat", "text"), ("lat", "Latitude", "num"),
            ("lon", "Longitude", "num"), ("record", "Orchard record", "text")] + SRC_COLS
    hcols = [("n", "#", "int"), ("time", "Time", "time"), ("source", "From", "text"), ("title", "Title", "text"),
             ("place", "Place or chat", "text"), ("_coords", "Latitude, longitude", "text"), ("_ref", "Source", "ref")]
    for r in rows:
        r["_coords"] = f"{r['lat']!r}, {r['lon']!r}"
    return Table("locations", "Locations", cols, rows, "locations",
                 "Coordinates stored in Photos, Calendar and messages (as stored; no map is downloaded)", hcols=hcols)


def _bookmarks_table(cx: _Ctx) -> Table:
    rows = []
    for b in queries.bookmarks(cx.con):
        it = b.get("item") or {}
        if not cx.keep(b["kind"], b["ref"], it.get("ts")):
            continue
        if b["kind"] == "message":
            what = f"{it.get('app') or ''} message in {it.get('conv_title') or '?'} from {it.get('sender_name') or '?'}: {it.get('body') or '[' + str(it.get('kind')) + ']'}"
        elif b["kind"] == "call":
            what = f"{it.get('app') or ''} call, {it.get('direction') or ''}, {it.get('name') or it.get('address') or ''}"
        else:
            what = f"{queries.ITEM_KINDS.get(it.get('kind'), it.get('kind') or 'record')}: {it.get('title') or it.get('url') or ''}"
        rows.append({"kind": b["kind"], "ref": b["ref"], "time": it.get("ts"), "what": what, "tag": b.get("tag"),
                     "note": b.get("note"), "created": b.get("created")})
    cols = [("kind", "Kind", "text"), ("ref", "Record #", "int"), ("time", "Time of the record", "time"),
            ("what", "Record", "text"), ("tag", "Tag", "text"), ("note", "Examiner note", "text"),
            ("created", "Bookmarked at (UTC)", "text")]
    hcols = [("tag", "Tag", "text"), ("time", "Time", "time"), ("what", "Record", "text"), ("note", "Examiner note", "text")]
    return Table("bookmarks", "Bookmarked items", cols, rows, "bookmarks", "case.db bookmarks", hcols=hcols)


def collect(con, opts: dict) -> list[Table]:
    """The tables for the chosen scopes, filtered by date range, bookmarks and chats."""
    sc = set(opts["scopes"])
    cx = _Ctx(con, opts)
    out: list[Table] = []
    if "whatsapp" in sc:
        out += [_chats_table(cx, True), _messages_table(cx, True)]
    if "messages" in sc:
        out += [_chats_table(cx, False), _messages_table(cx, False)]
    if "calls" in sc:
        out.append(_calls_table(cx))
    if "contacts" in sc:
        out.append(_contacts_table(cx))
    if "locations" in sc:
        out.append(_locations_table(cx))
    kinds = [k for k in queries.ITEM_KINDS if (OWN_KINDS.get(k) or "other") in sc]
    if queries.has_items(con):
        present = {r[0] for r in con.execute("SELECT DISTINCT kind FROM items")}
        kinds += sorted(k for k in present if k not in queries.ITEM_KINDS and "other" in sc)  # kinds added later
        for k in kinds:
            if k in present or OWN_KINDS.get(k):
                t = _items_table(cx, k, OWN_KINDS.get(k) or "other")
                if t is not None:
                    out.append(t)
    if "bookmarks" in sc:
        out.append(_bookmarks_table(cx))
    return out


# ------------------------------------------------------------------ CSV and JSON
def csv_bytes(t: Table, tz: int) -> bytes:
    """UTF-8 with a byte-order mark, so Excel shows every script correctly. Times get a UTC and a local column."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    head = []
    for k, label, typ in t.columns:
        if typ == "time":
            head += [f"{label} (UTC)", f"{label} ({tz_short(tz)})"]
        else:
            head.append(label)
    w.writerow(head)
    for r in t.rows:
        out = []
        for k, label, typ in t.columns:
            v = r.get(k)
            if typ == "time":
                out += [utc_text(v), local_text(v, tz)]
            else:
                out.append("" if v is None else v)
        w.writerow(out)
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def json_rows(t: Table, tz: int) -> list[dict]:
    out = []
    for r in t.rows:
        o = {}
        for k, label, typ in t.columns:
            v = r.get(k)
            if typ == "time":
                o[k + "_utc"] = iso(v) if v is not None else None
                o[k + "_local"] = local_iso(v, tz)
                o[k + "_unix"] = v
            elif k == "stored_row" or k == "stored_values":
                o[k] = _j(v, v) if v else None
            else:
                o[k] = v
        out.append(o)
    return out


def json_bytes(tables: list[Table], head: dict, tz: int) -> bytes:
    doc = {"schema": SCHEMA_ID, "schema_version": SCHEMA_VERSION, **head,
           "time_zone": {"label": tz_label(tz), "offset_minutes": tz},
           "notes": ["Times: *_utc is UTC (ISO 8601), *_local the case time zone, *_unix Unix seconds.",
                     "Values marked 'as stored' are exported exactly as read; Orchard does not guess their meaning."],
           "sections": {t.key: {"title": t.title, "source": t.source, "note": t.note or None,
                                "columns": [{"key": k, "label": lab, "type": typ} for k, lab, typ in t.columns],
                                "count": len(t.rows), "rows": json_rows(t, tz)} for t in tables}}
    return json.dumps(doc, ensure_ascii=False, indent=1, default=str).encode("utf-8")


# ------------------------------------------------------------------ XLSX (Office Open XML, written by hand)
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
_X_ESC = re.compile(r"_(x[0-9A-Fa-f]{4}_)")
XLSX_MAX_ROWS = 1_048_575
XLSX_MAX_TEXT = 32_767


def _x(s: str) -> str:
    """Text for an XLSX cell: '_xHHHH_' escapes (ECMA-376 ST_Xstring) for characters XML cannot carry."""
    s = _X_ESC.sub(r"_x005F_\1", s)
    s = _XML_BAD.sub(lambda m: f"_x{ord(m.group()):04X}_", s)
    return html.escape(s, quote=False)


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_name(name: str, used: set) -> str:
    s = re.sub(r"[\[\]:*?/\\]", " ", name).strip().strip("'")[:31] or "Sheet"
    base, n = s, 1
    while s.lower() in used:
        n += 1
        suf = f" ({n})"
        s = base[:31 - len(suf)] + suf
    used.add(s.lower())
    return s


def _excel_serial(ts, minutes: int):
    if ts is None:
        return None
    try:
        return (float(ts) + minutes * 60) / 86400.0 + 25569.0
    except (TypeError, ValueError):
        return None


_STYLES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="yyyy\\-mm\\-dd\\ hh:mm:ss"/></numFmts>
<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font><font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8ECF2"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/><xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""


def _xlsx_sheet(f, head: list[tuple[str, str]], rows, widths: list[float]):
    """Write one worksheet. head: [(label, type)]; rows: lists of (value, type) already split per column."""
    ncols = len(head)
    last = _col(max(0, ncols - 1))
    nrows = len(rows) + 1
    f.write(b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.openxmlformats.org/'
            b'spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">')
    f.write(f'<dimension ref="A1:{last}{nrows}"/><sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" '
            f'activePane="bottomLeft" state="frozen"/><selection pane="bottomLeft" activeCell="A2" sqref="A2"/></sheetView>'
            f'</sheetViews><sheetFormatPr defaultRowHeight="15"/><cols>'.encode())
    f.write("".join(f'<col min="{i + 1}" max="{i + 1}" width="{w:.1f}" customWidth="1"/>' for i, w in enumerate(widths)).encode())
    f.write(b"</cols><sheetData>")
    f.write(('<row r="1">' + "".join(f'<c r="{_col(i)}1" t="inlineStr" s="1"><is><t xml:space="preserve">{_x(lab)}</t></is></c>'
                                     for i, (lab, _t) in enumerate(head)) + "</row>").encode("utf-8"))
    buf = []
    for ri, row in enumerate(rows, start=2):
        cells = []
        for ci, (v, typ) in enumerate(row):
            if v is None or v == "":
                continue
            ref = f"{_col(ci)}{ri}"
            if typ == "date":
                cells.append(f'<c r="{ref}" s="2"><v>{v!r}</v></c>')
            elif isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") \
                    and (isinstance(v, float) or abs(v) < 10 ** 15):  # Excel keeps 15 digits: longer IDs stay text
                cells.append(f'<c r="{ref}"><v>{v!r}</v></c>')
            else:
                s = str(v)
                if len(s) > XLSX_MAX_TEXT:
                    s = s[:XLSX_MAX_TEXT - 60] + " … [cut at Excel's cell limit; the full text is in the CSV/JSON]"
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{_x(s)}</t></is></c>')
        buf.append(f'<row r="{ri}">{"".join(cells)}</row>')
        if len(buf) >= 500:
            f.write("".join(buf).encode("utf-8"))
            buf = []
    if buf:
        f.write("".join(buf).encode("utf-8"))
    f.write(f'</sheetData><autoFilter ref="A1:{last}{nrows}"/>'
            '<pageMargins left="0.5" right="0.5" top="0.6" bottom="0.6" header="0.3" footer="0.3"/></worksheet>'.encode())
    return f"A1:{last}{nrows}"


def xlsx_write(fileobj, sheets: list[tuple[str, list, list]], tz: int, title: str = "Orchard export"):
    """sheets: [(name, columns [(key, label, type)], rows [dict])]. Times become real Excel dates, one column in
    UTC and one in the case time zone. Header bold and frozen, auto-filter on, column widths from the content."""
    z = zipfile.ZipFile(fileobj, "w", zipfile.ZIP_DEFLATED)
    used: set = set()
    names, ranges = [], []
    for name, cols, rows in sheets:
        head, plan = [], []
        for k, lab, typ in cols:
            if typ == "time":
                head += [(f"{lab} (UTC)", "date"), (f"{lab} ({tz_short(tz)})", "date")]
                plan += [(k, "utc"), (k, "local")]
            else:
                head.append((lab, typ))
                plan.append((k, typ))
        chunks = [rows[i:i + XLSX_MAX_ROWS] for i in range(0, len(rows), XLSX_MAX_ROWS)] or [[]]
        for part_no, part in enumerate(chunks, 1):
            sname = _sheet_name(name if part_no == 1 else f"{name} {part_no}", used)
            data = []
            for r in part:
                line = []
                for k, mode in plan:
                    v = r.get(k)
                    if mode == "utc":
                        line.append((_excel_serial(v, 0), "date"))
                    elif mode == "local":
                        line.append((_excel_serial(v, tz), "date"))
                    else:
                        line.append((v, mode))
                data.append(line)
            widths = []
            for ci, (lab, typ) in enumerate(head):
                if typ == "date":
                    widths.append(19.0)
                    continue
                m = len(lab)
                for line in data[:300]:
                    v = line[ci][0]
                    if v is not None:
                        m = max(m, min(80, len(str(v).split("\n", 1)[0])))
                widths.append(float(max(8, min(60, m + 2))))
            n = len(names) + 1
            with z.open(f"xl/worksheets/sheet{n}.xml", "w") as f:
                ranges.append(_xlsx_sheet(f, head, data, widths))
            names.append(sname)
    created = _dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    z.writestr("[Content_Types].xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
               '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
               '<Default Extension="xml" ContentType="application/xml"/>'
               '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
               '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
               + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                         for i in range(1, len(names) + 1))
               + '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
               '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
               "</Types>")
    z.writestr("_rels/.rels",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
               '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
               '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
               "</Relationships>")
    z.writestr("docProps/core.xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
               'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
               f"<dc:title>{_x(title)}</dc:title><dc:creator>Orchard {_x(__version__)}</dc:creator>"
               f'<dcterms:created xsi:type="dcterms:W3CDTF">{created}</dcterms:created></cp:coreProperties>')
    z.writestr("docProps/app.xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
               f"<Application>Orchard {_x(__version__)}</Application></Properties>")
    z.writestr("xl/_rels/workbook.xml.rels",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
               + "".join(f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                         for i in range(1, len(names) + 1))
               + f'<Relationship Id="rId{len(names) + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
               "</Relationships>")
    z.writestr("xl/styles.xml", _STYLES)
    absref = lambda r: re.sub(r"([A-Z]+)(\d+)", r"$\1$\2", r)  # noqa: E731
    quoted = lambda n: "'" + n.replace("'", "''") + "'"  # noqa: E731
    defined = "".join(f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">'
                      f"{_x(quoted(n))}!{absref(ranges[i])}</definedName>" for i, n in enumerate(names))
    z.writestr("xl/workbook.xml",
               '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
               'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><bookViews><workbookView/></bookViews><sheets>'
               + "".join(f'<sheet name="{html.escape(n)}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(names, 1))
               + f"</sheets><definedNames>{defined}</definedNames></workbook>")
    z.close()


# ------------------------------------------------------------------ KML, ICS, VCF
def kml_bytes(t: Table, tz: int, title: str) -> bytes:
    import xml.sax.saxutils as sx
    e = sx.escape
    groups: dict[str, list] = {}
    for r in t.rows:
        groups.setdefault(r["source"] or "Other", []).append(r)
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{e(title)}</name><description>{e('Coordinates as stored on the phone. Times in UTC and ' + tz_label(tz) + '. Made by Orchard ' + __version__ + '.')}</description>"]
    for src, rows in groups.items():
        out.append(f"<Folder><name>{e(src)} ({len(rows)})</name>")
        for r in rows:
            desc = "\n".join(x for x in (
                f"{r.get('time_meaning') or 'Time'}: {utc_text(r['time']) + ' UTC / ' + local_text(r['time'], tz) + ' ' + tz_short(tz) if r['time'] is not None else 'not stored'}",
                r.get("place") or "", f"Orchard record: {r['record']}",
                f"Source: {r.get('source_file') or '—'}, table {r.get('source_table')}, row {r.get('source_row')}") if x)
            out.append(f"<Placemark><name>{e(str(r['n']))}. {e(r['title'] or '')}</name><description>{e(desc)}</description>"
                       + (f"<TimeStamp><when>{iso(r['time'])}</when></TimeStamp>" if r["time"] is not None else "")
                       + f"<Point><coordinates>{r['lon']!r},{r['lat']!r}</coordinates></Point></Placemark>")
        out.append("</Folder>")
    out.append("</Document></kml>\n")
    return "".join(out).encode("utf-8")


def _fold(line: str) -> str:
    """Fold a content line at 75 octets (RFC 5545 / RFC 6350), never inside a UTF-8 character."""
    b = line.encode("utf-8")
    if len(b) <= 75:
        return line
    parts, cur, size = [], "", 0
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > (75 if not parts else 74):
            parts.append(cur)
            cur, size = "", 0
        cur += ch
        size += n
    parts.append(cur)
    return "\r\n ".join(parts)


def _ical_text(s) -> str:
    return (str(s).replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\\n")
            .replace("\n", "\\n").replace("\r", "\\n"))


def _ical_time(ts) -> str | None:
    d = _dt_of(ts)
    return d.strftime("%Y%m%dT%H%M%SZ") if d else None


def ics_bytes(tables: list[Table], case_no: str) -> bytes:
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", f"PRODID:-//Orchard//Orchard {__version__} export//EN", "CALSCALE:GREGORIAN",
             f"X-WR-CALNAME:{_ical_text('Case ' + (case_no or '') + ' calendar (exported by Orchard)')}"]
    stamp = _ical_time(time.time())
    host = re.sub(r"[^A-Za-z0-9.-]", "-", case_no or "case") + ".orchard"
    for t in tables:
        for r in t.rows:
            ev = t.key == "calendar_event"
            lines.append("BEGIN:VEVENT" if ev else "BEGIN:VTODO")
            lines.append(f"UID:{t.key}-{r['id']}@{host}")
            lines.append(f"DTSTAMP:{stamp}")
            start = r.get("f_start") if ev else None
            start = start if start is not None else (r["time"] if ev else None)
            if ev and start is not None:
                allday = str(r.get("f_all_day") or "") in ("1", "True", "true")
                if allday:
                    d0 = _dt_of(start)
                    lines.append(f"DTSTART;VALUE=DATE:{d0.strftime('%Y%m%d')}")
                    if r.get("f_end") is not None and _dt_of(r["f_end"]):
                        lines.append(f"DTEND;VALUE=DATE:{_dt_of(r['f_end']).strftime('%Y%m%d')}")
                else:
                    lines.append(f"DTSTART:{_ical_time(start)}")
                    if r.get("f_end") is not None and _ical_time(r["f_end"]):
                        lines.append(f"DTEND:{_ical_time(r['f_end'])}")
            if not ev and r.get("time") is not None:
                lines.append(f"DUE:{_ical_time(r['time'])}")
            lines.append(f"SUMMARY:{_ical_text(r.get('title') or '')}")
            desc = [r.get("body") or ""]
            for k in ("f_organizer", "f_invitees", "f_calendar", "f_account", "f_start_tz", "f_all_day"):
                if r.get(k) not in (None, ""):
                    lab = {"f_organizer": "Organizer", "f_invitees": "Invitees", "f_calendar": "Calendar",
                           "f_account": "Account", "f_start_tz": "Time zone (as stored)", "f_all_day": "all_day (as stored)"}[k]
                    desc.append(f"{lab}: {r[k]}")
            desc.append(f"Source: {r.get('source_file') or ''}, table {r.get('source_table')}, row {r.get('source_row')}"
                        f" (Orchard record {r['id']})")
            lines.append(f"DESCRIPTION:{_ical_text(chr(10).join(x for x in desc if x))}")
            loc = " · ".join(str(x) for x in (r.get("f_location"), r.get("f_address")) if x)
            if loc:
                lines.append(f"LOCATION:{_ical_text(loc)}")
            if isinstance(r.get("f_latitude"), (int, float)) and isinstance(r.get("f_longitude"), (int, float)):
                lines.append(f"GEO:{r['f_latitude']!r};{r['f_longitude']!r}")
            for k, prop in (("f_created", "CREATED"), ("f_modified", "LAST-MODIFIED")):
                if r.get(k) is not None and _ical_time(r[k]):
                    lines.append(f"{prop}:{_ical_time(r[k])}")
            lines.append("END:VEVENT" if ev else "END:VTODO")
    lines.append("END:VCALENDAR")
    return ("\r\n".join(_fold(x) for x in lines) + "\r\n").encode("utf-8")


def _vc(s) -> str:
    return str(s).replace("\\", "\\\\").replace(",", "\\,").replace(";", "\\;").replace("\r\n", "\\n").replace("\n", "\\n")


def vcf_bytes(t: Table) -> bytes:
    lines = []
    for r in t.rows:
        name = r.get("name") or ""
        lines += ["BEGIN:VCARD", "VERSION:3.0", f"FN:{_vc(name or '(no name)')}", f"N:{_vc(name)};;;;"]
        if r.get("org"):
            lines.append(f"ORG:{_vc(r['org'])}")
        for p in r.get("_phones") or []:
            lab = re.sub(r"[^A-Za-z0-9-]", "", str(p.get("label") or ""))
            lines.append(f"TEL{';TYPE=' + lab.upper() if lab else ''}:{_vc(p.get('value') or '')}")
        for p in r.get("_emails") or []:
            lab = re.sub(r"[^A-Za-z0-9-]", "", str(p.get("label") or ""))
            lines.append(f"EMAIL{';TYPE=' + lab.upper() if lab else ''}:{_vc(p.get('value') or '')}")
        note = [r.get("note") or "", f"Exported by Orchard from {r.get('source_file') or 'the address book'}, row {r.get('source_row')}"]
        lines.append(f"NOTE:{_vc(chr(10).join(x for x in note if x))}")
        if r.get("modified") is not None and _ical_time(r["modified"]):
            lines.append(f"REV:{_ical_time(r['modified'])}")
        lines.append("END:VCARD")
    return ("\r\n".join(_fold(x) for x in lines) + ("\r\n" if lines else "")).encode("utf-8")


# ------------------------------------------------------------------ HTML report
REPORT_CSS = """
:root{--ink:#1b2230;--muted:#5b6577;--line:#d8dde6;--soft:#f3f5f8;--ok:#1f7a52;--warn:#9a5b00;--bad:#a3322a;--accent:#2f5aa8}
*{box-sizing:border-box}
body{margin:0;font:13.5px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,"Noto Sans",sans-serif;color:var(--ink);background:#fff}
main{max-width:1180px;margin:0 auto;padding:36px 32px 80px}
h1{font-size:25px;margin:0 0 4px;font-weight:650}
h2{font-size:18px;margin:34px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--ink)}
h3{font-size:14.5px;margin:20px 0 6px}
p{margin:6px 0}.muted{color:var(--muted)}.small{font-size:12px}
a{color:var(--accent)}
.cover{border:2px solid var(--ink);padding:18px 22px;margin:18px 0 8px}
.kv{display:grid;grid-template-columns:230px 1fr;gap:4px 16px;margin:6px 0}.kv>div:nth-child(odd){color:var(--muted)}
code,.mono{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12px;overflow-wrap:anywhere}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.ok{background:#e3f3ea;color:var(--ok)}.warn{background:#fbefdc;color:var(--warn)}.bad{background:#f8e3e1;color:var(--bad)}
.toc{columns:2;column-gap:40px;padding-left:18px}.toc li{margin:2px 0;break-inside:avoid}
.toc .n{color:var(--muted);font-variant-numeric:tabular-nums}
table{border-collapse:collapse;width:100%;margin:8px 0 4px;font-size:12.5px}
th,td{text-align:left;padding:5px 7px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:var(--soft);font-weight:600}
td{overflow-wrap:anywhere}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.time{white-space:nowrap;font-variant-numeric:tabular-nums}
td.time span{display:block;color:var(--muted);font-size:11.5px}
td.ref{font-size:11px;color:var(--muted);max-width:210px}
td.det div{font-size:12px}td.det b{font-weight:600;color:var(--muted)}
td.thumb{width:96px}td.thumb img{max-width:88px;max-height:88px;border:1px solid var(--line);border-radius:3px;display:block}
.prev img{max-height:64px;max-width:96px;margin:3px 4px 0 0;border:1px solid var(--line);border-radius:3px}
.note{background:var(--soft);border-left:3px solid var(--line);padding:6px 10px;margin:8px 0;font-size:12.5px}
footer{margin-top:40px;padding-top:10px;border-top:1px solid var(--line);color:var(--muted);font-size:12px}
@media print{
  main{max-width:none;padding:0}
  a{color:inherit;text-decoration:none}
  h2{break-after:avoid}
  section.sec{break-before:page}
  thead{display:table-header-group}
  tr,.cover,.kv{break-inside:avoid}
  table{font-size:9.5pt}
  .tag,th{-webkit-print-color-adjust:exact;print-color-adjust:exact}
}
"""


def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _css_str(s: str) -> str:
    return '"' + re.sub(r'["\\\n\r]', lambda m: "\\" + format(ord(m.group()), "x") + " ", s) + '"'


def _time_cell(ts, tz) -> str:
    if ts is None:
        return "<td class='time muted'>—</td>"
    return f"<td class='time'>{_e(local_text(ts, tz))} {_e(tz_short(tz))}<span>{_e(utc_text(ts))} UTC</span></td>"


def _thumb(backup, file_id, name_hint, sink, cache: dict, counter: list) -> str | None:
    """A small JPEG of a picture in the backup, in report/assets/thumbs/ (needs Pillow; PNG/JPEG copied if small)."""
    if not backup or not file_id:
        return None
    if file_id in cache:
        return cache[file_id]
    cache[file_id] = None
    if counter[0] >= THUMB_MAX:
        return None
    bf = backup.by_id(file_id)
    if not bf or not bf.is_file or not bf.size or bf.size > 40 * 1024 * 1024:
        return None
    try:
        data = b"".join(backup.iter_plain(bf))
    except Exception:
        return None
    out = None
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(data))
        im.thumbnail((240, 240))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        b = io.BytesIO()
        im.save(b, "JPEG", quality=80)
        out = (b.getvalue(), ".jpg")
    except Exception:
        if data[:3] == b"\xff\xd8\xff" and len(data) <= 1_500_000:
            out = (data, ".jpg")
        elif data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) <= 1_500_000:
            out = (data, ".png")
    if not out:
        return None
    e = sink.write(f"report/assets/thumbs/{file_id[:16]}{out[1]}", out[0], source=f"Picture preview of backup file {file_id}")
    counter[0] += 1
    cache[file_id] = e["path"][len("report/"):]
    return cache[file_id]


def _html_table(t: Table, tz: int, backup, sink, cache, counter) -> str:
    rows = t.rows[:HTML_MAX_ROWS]
    head = "".join(f"<th class='{'num' if typ in ('int', 'num') else ''}'>{_e(lab)}</th>" for k, lab, typ in t.hcols)
    out = [f"<table><thead><tr>{head}</tr></thead><tbody>"]
    for r in rows:
        cells = []
        for k, lab, typ in t.hcols:
            v = r.get(k)
            if typ == "time":
                cells.append(_time_cell(v, tz))
            elif typ in ("int", "num"):
                cells.append(f"<td class='num'>{_e(v if v is not None else '')}</td>")
            elif typ == "ref":
                ref = " · ".join(str(x) for x in (r.get("source_table") and f"{r['source_table']} row {r.get('source_row')}",
                                                  r.get("source_file")) if x)
                mark = r.get("bookmark_tag")
                mark = "<br><span class='tag warn'>" + _e(mark) + "</span>" if mark else ""
                note = "<br>Note: " + _e(r["examiner_note"]) if r.get("examiner_note") else ""
                cells.append(f"<td class='ref'>{_e(ref)}{mark}{note}</td>")
            elif typ == "details":
                cells.append("<td class='det'>" + "".join(f"<div><b>{_e(a)}:</b> {_e(b)}</div>" for a, b in (v or [])) + "</td>")
            elif typ == "thumb":
                src = _thumb(backup, r.get("file_id"), r.get("title"), sink, cache, counter)
                img = "<img src='" + _e(src) + "' alt=''>" if src else "<span class='muted small'>No preview</span>"
                cells.append(f"<td class='thumb'>{img}</td>")
            else:
                text = _e(v if v is not None else "").replace("\n", "<br>")
                if k == "text" and r.get("_images"):
                    pics = [_thumb(backup, a.get("file_id"), a.get("name"), sink, cache, counter) for a in r["_images"][:4]]
                    text += "".join(f"<div class='prev'><img src='{_e(p)}' alt=''></div>" for p in pics if p)
                if k == "text" and r.get("attachments"):
                    text += f"<div class='muted small'>Attachments: {_e(r['attachments'])}</div>"
                if k == "text" and r.get("flags"):
                    text += f"<div><span class='tag warn'>{_e(r['flags'])}</span></div>"
                cells.append(f"<td>{text}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def _integrity(case, con) -> dict:
    """Check the stored evidence hash list and the key backup files against what was recorded at acquisition."""
    m = queries.meta(con)
    res = {"digest": m.get("evidence_digest"), "files": m.get("evidence_files"), "bytes": m.get("evidence_bytes"),
           "hashed_at": m.get("evidence_hashed_at"), "list_ok": None, "list_now": None, "keys": []}
    p = case.folder / "evidence_hashes.csv"
    if res["digest"] and p.exists():
        res["list_now"] = hash_file(p, ("sha256",))["sha256"]
        res["list_ok"] = res["list_now"] == res["digest"]
    root = None
    for e in reversed(case.audit.entries()):
        if e.get("action") == "evidence.hashed":
            root = (e.get("details") or {}).get("root")
            break
    names = ("Manifest.db", "Manifest.plist", "Info.plist", "Status.plist")
    for r in con.execute("SELECT * FROM evidence_hashes WHERE path IN (?,?,?,?) OR path LIKE '%/Manifest.db' OR path LIKE "
                         "'%/Manifest.plist' OR path LIKE '%/Info.plist' OR path LIKE '%/Status.plist' ORDER BY path LIMIT 12",
                         names):
        fp = Path(root) / r["path"] if root else None
        now = hash_file(long_path(fp), ("sha256",))["sha256"] if fp is not None and os.path.isfile(long_path(fp)) else None
        res["keys"].append({"path": r["path"], "size": r["size"], "sha256": r["sha256"], "md5": r["md5"], "now": now,
                            "ok": None if now is None else now == r["sha256"]})
    res["audit"] = case.audit.verify()
    return res


def report_html(case, con, tables: list[Table], opts: dict, sink, backup, wa_index: str | None, progress=None) -> None:
    """Write report/index.html and report/assets/ into the sink."""
    tz = opts["tz"]
    meta = case.load_meta()
    dev = queries.meta(con).get("device") or {}
    ev = meta.get("evidence") or {}
    integ = _integrity(case, con)
    now = time.time()
    case_no = meta.get("case_number") or ""
    t_full = lambda ts: (f"{local_text(ts, tz)} {tz_short(tz)} ({utc_text(ts)} UTC)" if ts is not None else "—")  # noqa: E731
    out = []
    w = out.append
    head_l = f"Case {case_no}" + (f" · Exhibit {meta.get('exhibit')}" if meta.get("exhibit") else "")
    w("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
      f"<title>{_e(head_l)} — Orchard export report</title><link rel='stylesheet' href='assets/report.css'>"
      f"<style>@page{{size:A4;margin:16mm 12mm 16mm 12mm;@top-left{{content:{_css_str(head_l)};font:9pt sans-serif;color:#555}}"
      f"@top-right{{content:{_css_str('Orchard export report')};font:9pt sans-serif;color:#555}}"
      f"@bottom-left{{content:{_css_str('Generated ' + utc_text(now) + ' UTC')};font:8pt sans-serif;color:#777}}"
      "@bottom-right{content:\"Page \" counter(page) \" of \" counter(pages);font:9pt sans-serif;color:#555}}</style>"
      "</head><body><main>")
    w(f"<h1>Forensic export report — case {_e(case_no)}</h1>")
    w(f"<p class='muted'>Exhibit {_e(meta.get('exhibit') or '—')} · examiner {_e(meta.get('examiner') or '—')} · "
      f"generated {_e(t_full(now))} by Orchard {_e(__version__)}</p>")
    if ev.get("demo"):
        w("<p class='tag bad'>Demo data — produced by Orchard's simulated device, not real evidence.</p>")
    scope = ", ".join(lab for k, lab in SCOPES if k in opts["scopes"])
    filters = []
    if opts.get("since") is not None or opts.get("until") is not None:
        filters.append(f"dates {opts.get('since_date') or 'start'} to {opts.get('until_date') or 'end'} ({tz_label(tz)})")
    if opts.get("tagged_only"):
        filters.append("bookmarked items only" + (f" (tags: {', '.join(t or 'no tag' for t in opts['tags'])})" if opts.get("tags") else ""))
    if opts.get("chats"):
        filters.append(f"{len(opts['chats'])} chosen chat(s)")
    w("<div class='cover'><div class='kv'>")
    for k, v in [("Case number", case_no), ("Exhibit", meta.get("exhibit")), ("Examiner", meta.get("examiner")),
                 ("Device", f"{dev.get('device_name') or ''} ({dev.get('product_name') or dev.get('product_type') or ''})"),
                 ("iOS", f"{dev.get('ios_version') or '—'} ({dev.get('build') or '—'})"), ("Serial number", dev.get("serial")),
                 ("IMEI", dev.get("imei")), ("Phone number", dev.get("phone_number")), ("UDID", dev.get("udid")),
                 ("Backup date", t_full(dev.get("last_backup")) if dev.get("last_backup") else "—"),
                 ("Backup encrypted", "Yes" if dev.get("encrypted") else "No"),
                 ("Evidence source", "Acquired with Orchard" if ev.get("type") == "acquisition" else "Existing backup"),
                 ("Exported", scope or "—"), ("Limited to", "; ".join(filters) or "nothing (everything in the chosen areas)"),
                 ("Times", f"{tz_label(tz)} with UTC beside it")]:
        w(f"<div>{_e(k)}</div><div>{_e(v if v not in (None, '') else '—')}</div>")
    w("</div></div>")

    # contents
    secs = [("integrity", "Acquisition and integrity", None)] + [(t.key, t.title, len(t.rows)) for t in tables]
    if wa_index:
        secs.append(("whatsapp_chats_pages", "WhatsApp chats (pages)", None))
    secs.append(("about", "How to read and verify this report", None))
    w("<h2>Contents</h2><ol class='toc'>" + "".join(
        f"<li><a href='#{_e(k)}'>{_e(lab)}</a>{' <span class=n>(' + format(n, ',') + ')</span>' if n is not None else ''}</li>"
        for k, lab, n in secs) + "</ol>")

    # integrity
    w("<section class='sec' id='integrity'><h2>Acquisition and integrity</h2><div class='kv'>")
    lst = ("<span class='tag ok'>verified now</span>" if integ["list_ok"] else
           "<span class='tag bad'>does not match</span>" if integ["list_ok"] is False else "<span class='tag warn'>not checked</span>")
    w(f"<div>Evidence files hashed</div><div>{_e(integ['files'] or '—')} files, "
      f"{_e(human_size(int(integ['bytes'])) if integ['bytes'] else '—')} (MD5 and SHA-256 of every file)</div>")
    w(f"<div>SHA-256 of the hash list</div><div class='mono'>{_e(integ['digest'] or 'not computed')} {lst}</div>")
    if integ["list_ok"] is False:
        w(f"<div>Hash list SHA-256 now</div><div class='mono'>{_e(integ['list_now'])}</div>")
    w(f"<div>Hashed at</div><div>{_e(integ['hashed_at'] or '—')}</div>")
    a = integ["audit"]
    chain = ("<span class='tag ok'>chain verified</span>" if a["ok"] else
             "<span class='tag bad'>chain broken at entry " + _e(a.get("broken_at")) + "</span>")
    w(f"<div>Audit log</div><div>{chain} {a['entries']} entries</div>")
    if a.get("head"):
        w(f"<div>Audit head hash</div><div class='mono'>{_e(a['head'])}</div>")
    w("</div>")
    if integ["keys"]:
        w("<h3>Key backup files, hashed again for this report</h3><table><thead><tr><th>File</th><th class='num'>Size</th>"
          "<th>SHA-256 recorded at acquisition</th><th>Now</th></tr></thead><tbody>")
        for k in integ["keys"]:
            st = ("<span class='tag ok'>same</span>" if k["ok"] else "<span class='tag bad'>different</span>" if k["ok"] is False
                  else "<span class='tag warn'>file not reachable</span>")
            w(f"<tr><td class='mono'>{_e(k['path'])}</td><td class='num'>{k['size']:,}</td><td class='mono'>{_e(k['sha256'])}</td><td>{st}</td></tr>")
        w("</tbody></table>")
    srcs = [dict(r) for r in con.execute("SELECT artifact, domain, path, size, working_sha256 FROM sources ORDER BY artifact")]
    if srcs:
        w("<h3>Databases read (working copies)</h3><table><thead><tr><th>Artifact</th><th>File</th><th class='num'>Size</th>"
          "<th>SHA-256</th></tr></thead><tbody>" + "".join(
              f"<tr><td>{_e(s['artifact'])}</td><td class='mono'>{_e(s['domain'])}/{_e(s['path'])}</td><td class='num'>{_e(s['size'])}</td>"
              f"<td class='mono'>{_e(s['working_sha256'])}</td></tr>" for s in srcs) + "</tbody></table>")
    w("</section>")

    # sections
    cache: dict = {}
    counter = [0]
    for i, t in enumerate(tables):
        if progress:
            progress(i / max(1, len(tables)), f"Report: {t.title}")
        w(f"<section class='sec' id='{_e(t.key)}'><h2>{_e(t.title)} ({len(t.rows):,})</h2>")
        w(f"<p class='muted small'>Source: {_e(t.source)}.{' ' + _e(t.note) if t.note else ''}</p>")
        if not t.rows:
            w("<p class='muted'>No records in this part of the case for the chosen limits.</p></section>")
            continue
        if t.key == "whatsapp_messages" and wa_index:
            w(f"<p class='note'>Each chat is also exported as a WhatsApp-style page: <a href='{_e(wa_index)}'>open the WhatsApp chats</a>.</p>")
        if len(t.rows) > HTML_MAX_ROWS:
            rel = sink.write(f"report/data/{t.key}.csv", csv_bytes(t, tz), source=t.source)["path"]
            w(f"<p class='note'>This page shows the first {HTML_MAX_ROWS:,} of {len(t.rows):,} records; every record is in "
              f"<a href='{_e(rel[len('report/'):])}'>{_e(rel[len('report/'):])}</a>.</p>")
        w(_html_table(t, tz, backup, sink, cache, counter))
        w("</section>")
    if opts.get("scope_mode") == "whole":
        from . import forensics_report, keywords
        tt = lambda ts: _e(t_full(ts))  # noqa: E731
        extra = keywords.report_html(con, _e, tt) + forensics_report.report_html(case, con, _e, tt)
        if extra:
            w(f"<section class='sec' id='analysis'>{extra}</section>")
    if wa_index:
        w(f"<section class='sec' id='whatsapp_chats_pages'><h2>WhatsApp chats (pages)</h2><p>Every exported chat looks as it "
          f"did in WhatsApp, with quotes, reactions, deleted messages, calls, group events and media. "
          f"<a href='{_e(wa_index)}'>Open the list of chats</a>. Each chat folder also holds the chat in WhatsApp's own text "
          f"format (chat.txt), as CSV and as JSON.</p></section>")
    w("<section class='sec' id='about'><h2>How to read and verify this report</h2>"
      f"<p>Times are shown in {_e(tz_label(tz))} with UTC beside them. Each record keeps the file, table and row it was read "
      "from and the SHA-256 of the working copy of that database. Values and codes whose meaning is not published are "
      "shown as stored, never interpreted.</p><p>The folder this report is in holds <code>manifest.csv</code>, the SHA-256 of "
      "every file of this export; the case's audit log records the export, the manifest's SHA-256 and every file's SHA-256. "
      "To check a file on Windows: <code>Get-FileHash -Algorithm SHA256 &lt;file&gt;</code> in PowerShell.</p>"
      "<p>To make a PDF: open this page in any browser, Print, and choose Save as PDF. Every page carries the case number "
      "and its page number.</p></section>")
    w(f"<footer>{_e(head_l)} · examiner {_e(meta.get('examiner') or '—')} · Orchard {_e(__version__)} · generated {_e(t_full(now))}</footer>")
    w("</main></body></html>")
    sink.write("report/assets/report.css", REPORT_CSS.encode("utf-8"), source="Report style sheet")
    sink.write("report/index.html", "".join(out).encode("utf-8"), source="HTML report")


# ------------------------------------------------------------------ the export job
def _readme(meta, opts, tables, files_note: str, package: bool) -> str:
    tz = opts["tz"]
    L = [f"Orchard export — case {meta.get('case_number') or ''}",
         "=" * 60,
         f"Exhibit: {meta.get('exhibit') or '-'}    Examiner: {meta.get('examiner') or '-'}",
         f"Made by Orchard {__version__} on {utc_text(time.time())} UTC ({local_text(time.time(), tz)} {tz_short(tz)}).",
         "",
         "What was exported: " + (", ".join(lab for k, lab in SCOPES if k in opts["scopes"]) or "-"),
         "Formats: " + ", ".join(lab for k, lab in FORMATS if k in opts["formats"]),
         ]
    lim = []
    if opts.get("since") is not None or opts.get("until") is not None:
        lim.append(f"from {opts.get('since_date') or 'the start'} to {opts.get('until_date') or 'the end'} (whole days, {tz_label(tz)}); "
                   "records without a time are left out")
    if opts.get("tagged_only"):
        lim.append("bookmarked items only")
    if opts.get("chats"):
        lim.append(f"{len(opts['chats'])} chosen chat(s)")
    L.append("Limited to: " + ("; ".join(lim) if lim else "nothing (everything in the chosen areas)"))
    L += ["", "Records per part:"] + [f"  {t.title}: {len(t.rows):,}" for t in tables]
    L += ["", "What is where:",
          "  report/index.html   the report; open it in any browser (no internet needed). Print > Save as PDF gives a",
          "                      paginated PDF with the case number and page numbers on every page.",
          "  data/               one CSV per part (UTF-8, opens in Excel), export.json, export.xlsx",
          "  whatsapp/           one folder per chat: chat.html (as in WhatsApp), chat.txt (WhatsApp's own export",
          "                      format), chat.csv, chat.json and media/",
          "  locations.kml, calendar.ics, contacts.vcf   for Google Earth, calendar programs and address books",
          "  manifest.csv        size and SHA-256 of every file, where it came from and when it was written",
          ]
    if package:
        L += ["  audit/              the case's audit log (audit_log.jsonl) and a readable excerpt (audit_excerpt.csv).",
              "                      The SHA-256 of this ZIP is recorded in the case's audit log after the ZIP was made,",
              "                      so it cannot be inside the ZIP itself; it is in the .sha256 file next to the ZIP."]
    L += ["", "Times: every time is given in UTC and in " + tz_label(tz) + ". In CSV files each time has two columns;",
          "in Excel they are real dates; in JSON *_utc, *_local and *_unix.",
          "Values marked 'as stored' are exactly as read from the phone's databases. Orchard does not guess the",
          "meaning of codes that are not published.",
          "", "To verify a file on Windows (PowerShell):  Get-FileHash -Algorithm SHA256 <file>",
          "and compare it with manifest.csv. " + files_note, ""]
    return "\r\n".join(L)


def _manifest_csv(entries: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["path", "size_bytes", "sha256", "source", "exported_utc"])
    for e in sorted(entries, key=lambda x: x["path"]):
        w.writerow([e["path"], e["size"], e["sha256"], e["source"], e["exported_utc"]])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


def _audit_files(case, sink, tz):
    entries = case.audit.entries()
    v = case.audit.verify()
    sink.write("audit/audit_log.jsonl", "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries).encode("utf-8"),
               source="Copy of the case audit log (hash-chained, one JSON entry per line)")
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["seq", "time_utc", f"time_{tz_short(tz)}", "actor", "action", "details", "entry_sha256"])
    for e in entries:
        if str(e.get("action", "")).endswith((".viewed", ".searched", ".compared")):
            continue
        try:
            ts = _dt.datetime.fromisoformat(str(e["ts"]).replace("Z", "+00:00")).timestamp()
        except ValueError:
            ts = None
        det = json.dumps(e.get("details"), ensure_ascii=False)
        w.writerow([e["seq"], e["ts"], local_text(ts, tz), e.get("actor"), e.get("action"),
                    det if len(det) <= 2000 else det[:2000] + "…", e.get("hash")])
    w.writerow([])
    w.writerow(["chain", "verified" if v["ok"] else f"broken at entry {v.get('broken_at')}", "", "", "", f"{v['entries']} entries", v.get("head") or ""])
    sink.write("audit/audit_excerpt.csv", ("\ufeff" + buf.getvalue()).encode("utf-8"),
               source="Audit log excerpt (viewing and searching entries left out)")


def normalise(opts: dict, meta: dict) -> dict:
    """Check and complete the examiner's choices. Raises ValueError with a plain message."""
    o = dict(opts or {})
    scopes = o.get("scopes") or []
    if o.get("scope_mode") == "whole" or "whole" in scopes:
        scopes = [k for k, _ in SCOPES]
        o["scope_mode"] = "whole"
    else:
        o["scope_mode"] = "chosen"
    scopes = [s for s in scopes if s in dict(SCOPES)]
    if not scopes:
        raise ValueError("Choose at least one part of the case to export.")
    fmts = [f for f in (o.get("formats") or []) if f in dict(FORMATS)]
    if not [f for f in fmts if f != "package"]:
        raise ValueError("Choose at least one format.")
    try:
        tz = int(o.get("tz_minutes")) if o.get("tz_minutes") not in (None, "") else case_tz(meta)
    except (TypeError, ValueError):
        raise ValueError("The time zone is not valid.")
    if not -720 <= tz <= 840:
        raise ValueError("The time zone is not valid.")
    try:
        since = parse_day(o.get("since_date"), tz)
        until = parse_day(o.get("until_date"), tz, end=True)
    except ValueError:
        raise ValueError("A date is not valid. Use the date picker (year-month-day).")
    if since is not None and until is not None and until <= since:
        raise ValueError("The end date is before the start date.")
    chats = [int(x) for x in (o.get("chats") or [])]
    name = str(o.get("name") or "").strip() or (
        "whole case" if o["scope_mode"] == "whole" else "_".join(scopes[:3]) + ("_more" if len(scopes) > 3 else ""))
    return {"scopes": scopes, "scope_mode": o["scope_mode"], "formats": fmts, "tz": tz, "since": since, "until": until,
            "since_date": (o.get("since_date") or None), "until_date": (o.get("until_date") or None),
            "tagged_only": bool(o.get("tagged_only")), "tags": [str(t) for t in (o.get("tags") or [])],
            "chats": chats or None, "media": bool(o.get("media", True)), "name": name}


def run(case, backup, store, opts: dict, progress=None, cancel: threading.Event | None = None) -> dict:
    """Run one export into a new folder under CASE/exports and return a summary (folder, files, hashes)."""
    t0 = time.monotonic()
    meta = case.load_meta()
    o = normalise(opts, meta)
    tz = o["tz"]

    def tick(frac, msg):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if progress:
            progress(max(0.0, min(1.0, frac)), msg)

    # short names keep paths well under Windows' 260-character limit when the folder is copied elsewhere
    folder = new_folder(case, f"{str(meta.get('case_number') or 'case')[:16]}_{o['name'][:24]}")
    package = "package" in o["formats"]
    zip_name = safe_name(folder.name, 70) + ".zip"
    sink = ZipSink(folder / zip_name, safe_name(folder.name, 70)) if package else DirSink(folder)
    head = {"case": {"case_number": meta.get("case_number"), "exhibit": meta.get("exhibit"), "examiner": meta.get("examiner")},
            "generated_utc": now_iso(), "tool": f"Orchard {__version__}",
            "scope": o["scopes"], "limits": {"since_utc": iso(o["since"]) if o["since"] is not None else None,
                                             "until_utc": iso(o["until"]) if o["until"] is not None else None,
                                             "bookmarked_only": o["tagged_only"], "tags": o["tags"] or None,
                                             "chats": o["chats"]}}
    wa_summary = None
    try:
        tick(0.02, "Reading the case")
        con = case.connect()
        try:
            tables = collect(con, o)
            tick(0.12, "Writing data files")
            fm = o["formats"]
            if "csv" in fm:
                for t in tables:
                    sink.write(f"data/{t.key}.csv", csv_bytes(t, tz), source=t.source)
            if "json" in fm:
                sink.write("data/export.json", json_bytes(tables, head, tz), source="All exported parts (JSON)")
            if "xlsx" in fm:
                tick(0.18, "Writing the Excel workbook")
                info = [{"k": k, "v": v} for k, v in [
                    ("Case number", meta.get("case_number")), ("Exhibit", meta.get("exhibit")), ("Examiner", meta.get("examiner")),
                    ("Generated (UTC)", utc_text(time.time())), ("Tool", f"Orchard {__version__}"),
                    ("Time zone of the second time column", tz_label(tz)),
                    ("Parts", ", ".join(t.title for t in tables)), ("Note", "Values marked 'as stored' are exactly as read.")]]
                sheets = [("Case", [("k", "Field", "text"), ("v", "Value", "text")], info)]
                sheets += [(t.title, t.columns, t.rows) for t in tables]
                with sink.open("data/export.xlsx", source="All exported parts (Excel workbook)") as fh:
                    xlsx_write(fh, sheets, tz, f"Case {meta.get('case_number') or ''} export")
            locs = next((t for t in tables if t.key == "locations"), None)
            if "kml" in fm and locs is not None:
                sink.write("locations.kml", kml_bytes(locs, tz, f"Case {meta.get('case_number') or ''} locations"), source=locs.source)
            cal = [t for t in tables if t.key in CAL_KINDS]
            if "ics" in fm and cal:
                sink.write("calendar.ics", ics_bytes(cal, meta.get("case_number") or ""), source="case.db items (Calendar, Reminders)")
            cts = next((t for t in tables if t.key == "contacts"), None)
            if "vcf" in fm and cts is not None:
                sink.write("contacts.vcf", vcf_bytes(cts), source=cts.source)
            wa_index = None
            if "wa_chats" in fm and "whatsapp" in o["scopes"] and store is not None and store.available:
                from .wa_export import export_to_sink
                ids = None
                if o["chats"]:
                    jids = {r[0] for r in con.execute(f"SELECT ident FROM conversations WHERE app LIKE 'WhatsApp%' AND id IN "
                                                       f"({','.join('?' * len(o['chats']))})", o["chats"])}
                    ids = [c["id"] for c in store.chats("all") if c.get("jid") in jids]
                if ids is None or ids:
                    wmeta = {"case_number": meta.get("case_number"), "exhibit": meta.get("exhibit"),
                             "examiner": meta.get("examiner"), "version": __version__, "tz_minutes": tz}
                    wa_summary = export_to_sink(store, backup, sink, "whatsapp/", ids, o["media"] and backup is not None, wmeta,
                                                lambda f, m: tick(0.3 + 0.55 * f, m), cancel,
                                                only="bookmarked" if o["tagged_only"] else None,
                                                since=o["since"], until=o["until"])
                    if wa_summary and wa_summary["chats"]:
                        wa_index = "../whatsapp/index.html"
            if "html" in fm:
                tick(0.86, "Writing the report")
                report_html(case, con, tables, o, sink, backup, wa_index, lambda f, m: tick(0.86 + 0.08 * f, m))
        finally:
            con.close()
        if package:
            tick(0.95, "Adding the audit log")
            _audit_files(case, sink, tz)
        tick(0.96, "Writing the manifest")
        n_files = len(sink.entries)
        sink.write("README.txt", _readme(meta, o, tables, f"This export has {n_files + 1} files besides manifest.csv.",
                                         package).encode("utf-8"), source="Explanation of this export")
        man = _manifest_csv(sink.entries)
        files = list(sink.entries)
        man_entry = sink.write("manifest.csv", man, source="List of every file in this export with its SHA-256")
        result = {"folder": folder.name, "files": len(files) + 1, "bytes": sum(e["size"] for e in files) + len(man),
                  "manifest_sha256": man_entry["sha256"], "package": None}
        if package:
            tick(0.98, "Sealing the evidence package")
            zp = sink.close()
            zh = hash_file(long_path(zp), ("sha256",))
            side = DirSink(folder)
            sc = side.write(zp.name + ".sha256", f"{zh['sha256']} *{zp.name}\n".encode("ascii"),
                            source="SHA-256 of the evidence package")
            result["package"] = {"file": zp.name, "sha256": zh["sha256"], "bytes": zh["size"],
                                 "sha256_file": sc["path"], "sha256_file_sha256": sc["sha256"]}
            result["bytes"] = zh["size"]
    except BaseException:
        sink.abort()
        shutil.rmtree(long_path(folder), ignore_errors=True)
        raise
    listed = files if len(files) <= MAX_AUDIT_FILES else []
    case.audit.append("export.created", {
        "folder": f"exports/{folder.name}", "scope": o["scopes"], "formats": o["formats"], "time_zone": tz_label(tz),
        "limits": head["limits"], "records": {t.key: len(t.rows) for t in tables},
        "whatsapp_chats": wa_summary["chats"] if wa_summary else 0, "files": result["files"], "bytes": result["bytes"],
        "manifest_sha256": result["manifest_sha256"],
        "files_sha256": [[e["path"], e["sha256"]] for e in listed] + [["manifest.csv", result["manifest_sha256"]]],
        "files_not_listed_here": 0 if listed else len(files),
        "package": result["package"]})
    if package:
        pk = result["package"]
        case.audit.append("export.package_sealed", {"file": f"exports/{folder.name}/{pk['file']}", "sha256": pk["sha256"],
                                                    "bytes": pk["bytes"], "sha256_file": pk["sha256_file"],
                                                    "sha256_file_sha256": pk["sha256_file_sha256"]})
    result.update({"seconds": round(time.monotonic() - t0, 2), "records": {t.title: len(t.rows) for t in tables},
                   "whatsapp_chats": wa_summary["chats"] if wa_summary else 0,
                   "open": f"{folder.name}/report/index.html" if "html" in o["formats"] and not package else None})
    return result


# ------------------------------------------------------------------ past exports
def _audit_hashes(case) -> dict:
    """Export file (relative to exports/) -> SHA-256 recorded in the audit log."""
    out = {}
    for e in case.audit.entries():
        d = e.get("details") or {}
        a = e.get("action") or ""
        if a == "export.created":
            base = str(d.get("folder") or "").replace("exports/", "", 1)
            for p, h in d.get("files_sha256") or []:
                out[f"{base}/{p}"] = h
        elif a == "export.package_sealed":
            out[str(d.get("file") or "").replace("exports/", "", 1)] = d.get("sha256")
            if d.get("sha256_file"):
                base = str(d.get("file") or "").replace("exports/", "", 1).rsplit("/", 1)[0]
                out[f"{base}/{d['sha256_file']}"] = d.get("sha256_file_sha256")
        elif isinstance(d.get("file"), str) and d.get("sha256"):
            out[d["file"].replace("exports/", "", 1)] = d["sha256"]
    return out


def list_exports(case) -> list[dict]:
    base = case.folder / "exports"
    if not base.is_dir():
        return []
    audited = _audit_hashes(case)
    out = []
    for p in sorted(base.iterdir(), key=lambda x: x.name, reverse=True):
        if p.name.endswith(".part"):
            continue
        if p.is_dir():
            man = p / "manifest.csv"
            files = []
            if man.exists():
                with open(man, encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        files.append({"path": r["path"], "size": int(r["size_bytes"] or 0), "sha256": r["sha256"]})
            extra = sorted(x.name for x in p.iterdir() if x.is_file() and x.name != "manifest.csv"
                           and not any(fl["path"] == x.name for fl in files))
            for name in extra:  # the evidence package and its .sha256 file sit next to each other
                st = (p / name).stat()
                files.append({"path": name, "size": st.st_size, "sha256": audited.get(f"{p.name}/{name}")})
            main = next((f["path"] for f in files if f["path"] == "report/index.html"), None)
            pkg = next((f["path"] for f in files if f["path"].endswith(".zip")), None)
            out.append({"name": p.name, "folder": True, "files": len(files) + (1 if man.exists() else 0),
                        "bytes": sum(f["size"] for f in files) + (man.stat().st_size if man.exists() else 0),
                        "manifest_sha256": audited.get(f"{p.name}/manifest.csv"), "report": main, "package": pkg,
                        "time": p.stat().st_mtime, "list": files[:400]})
        elif p.is_file():
            st = p.stat()
            out.append({"name": p.name, "folder": False, "files": 1, "bytes": st.st_size, "sha256": audited.get(p.name),
                        "time": st.st_mtime})
    return out


def verify_export(case, name: str) -> dict:
    """Hash every file of one export again and compare with its manifest.csv and with the audit log.
    For an evidence package the ZIP's SHA-256 is checked, then every file inside it against the manifest inside it."""
    base = (case.folder / "exports").resolve()
    p = (base / name).resolve()
    if base not in p.parents or not p.is_dir():
        raise FileNotFoundError("No such export.")
    audited = _audit_hashes(case)
    rows, pkg, man_now = [], None, None
    man = p / "manifest.csv"
    if man.exists():
        man_now = hash_file(long_path(man), ("sha256",))["sha256"]
        with open(man, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                fp = p / r["path"]
                now = hash_file(long_path(fp), ("sha256",))["sha256"] if fp.is_file() else None
                rows.append({"path": r["path"], "ok": now == r["sha256"], "missing": now is None})
        man_ok = audited.get(f"{p.name}/manifest.csv") == man_now
    else:
        zips = sorted(p.glob("*.zip"))
        if not zips:
            raise FileNotFoundError("This export has no manifest.csv.")
        z = zips[0]
        now = hash_file(long_path(z), ("sha256",))["sha256"]
        want = audited.get(f"{p.name}/{z.name}")
        pkg = {"file": z.name, "ok": want is not None and now == want, "sha256": now}
        with zipfile.ZipFile(long_path(z)) as zf:
            names = zf.namelist()
            mname = next((n for n in names if n.count("/") == 1 and n.endswith("/manifest.csv")), None)
            if mname is None:
                raise FileNotFoundError("The evidence package has no manifest.csv.")
            top = mname.split("/", 1)[0]
            text = zf.read(mname).decode("utf-8-sig")
            man_now = hashlib.sha256(zf.read(mname)).hexdigest()
            for r in csv.DictReader(io.StringIO(text)):
                arc = f"{top}/{r['path']}"
                if arc not in names:
                    rows.append({"path": r["path"], "ok": False, "missing": True})
                    continue
                h = hashlib.sha256()
                with zf.open(arc) as f:
                    for chunk in iter(lambda: f.read(1024 * 1024), b""):
                        h.update(chunk)
                rows.append({"path": r["path"], "ok": h.hexdigest() == r["sha256"], "missing": False})
        man_ok = audited.get(f"{p.name}/manifest.csv") == man_now
    bad = [r for r in rows if not r["ok"]]
    res = {"name": p.name, "checked": len(rows), "changed": [r["path"] for r in bad if not r["missing"]],
           "missing": [r["path"] for r in bad if r["missing"]], "manifest_ok": man_ok, "package": pkg}
    res["ok"] = not bad and man_ok and (pkg is None or pkg["ok"])
    case.audit.append("export.verified", {"folder": f"exports/{p.name}", "ok": res["ok"], "files_checked": len(rows),
                                          "changed": res["changed"][:50], "missing": res["missing"][:50]})
    return res


def save_flat(case, fname: str, data: bytes) -> str:
    """Save one file directly in CASE/exports (the lists' CSV buttons), never replacing an existing file.
    Returns the name used (a -2, -3 … suffix when the name is taken)."""
    base = case.folder / "exports"
    base.mkdir(exist_ok=True)
    fname = safe_name(fname, 80)
    stem, dot, ext = fname.rpartition(".")
    if not dot:
        stem, ext = fname, ""
    for n in range(1, 1000):
        name = fname if n == 1 else (f"{stem}-{n}.{ext}" if ext else f"{stem}-{n}")
        p = base / name
        guard(case, p)
        try:
            with open(long_path(p), "xb") as f:
                f.write(data)
        except FileExistsError:
            continue
        return name
    raise FileExistsError("Could not find a free file name in exports/.")
