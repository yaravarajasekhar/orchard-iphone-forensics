"""Safari: history, bookmarks and open tabs.

Paths, tables and columns follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/safariHistory.py,
safariBookmarks.py, safariTabs.py). In a backup the files sit in HomeDomain Library/Safari/ (iOS 16 and
earlier) or the Safari app container AppDomain-com.apple.mobilesafari Library/Safari/ (newer builds keep
some of them there); both are read. Every column is checked with PRAGMA table_info before it is read.
"""
from __future__ import annotations

import plistlib

from .. import nska
from ..util import has_table, open_sqlite_working, table_columns, to_unix
from .common import cocoa_or_unix, raw_row, raw_value, select_list

SAFARI_DOMAINS = ("HomeDomain", "AppDomain-com.apple.mobilesafari")

FIELDS = {
    "safari_history": [
        ("visit_count", "Visits of this address", "num"),
        ("redirect_source", "Redirected from", "url"),
        ("redirect_destination", "Redirected to", "url"),
        ("load_successful", "load_successful (as stored)", "raw"),
        ("origin", "origin (as stored)", "raw"),
        ("profile", "Safari profile", None),
        ("visit_time", "visit_time (as stored)", "raw"),
    ],
    "safari_bookmark": [
        ("folder", "Folder", None),
        ("hidden", "hidden (as stored)", "raw"),
        ("type", "type (as stored)", "raw"),
    ],
    "safari_tab": [
        ("store", "Read from", None),
        ("device", "On device", None),
        ("group", "Tab group or parent (as stored)", None),
        ("last_viewed", "Last viewed", "time"),
        ("last_visit", "Last visited", "time"),
        ("closed", "Closed", "time"),
        ("created", "Record created", "time"),
        ("modified", "Record modified", "time"),
        ("user_visible_url", "Address shown to the user", "url"),
        ("opened_from_link", "opened_from_link (as stored)", "raw"),
        ("private_browsing", "private_browsing (as stored)", "raw"),
        ("tab_uuid", "Tab ID", "mono"),
    ],
}


def _find(backup, basename: str) -> list:
    """Every `basename` under Library/Safari/ (profiles included) in the Safari domains, main file first."""
    hits = [bf for bf in backup.search(basename=basename)
            if bf.domain in SAFARI_DOMAINS and bf.relative_path.startswith("Library/Safari/")]
    return sorted(hits, key=lambda bf: (len(bf.relative_path), bf.domain, bf.relative_path))


def _profile(bf) -> str:
    parts = bf.relative_path.split("/")
    return parts[-2] if len(parts) >= 3 and parts[-3] == "Profiles" else "Default"


def _missing(backup, sink, aid, label, note):
    # Apple lists website history among the data only encrypted backups hold; bookmarks and tabs are not
    if backup.encrypted or aid != "safari_history":
        sink.artifact(aid, label, "missing", 0, note)
    else:
        sink.artifact(aid, label, "needs_encrypted", 0, "Apple only includes Safari history in encrypted backups.")


def parse(backup, sink) -> None:
    _history(backup, sink)
    _bookmarks(backup, sink)
    _tabs(backup, sink)


# ------------------------------------------------------------------ history
def _history(backup, sink):
    files = _find(backup, "History.db")
    if not files:
        _missing(backup, sink, "safari_history", "Safari history", "History.db is not in this backup.")
        return
    n = 0
    notes = []
    for bf in files:
        path = backup.extract_sqlite(bf)
        src = sink.source("safari_history", bf, path)
        con = open_sqlite_working(path)
        try:
            if not (has_table(con, "history_visits") and has_table(con, "history_items")):
                notes.append(f"{bf.relative_path} has no history tables.")
                continue
            vc = table_columns(con, "history_visits")
            ic = table_columns(con, "history_items")
            # visit ids are numbered per database, so redirects are resolved per file
            urls = {r[0]: r[1] for r in con.execute(
                "SELECT v.id, i.url FROM history_visits v LEFT JOIN history_items i ON i.id = v.history_item")}
            sel = select_list(vc, ("id", "visit_time", "title", "load_successful", "redirect_source",
                                   "redirect_destination", "origin"), "v") + ", " + \
                select_list(ic, ("url", "visit_count"), "i")
            for r in con.execute(f"SELECT {sel} FROM history_visits v LEFT JOIN history_items i "
                                 f"ON i.id = v.history_item ORDER BY v.visit_time, v.id"):
                row = dict(r)
                data = {"visit_count": row["visit_count"],
                        "redirect_source": urls.get(row["redirect_source"]),
                        "redirect_destination": urls.get(row["redirect_destination"]),
                        "load_successful": row["load_successful"], "origin": row["origin"],
                        "profile": _profile(bf), "visit_time": row["visit_time"], "raw": raw_row(r)}
                sink.item("safari_history", cocoa_or_unix(row["visit_time"]), "Visited", row["title"], None,
                          row["url"], (), data, None, src, "history_visits", row["id"])
                n += 1
        finally:
            con.close()
    sink.artifact("safari_history", "Safari history", "parsed", n, " ".join(notes))


# ---------------------------------------------------------------- bookmarks
def _bookmarks(backup, sink):
    files = [bf for bf in _find(backup, "Bookmarks.db") if "/Profiles/" not in bf.relative_path]
    if not files:
        _missing(backup, sink, "safari_bookmarks", "Safari bookmarks", "Bookmarks.db is not in this backup.")
        return
    bf = files[0]
    path = backup.extract_sqlite(bf)
    src = sink.source("safari_bookmarks", bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "bookmarks"):
            sink.artifact("safari_bookmarks", "Safari bookmarks", "error", 0, "Bookmarks.db has no bookmarks table.")
            return
        cols = table_columns(con, "bookmarks")
        rows = [dict(r) for r in con.execute(
            f"SELECT {select_list(cols, ('id', 'parent', 'type', 'title', 'url', 'hidden', 'last_modified', 'order_index'))} "
            f"FROM bookmarks ORDER BY parent, order_index, id")]
        by_id = {r["id"]: r for r in rows}
        raw = {r["id"]: r for r in (dict(x) for x in con.execute("SELECT * FROM bookmarks"))}
        for r in rows:
            if not (r["url"] or "").strip():
                continue  # folders and the root rows carry no address
            data = {"folder": _folder_path(r, by_id), "hidden": r["hidden"], "type": r["type"],
                    "raw": {k: raw_value(v) for k, v in raw.get(r["id"], {}).items()}}
            sink.item("safari_bookmark", cocoa_or_unix(r["last_modified"]),
                      "Bookmark changed" if r["last_modified"] else None, r["title"], None, r["url"], (), data,
                      None, src, "bookmarks", r["id"])
            n += 1
    finally:
        con.close()
    sink.artifact("safari_bookmarks", "Safari bookmarks", "parsed", n, "")


def _folder_path(row, by_id) -> str:
    """Titles of the parent rows, as stored, from the top down (e.g. "BookmarksBar / Work")."""
    out, seen, p = [], set(), row.get("parent")
    while p in by_id and p not in seen and len(out) < 30:
        seen.add(p)
        t = by_id[p].get("title")
        if t:
            out.append(t)
        p = by_id[p].get("parent")
    return " / ".join(reversed(out))


# --------------------------------------------------------------------- tabs
def _plist(blob):
    """A plain or NSKeyedArchiver plist blob as Python objects; None when it is neither."""
    if not blob:
        return None
    b = bytes(blob)
    try:
        if b"NSKeyedArchiver" in b:
            return nska.unarchive(b)
        return plistlib.loads(b)
    except Exception:
        return None


def _merge(obj) -> dict:
    """CloudKit system fields decode as a dict or as a list of one-key dicts (iLEAPP safariTabs.py)."""
    if isinstance(obj, dict):
        return obj
    out = {}
    for e in obj if isinstance(obj, list) else []:
        if isinstance(e, dict):
            out.update(e)
    return out


def _tabs(backup, sink):
    stores = [(bf, "BrowserState.db") for bf in _find(backup, "BrowserState.db")] + \
             [(bf, "SafariTabs.db") for bf in _find(backup, "SafariTabs.db")] + \
             [(bf, "CloudTabs.db") for bf in _find(backup, "CloudTabs.db")]
    stores = [(bf, k) for bf, k in stores if "/Profiles/" not in bf.relative_path]
    if not stores:
        _missing(backup, sink, "safari_tabs", "Safari tabs", "No Safari tab database is in this backup.")
        return
    n = 0
    for bf, kind in stores:
        path = backup.extract_sqlite(bf)
        src = sink.source("safari_tabs", bf, path)
        con = open_sqlite_working(path)
        try:
            n += {"BrowserState.db": _browser_state, "SafariTabs.db": _safari_tabs,
                  "CloudTabs.db": _cloud_tabs}[kind](con, sink, src, kind)
        finally:
            con.close()
    sink.artifact("safari_tabs", "Safari tabs", "parsed", n, "")


def _browser_state(con, sink, src, store) -> int:
    if not has_table(con, "tabs"):
        return 0
    cols = table_columns(con, "tabs")
    n = 0
    for r in con.execute(f"SELECT {select_list(cols, ('id', 'uuid', 'title', 'url', 'user_visible_url', 'last_viewed_time', 'opened_from_link', 'private_browsing'))} FROM tabs"):
        row = dict(r)
        ts = cocoa_or_unix(row["last_viewed_time"])
        data = {"store": store, "last_viewed": ts, "user_visible_url": row["user_visible_url"],
                "opened_from_link": row["opened_from_link"], "private_browsing": row["private_browsing"],
                "tab_uuid": row["uuid"], "raw": raw_row(r)}
        sink.item("safari_tab", ts, "Tab last viewed", row["title"], None, row["url"],
                  ("private",) if row["private_browsing"] == 1 else (), data, None, src, "tabs", row["id"])
        n += 1
    return n


def _safari_tabs(con, sink, src, store) -> int:
    """SafariTabs.db keeps tabs as rows of its bookmarks table; per-tab times are in two plist blobs."""
    if not has_table(con, "bookmarks"):
        return 0
    cols = table_columns(con, "bookmarks")
    want = ("id", "parent", "title", "url", "deleted", "last_modified", "date_closed", "external_uuid",
            "extra_attributes", "local_attributes", "order_index")
    rows = [dict(r) for r in con.execute(f"SELECT {select_list(cols, want)} FROM bookmarks ORDER BY order_index, id")]
    titles = {r["id"]: r["title"] for r in rows}
    n = 0
    for row in rows:
        if not (row["url"] or "").strip() or row["deleted"]:
            continue
        extra = _plist(row["extra_attributes"])
        local = _plist(row["local_attributes"])
        extra = extra if isinstance(extra, dict) else {}
        local = local if isinstance(local, dict) else {}
        viewed, visit = to_unix(extra.get("DateLastViewed")), to_unix(local.get("LastVisitTime"))
        closed, modified = cocoa_or_unix(row["date_closed"]), cocoa_or_unix(row["last_modified"])
        ts, label = next(((t, l) for t, l in ((viewed, "Tab last viewed"), (visit, "Tab last visited"),
                                              (modified, "Tab changed")) if t), (None, None))
        data = {"store": store, "group": titles.get(row["parent"]) or (str(row["parent"]) if row["parent"] is not None else None),
                "last_viewed": viewed, "last_visit": visit, "closed": closed, "modified": modified,
                "opened_from_link": local.get("OpenedFromLink"), "tab_uuid": row["external_uuid"],
                "raw": {k: raw_value(v) for k, v in row.items()}}
        sink.item("safari_tab", ts, label, row["title"], None, row["url"], ("closed",) if closed else (), data,
                  None, src, "bookmarks", row["id"])
        n += 1
    return n


def _cloud_tabs(con, sink, src, store) -> int:
    """Tabs other devices on the same iCloud account had open (CloudTabs.db)."""
    if not has_table(con, "cloud_tabs"):
        return 0
    cols = table_columns(con, "cloud_tabs")
    devices = {}
    if has_table(con, "cloud_tab_devices") and {"device_uuid", "device_name"} <= table_columns(con, "cloud_tab_devices"):
        devices = {r[0]: r[1] for r in con.execute("SELECT device_uuid, device_name FROM cloud_tab_devices")}
    n = 0
    for r in con.execute(f"SELECT rowid AS _rowid, {select_list(cols, ('tab_uuid', 'device_uuid', 'title', 'url', 'system_fields'))} FROM cloud_tabs"):
        row = dict(r)
        sf = _merge(_plist(row["system_fields"]))
        created, modified = to_unix(sf.get("RecordCtime")), to_unix(sf.get("RecordMtime"))
        data = {"store": store, "device": devices.get(row["device_uuid"]) or row["device_uuid"],
                "created": created, "modified": modified, "tab_uuid": row["tab_uuid"],
                "raw": {k: raw_value(v) for k, v in row.items() if k != "_rowid"}}
        sink.item("safari_tab", modified or created, "iCloud tab updated" if modified else ("iCloud tab created" if created else None),
                  row["title"], None, row["url"], ("icloud",), data, None, src, "cloud_tabs", row["_rowid"])
        n += 1
    return n
