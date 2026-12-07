"""Shared pieces of the case-review features (keyword lists, people, map, bookmark tags).

The tables these features add to case.db are created on first use, so cases made by older versions open as before.
Every file they write goes to CASE/exports and its SHA-256 goes in the audit log.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import re
import time

from .util import iso, now_iso

IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))  # Indian Standard Time, fixed UTC+05:30 (no daylight saving)

# Bookmark tags, in report order. Bookmarks made without a tag (older cases, older API callers) have none.
TAGS = ("Key evidence", "Relevant", "Review")

SCHEMA = """
CREATE TABLE IF NOT EXISTS keyword_lists (id INTEGER PRIMARY KEY, name TEXT, file_name TEXT, sha256 TEXT,
    encoding TEXT, created TEXT, run_at TEXT, indexed_at TEXT);
CREATE TABLE IF NOT EXISTS keyword_terms (id INTEGER PRIMARY KEY, list_id INTEGER, pos INTEGER, term TEXT,
    hits INTEGER, error TEXT);
CREATE TABLE IF NOT EXISTS keyword_hits (term_id INTEGER, message_id INTEGER, PRIMARY KEY (term_id, message_id));
CREATE INDEX IF NOT EXISTS keyword_terms_list ON keyword_terms(list_id, pos);
"""


def ensure(con) -> None:
    """Create the review tables and the bookmarks.tag column if this case does not have them yet."""
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(bookmarks)")}
    if cols and "tag" not in cols:
        con.execute("ALTER TABLE bookmarks ADD COLUMN tag TEXT")
    con.commit()


def ist(ts) -> str | None:
    """A Unix time as 'YYYY-MM-DD HH:MM:SS IST'."""
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(float(ts), IST).strftime("%Y-%m-%d %H:%M:%S IST")
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def utc(ts) -> str | None:
    """A Unix time as 'YYYY-MM-DD HH:MM:SS UTC'."""
    s = iso(ts)
    return s.replace("T", " ").replace("Z", " UTC") if s else None


def write_export(case, stem: str, ext: str, data: bytes, action: str, details: dict) -> dict:
    """Save an export in CASE/exports and record its SHA-256 in the audit log."""
    out = case.folder / "exports"
    out.mkdir(exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-")[:60] or "export"
    name = f"{safe}_{time.strftime('%Y%m%d-%H%M%S')}.{ext}"
    p = out / name
    n = 1
    while p.exists():
        n += 1
        name = f"{safe}_{time.strftime('%Y%m%d-%H%M%S')}-{n}.{ext}"
        p = out / name
    p.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    case.audit.append(action, {"file": name, "sha256": digest, "bytes": len(data), **details})
    return {"name": name, "sha256": digest, "bytes": len(data), "url": f"/api/export/review/{name}"}


def save_bookmark(case, con, b: dict) -> dict:
    """Add a bookmark, or change the note or tag of an existing one (fields left out of `b` are kept).

    `tag` is one of TAGS, or null for none. Older callers that send only kind, ref and note work as before.
    """
    ensure(con)
    if "tag" in b and b["tag"] not in (None, "") and b["tag"] not in TAGS:
        raise ValueError("Unknown tag. Use " + ", ".join(TAGS) + ".")
    kind, ref = b.get("kind") or "message", int(b["ref"])
    tag = b.get("tag") or None
    with con:
        old = con.execute("SELECT note, tag FROM bookmarks WHERE kind=? AND ref=?", (kind, ref)).fetchone()
        if old:
            note = (b.get("note") or "") if "note" in b else old["note"]
            tag = tag if "tag" in b else old["tag"]
            con.execute("UPDATE bookmarks SET note=?, tag=? WHERE kind=? AND ref=?", (note, tag, kind, ref))
        else:
            note = b.get("note") or ""
            con.execute("INSERT INTO bookmarks (kind, ref, note, created, tag) VALUES (?,?,?,?,?)",
                        (kind, ref, note, now_iso(), tag))
    case.audit.append("bookmark.updated" if old else "bookmark.added",
                      {"kind": kind, "ref": ref, "tag": tag, "note": note})
    return {"ok": True, "kind": kind, "ref": ref, "tag": tag, "note": note}
