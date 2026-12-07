"""Case folder, audit log, case index (case.db) and the ingest pipeline."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, knowledge
from .backup.reader import Backup, FLAG_FILE
from .parsers import calls, contacts, messages, whatsapp
from .parsers import accounts, calendar, notes, photos, reminders, safari, voicemail, wifi
from .parsers import device, health, maps, people, voicememos
from .parsers.common import norm_identifier
from .util import DISK_RESERVE, free_space, hash_file, long_path, now_iso, open_sqlite_ro, safe_component

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sources (id INTEGER PRIMARY KEY, artifact TEXT, file_id TEXT, domain TEXT, path TEXT,
    size INTEGER, working_sha256 TEXT);
CREATE TABLE IF NOT EXISTS artifacts (id TEXT PRIMARY KEY, label TEXT, status TEXT, records INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, app TEXT, key TEXT, title TEXT, ident TEXT,
    is_group INTEGER, participants TEXT, first_ts REAL, last_ts REAL, msg_count INTEGER DEFAULT 0,
    media_count INTEGER DEFAULT 0, flagged_count INTEGER DEFAULT 0, source_id INTEGER, extra TEXT,
    preview TEXT, preview_out INTEGER, UNIQUE(app, key));
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, conv_id INTEGER, app TEXT, ts REAL, direction TEXT,
    sender TEXT, sender_name TEXT, body TEXT, kind TEXT, status TEXT, attachments TEXT, extra TEXT,
    flags TEXT, read_ts REAL, delivered_ts REAL, source_id INTEGER, src_table TEXT, src_rowid INTEGER);
CREATE INDEX IF NOT EXISTS messages_conv_ts ON messages(conv_id, ts, id);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);
CREATE INDEX IF NOT EXISTS messages_src ON messages(src_table, src_rowid);
CREATE INDEX IF NOT EXISTS messages_sender ON messages(sender);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(body, sender_name, content='messages',
    content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, ts REAL, app TEXT, address TEXT, name TEXT,
    direction TEXT, answered INTEGER, duration REAL, call_type TEXT, location TEXT, source_id INTEGER,
    src_table TEXT, src_rowid INTEGER);
CREATE INDEX IF NOT EXISTS calls_ts ON calls(ts);
CREATE INDEX IF NOT EXISTS calls_address ON calls(address);
CREATE TABLE IF NOT EXISTS contacts (id INTEGER PRIMARY KEY, name TEXT, org TEXT, phones TEXT, emails TEXT,
    created REAL, modified REAL, note TEXT, source_id INTEGER, src_rowid INTEGER);
CREATE TABLE IF NOT EXISTS identities (norm TEXT PRIMARY KEY, contact_id INTEGER, name TEXT);
CREATE TABLE IF NOT EXISTS files (file_id TEXT PRIMARY KEY, domain TEXT, path TEXT, name TEXT, parent TEXT,
    flags INTEGER, size INTEGER, mtime REAL, btime REAL, ctime REAL, prot INTEGER);
CREATE INDEX IF NOT EXISTS files_dom_parent ON files(domain, parent);
CREATE TABLE IF NOT EXISTS apps (bundle_id TEXT PRIMARY KEY, name TEXT, version TEXT, category TEXT,
    expected TEXT, verdict TEXT, files INTEGER, bytes INTEGER, user_files INTEGER, parsed INTEGER,
    note TEXT, alt TEXT, domains TEXT);
CREATE TABLE IF NOT EXISTS system_artifacts (id TEXT PRIMARY KEY, label TEXT, status TEXT, files INTEGER,
    bytes INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS bookmarks (id INTEGER PRIMARY KEY, kind TEXT, ref INTEGER, note TEXT, created TEXT,
    UNIQUE(kind, ref));
CREATE TABLE IF NOT EXISTS evidence_hashes (path TEXT PRIMARY KEY, size INTEGER, md5 TEXT, sha256 TEXT);
-- Records of the other iOS artifacts (Safari, Notes, Photos, Calendar, ...): one row each, the kind-specific
-- values in `data` (JSON), labelled by the FIELDS of the parser that wrote them.
CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY, kind TEXT, ts REAL, ts_label TEXT, title TEXT, body TEXT,
    url TEXT, flags TEXT, data TEXT, file_id TEXT, source_id INTEGER, src_table TEXT, src_rowid INTEGER);
CREATE INDEX IF NOT EXISTS items_kind_ts ON items(kind, ts);
CREATE INDEX IF NOT EXISTS items_ts ON items(ts);
CREATE VIRTUAL TABLE IF NOT EXISTS items_fts USING fts5(title, body, url, content='items', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2');
"""


# Indexes added after cases were first made; ensure_indexes adds them to older cases when they are opened.
LATER_INDEXES = """
CREATE INDEX IF NOT EXISTS messages_src ON messages(src_table, src_rowid);
CREATE INDEX IF NOT EXISTS messages_sender ON messages(sender);
CREATE INDEX IF NOT EXISTS calls_address ON calls(address);
"""


def ensure_indexes(case: "Case") -> None:
    """Add LATER_INDEXES to an older case.db (case.db is Orchard's index, not evidence)."""
    if not case.db_path.exists():
        return
    con = case.connect()
    try:
        have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
        if {"messages", "calls"} <= have and not {"messages_src", "messages_sender", "calls_address"} <= have:
            con.executescript(LATER_INDEXES)
    finally:
        con.close()


def migrate(con: sqlite3.Connection) -> None:
    """Add columns introduced after a case was created, so older cases keep opening."""
    have = {r[1] for r in con.execute("PRAGMA table_info(conversations)")}
    for col, typ in (("preview", "TEXT"), ("preview_out", "INTEGER")):
        if col not in have:
            con.execute(f"ALTER TABLE conversations ADD COLUMN {col} {typ}")


def slugify(s: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", s.strip()).strip("-")
    return s[:80] or "case"


# ------------------------------------------------------------------- audit
class AuditLog:
    """Append-only JSON-lines log; each entry carries the hash of the previous one."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._tail = None    # (file size, mtime_ns, (seq, hash)) after our last read or write
        self._checked = None  # (file size, mtime_ns, verify() result)

    def _stamp(self):
        try:
            st = self.path.stat()
            return st.st_size, st.st_mtime_ns
        except OSError:
            return None

    def _last(self):
        # reading the whole log for every entry grows slow on long cases; reuse the last entry we wrote
        # unless the file changed in between (another Orchard window, an editor)
        stamp = self._stamp()
        if self._tail and stamp and self._tail[:2] == stamp:
            return self._tail[2]
        if not self.path.exists():
            return 0, "0" * 64
        last = None
        with open(self.path, "rb") as f:
            for line in f:
                if line.strip():
                    last = line
        if not last:
            return 0, "0" * 64
        e = json.loads(last)
        return e["seq"], e["hash"]

    @staticmethod
    def _digest(entry: dict) -> str:
        body = {k: v for k, v in entry.items() if k != "hash"}
        return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def append(self, action: str, details: dict | None = None, actor: str = "orchard") -> dict:
        with self._lock:
            seq, prev = self._last()
            entry = {"seq": seq + 1, "ts": now_iso(), "actor": actor, "action": action,
                     "details": details or {}, "prev": prev, "tool": f"Orchard {__version__}"}
            entry["hash"] = self._digest(entry)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            stamp = self._stamp()
            self._tail = stamp + ((entry["seq"], entry["hash"]),) if stamp else None
            return entry

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        with open(self.path, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def verify(self) -> dict:
        stamp = self._stamp()
        if self._checked and stamp and self._checked[:2] == stamp:
            return dict(self._checked[2])
        res = self._verify()
        if stamp and stamp == self._stamp():
            self._checked = stamp + (res,)
        return dict(res)

    def _verify(self) -> dict:
        prev = "0" * 64
        n = 0
        for e in self.entries():
            n += 1
            if e.get("prev") != prev or self._digest(e) != e.get("hash"):
                return {"ok": False, "entries": n, "broken_at": e.get("seq")}
            prev = e["hash"]
        return {"ok": True, "entries": n, "head": prev}


# -------------------------------------------------------------------- case
class Case:
    def __init__(self, folder: Path | str):
        self.folder = Path(folder)
        self.audit = AuditLog(self.folder / "audit.log")
        self.db_path = self.folder / "case.db"
        self.meta_path = self.folder / "case.json"
        self.working = self.folder / "working"

    @classmethod
    def create(cls, root: Path | str, info: dict) -> "Case":
        root = Path(root)
        name = slugify(info.get("case_number") or "case") + "_" + time.strftime("%Y%m%d-%H%M%S")
        c = cls(root / name)
        c.folder.mkdir(parents=True, exist_ok=False)
        c.working.mkdir()
        (c.folder / "reports").mkdir()
        meta = {"case_number": info.get("case_number"), "exhibit": info.get("exhibit"),
                "examiner": info.get("examiner"), "notes": info.get("notes"), "created": now_iso(),
                "tool": f"Orchard {__version__}", "evidence": None}
        c.save_meta(meta)
        c.audit.append("case.created", {k: meta[k] for k in ("case_number", "exhibit", "examiner")},
                       actor=info.get("examiner") or "examiner")
        return c

    def load_meta(self) -> dict:
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

    def save_meta(self, meta: dict) -> None:
        tmp = self.meta_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.meta_path)

    def connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, check_same_thread=False, timeout=30)
        con.row_factory = sqlite3.Row
        return con

    # ---------------------------------------------------------- evidence
    def hash_evidence(self, root: Path, progress=None, workers=None, known: dict | None = None) -> dict:
        """Hash every file of the evidence folder (MD5 + SHA-256), in parallel.

        `known` maps relative paths to (size, md5, sha256) computed while the file was
        being written (AFC copies); those are reused instead of reading the file again.
        """
        root = Path(root)
        known = known or {}
        workers = workers or min(16, (os.cpu_count() or 4) * 2)
        base = long_path(root)
        items = []
        for dirpath, _dirs, fnames in os.walk(base):
            for fn in fnames:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, base).replace(os.sep, "/")
                try:
                    items.append((full, rel, os.path.getsize(full)))
                except OSError:
                    continue
        items.sort(key=lambda x: x[1])
        total = sum(i[2] for i in items) or 1
        done = 0
        reused = 0
        lock = threading.Lock()

        def work(item):
            nonlocal done, reused
            full, rel, size = item
            k = known.get(rel)
            if k and k[0] == size:
                row = (rel, size, k[1], k[2])
                with lock:
                    reused += 1
            else:
                h = hash_file(full)
                row = (rel, h["size"], h["md5"], h["sha256"])
            with lock:
                done += size
                if progress:
                    progress(done / total, f"Hashing evidence {done * 100 // total}%")
            return row

        with ThreadPoolExecutor(max_workers=workers) as ex:
            rows = list(ex.map(work, items))
        csv_path = self.folder / "evidence_hashes.csv"
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["path", "size", "md5", "sha256"])
            w.writerows(rows)
        digest = hash_file(csv_path)["sha256"]
        con = self.connect()
        with con:
            con.execute("DELETE FROM evidence_hashes")
            con.executemany("INSERT INTO evidence_hashes VALUES (?,?,?,?)", rows)
            con.execute("INSERT OR REPLACE INTO meta VALUES ('evidence_digest', ?)", (digest,))
            con.execute("INSERT OR REPLACE INTO meta VALUES ('evidence_files', ?)", (str(len(rows)),))
            con.execute("INSERT OR REPLACE INTO meta VALUES ('evidence_bytes', ?)", (str(sum(r[1] for r in rows)),))
            con.execute("INSERT OR REPLACE INTO meta VALUES ('evidence_hashed_at', ?)", (now_iso(),))
        con.close()
        # well-known top-level files get their own audit lines
        key = {r[0]: r[3] for r in rows if r[0] in ("Manifest.db", "Manifest.plist", "Info.plist", "Status.plist")}
        self.audit.append("evidence.hashed", {"root": str(root), "files": len(rows),
                                              "bytes": sum(r[1] for r in rows), "manifest_sha256": digest,
                                              "key_files_sha256": key})
        return {"files": len(rows), "digest": digest, "reused": reused}


# ------------------------------------------------------------ query copies
# A working copy keeps the indexes the app wrote, which are made for the phone, not for an examiner reading a
# 50,000-message chat page by page. A *query copy* is the same database (SQLite backup of the working copy,
# every table and row unchanged) plus these indexes, kept in CASE/cache/query/. The working copy itself is
# never changed, so its recorded SHA-256 (sources.working_sha256) stays valid.
WA_QUERY_INDEXES = {
    "ZWAMESSAGE": [("ZCHATSESSION", "ZMESSAGEDATE", "Z_PK"), ("ZSTANZAID",), ("ZMESSAGEDATE",), ("ZMESSAGETYPE",),
                   ("ZGROUPMEMBER",), ("ZMEDIAITEM",)],
    "ZWAMEDIAITEM": [("ZMESSAGE",)],
    "ZWAMESSAGEDATAITEM": [("ZMESSAGE",)],
    "ZWAGROUPMEMBER": [("ZCHATSESSION",), ("ZMEMBERJID",)],
}
QUERY_COPY_VERSION = 1
_QC_LOCK = threading.Lock()
_QC_BUSY: set = set()


def _qc_paths(case: "Case", working: Path):
    base = case.folder / "cache" / "query" / f"{working.parent.name}-{working.name}"
    return base, base.with_name(base.name + ".json")


def _qc_stamp(working: Path, indexes: dict) -> dict:
    st = working.stat()
    wal = working.with_name(working.name + "-wal")
    w = wal.stat() if wal.exists() else None
    return {"version": QUERY_COPY_VERSION, "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "wal": [w.st_size, w.st_mtime_ns] if w else None,
            "indexes": {t: [list(c) for c in cols] for t, cols in sorted(indexes.items())}}


def query_copy(case: "Case", working: Path, indexes: dict, build: bool = True) -> Path | None:
    """The query copy of `working` when it is ready and matches the working copy; otherwise None, and
    (with build=True) it is made in the background so later requests use it."""
    working = Path(working)
    try:
        path, info = _qc_paths(case, working)
        if path.exists() and json.loads(info.read_text(encoding="utf-8")) == _qc_stamp(working, indexes):
            return path
    except (OSError, ValueError):
        pass
    if build:
        with _QC_LOCK:
            if str(working) in _QC_BUSY:
                return None
            _QC_BUSY.add(str(working))

        def run():
            try:
                build_query_copy(case, working, indexes)
            except Exception:  # the working copy is used instead; nothing is lost
                pass
            finally:
                with _QC_LOCK:
                    _QC_BUSY.discard(str(working))
        threading.Thread(target=run, daemon=True, name="query-copy").start()
    return None


def build_query_copy(case: "Case", working: Path, indexes: dict) -> Path | None:
    working = Path(working)
    if not working.exists():
        return None
    path, info = _qc_paths(case, working)
    size = working.stat().st_size
    if free_space(case.folder) < size * 2 + DISK_RESERVE:
        return None  # not worth filling the evidence drive: the (slower) working copy still works
    t0 = time.time()
    stamp = _qc_stamp(working, indexes)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    for p in (tmp, tmp.with_name(tmp.name + "-journal")):
        if p.exists():
            p.unlink()
    src = sqlite3.connect(working.resolve().as_uri() + "?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
        src.close()
        dst.execute("PRAGMA journal_mode=DELETE")
        made = []
        for table, wanted in indexes.items():
            have_cols = {r[1] for r in dst.execute(f'PRAGMA table_info("{table}")')}
            if not have_cols:
                continue
            existing = []
            for ix in dst.execute(f'PRAGMA index_list("{table}")').fetchall():
                existing.append(tuple(r[2] for r in dst.execute(f'PRAGMA index_info("{ix[1]}")')))
            for cols in wanted:
                if not set(cols) <= have_cols or any(e[:len(cols)] == tuple(cols) for e in existing):
                    continue
                name = "orchard_" + "_".join((table,) + tuple(cols)).lower()
                dst.execute(f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" ({", ".join(cols)})')
                made.append(f"{table}({', '.join(cols)})")
        dst.execute("PRAGMA analysis_limit=1000")
        dst.execute("ANALYZE")
        dst.commit()
    finally:
        dst.close()
        try:
            src.close()
        except Exception:
            pass
    if _qc_stamp(working, indexes) != stamp:  # the working copy changed meanwhile (re-index): start again later
        tmp.unlink()
        return None
    try:
        info.unlink()
    except OSError:
        pass
    try:
        os.replace(tmp, path)
    except OSError:  # Windows: an older copy is still open by a reader; try again on a later request
        tmp.unlink()
        return None
    info.write_text(json.dumps(stamp), encoding="utf-8")
    case.audit.append("index.query_copy_built", {
        "working_copy": str(working.relative_to(case.folder)) if case.folder in working.parents else str(working),
        "query_copy": str(path.relative_to(case.folder)), "bytes": path.stat().st_size, "indexes_added": made,
        "seconds": round(time.time() - t0, 2)})
    return path


def open_query_db(case: "Case", working: Path, indexes: dict):
    """A read-only connection to the query copy of `working`, or None while there is none."""
    p = query_copy(case, working, indexes)
    if p is None:
        return None
    con = open_sqlite_ro(p)
    con.execute("PRAGMA mmap_size=1073741824")
    con.execute("PRAGMA cache_size=-32768")
    return con


# ------------------------------------------------------------------ writer
class CaseWriter:
    """Receives parser output and writes it to case.db."""

    def __init__(self, con: sqlite3.Connection, backup: Backup):
        self.con = con
        self.backup = backup
        self.names: dict[str, str] = {}
        self._msgs = []
        self._calls = []
        self._items = []

    def resolve(self, ident) -> str | None:
        n = norm_identifier(ident)
        return self.names.get(n) if n else None

    def source(self, artifact, bf, working_path) -> int:
        h = hash_file(working_path, algos=("sha256",))
        return self.con.execute(
            "INSERT INTO sources (artifact, file_id, domain, path, size, working_sha256) VALUES (?,?,?,?,?,?)",
            (artifact, bf.file_id, bf.domain, bf.relative_path, bf.size, h["sha256"])).lastrowid

    def artifact(self, aid, label, status, records=0, note=""):
        self.con.execute("INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?,?)", (aid, label, status, records, note))

    def conversation(self, app, key, title, ident, is_group, participants, source_id, extra=None) -> int:
        if not title:
            title = self.resolve(ident) if not is_group else None
        if not title and is_group:
            names = [self.resolve(p) or p for p in participants[:4] if p]
            title = ", ".join(names) or "Group"
        title = title or ident or "Unknown"
        cur = self.con.execute(
            "INSERT OR IGNORE INTO conversations (app, key, title, ident, is_group, participants, source_id, extra) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (app, key, title, ident, 1 if is_group else 0, json.dumps(participants), source_id,
             json.dumps(extra or {})))
        if cur.lastrowid and cur.rowcount:
            return cur.lastrowid
        return self.con.execute("SELECT id FROM conversations WHERE app=? AND key=?", (app, key)).fetchone()[0]

    def message(self, conv_id, app, ts, direction, sender, body, kind, status, attachments, extra, source_id,
                src_table, src_rowid, flags=(), sender_name=None, read_ts=None, delivered_ts=None):
        if direction == "out":
            sender_name = "Device owner"
        elif not sender_name:
            sender_name = self.resolve(sender) or sender
        else:
            sender_name = self.resolve(sender) or sender_name
        self._msgs.append((conv_id, app, ts, direction, sender, sender_name, body, kind, status,
                           json.dumps(attachments or []), json.dumps(extra or {}), ",".join(flags) or None,
                           read_ts, delivered_ts, source_id, src_table, src_rowid))
        if len(self._msgs) >= 5000:
            self.flush()

    def call(self, ts, app, address, name, direction, answered, duration, call_type, location, source_id,
             src_table, src_rowid):
        name = self.resolve(address) or name
        self._calls.append((ts, app, address, name, direction, 1 if answered else 0, duration, call_type,
                            location, source_id, src_table, src_rowid))

    def contact(self, name, org, phones, emails, created, modified, note, source_id, src_rowid):
        cid = self.con.execute(
            "INSERT INTO contacts (name, org, phones, emails, created, modified, note, source_id, src_rowid) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (name, org, json.dumps(phones), json.dumps(emails), created, modified, note, source_id,
             src_rowid)).lastrowid
        for item in list(phones) + list(emails):
            n = norm_identifier(item.get("value"))
            if n and n not in self.names:
                self.names[n] = name
                self.con.execute("INSERT OR IGNORE INTO identities VALUES (?,?,?)", (n, cid, name))

    def item(self, kind, ts, ts_label, title, body, url, flags, data, file_id, source_id, src_table, src_rowid):
        """One record of an artifact other than messages, calls and contacts (see `items` in SCHEMA)."""
        self._items.append((kind, ts, ts_label, title, body, url, ",".join(f for f in flags if f) or None,
                            json.dumps(data or {}, ensure_ascii=False, default=str), file_id, source_id,
                            src_table, src_rowid))
        if len(self._items) >= 5000:
            self.flush()

    def flush(self):
        if self._items:
            self.con.executemany(
                "INSERT INTO items (kind, ts, ts_label, title, body, url, flags, data, file_id, source_id, src_table, "
                "src_rowid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", self._items)
            self._items = []
        if self._msgs:
            self.con.executemany(
                "INSERT INTO messages (conv_id, app, ts, direction, sender, sender_name, body, kind, status, "
                "attachments, extra, flags, read_ts, delivered_ts, source_id, src_table, src_rowid) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", self._msgs)
            self._msgs = []
        if self._calls:
            self.con.executemany(
                "INSERT INTO calls (ts, app, address, name, direction, answered, duration, call_type, location, "
                "source_id, src_table, src_rowid) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", self._calls)
            self._calls = []

    def finalize(self):
        self.flush()
        self.con.execute("""
            UPDATE conversations SET
              msg_count = (SELECT COUNT(*) FROM messages m WHERE m.conv_id = conversations.id),
              first_ts  = (SELECT MIN(ts) FROM messages m WHERE m.conv_id = conversations.id),
              last_ts   = (SELECT MAX(ts) FROM messages m WHERE m.conv_id = conversations.id),
              media_count = (SELECT COUNT(*) FROM messages m WHERE m.conv_id = conversations.id
                             AND m.attachments != '[]'),
              flagged_count = (SELECT COUNT(*) FROM messages m WHERE m.conv_id = conversations.id
                             AND m.flags IS NOT NULL),
              preview = (SELECT COALESCE(m.body, '[' || m.kind || ']') FROM messages m
                         WHERE m.conv_id = conversations.id ORDER BY m.ts DESC, m.id DESC LIMIT 1),
              preview_out = (SELECT m.direction = 'out' FROM messages m
                         WHERE m.conv_id = conversations.id ORDER BY m.ts DESC, m.id DESC LIMIT 1)
        """)
        self.con.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
        self.con.execute("INSERT INTO items_fts(items_fts) VALUES('rebuild')")


# ------------------------------------------------------------------ ingest
def _bundle_for_domain(domain: str, bundles: list[str]) -> str | None:
    if domain.startswith("AppDomain-"):
        return domain[len("AppDomain-"):]
    if domain.startswith(("AppDomainGroup-", "AppDomainPlugin-")):
        rest = domain.split("-", 1)[1]
        best = None
        for b in bundles:
            if b in rest and (best is None or len(b) > len(best)):
                best = b
        return best
    return None


def _coverage(con, backup: Backup, writer: CaseWriter):
    installed = backup.installed_apps()
    bundles = sorted(installed)
    stats: dict[str, dict] = {b: {"files": 0, "bytes": 0, "user_files": 0, "domains": set()} for b in bundles}
    sysstats: dict[str, dict] = {}
    for r in con.execute("SELECT domain, path, size FROM files WHERE flags = ?", (FLAG_FILE,)):
        b = _bundle_for_domain(r["domain"], bundles)
        if b is None:
            s = sysstats.setdefault(r["domain"], {"files": 0, "bytes": 0})
            s["files"] += 1
            s["bytes"] += r["size"] or 0
            continue
        s = stats.setdefault(b, {"files": 0, "bytes": 0, "user_files": 0, "domains": set()})
        s["files"] += 1
        s["bytes"] += r["size"] or 0
        s["domains"].add(r["domain"])
        if not (r["path"] or "").startswith(knowledge.NON_USER_PREFIXES):
            s["user_files"] += 1
    parsed_apps = {"net.whatsapp.WhatsApp", "net.whatsapp.WhatsAppSMB"}
    for b, s in stats.items():
        k = knowledge.app_info(b)
        if s["user_files"] > 0:
            verdict = "present"
        elif s["files"] > 0:
            verdict = "settings_only"
        else:
            verdict = "none"
        note = k["note"]
        if verdict != "present" and k["backup"] == "excluded":
            verdict = "excluded"
        elif verdict == "none" and not note:
            note = "Nothing from this app is in the backup."
        elif verdict == "settings_only" and not note:
            note = "Only settings or caches were backed up; no user content."
        con.execute("INSERT OR REPLACE INTO apps VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (b, k["name"], (installed.get(b) or {}).get("version"), k["category"], k["backup"], verdict,
                     s["files"], s["bytes"], s["user_files"], 1 if b in parsed_apps and verdict == "present" else 0,
                     note, k["alt"], json.dumps(sorted(s["domains"]))))
    for a in knowledge.SYSTEM_ARTIFACTS:
        if a["path"]:
            f = con.execute("SELECT size FROM files WHERE domain=? AND path=?", (a["domain"], a["path"])).fetchone()
            present = f is not None
            files, size = (1, f["size"]) if f else (0, 0)
        else:
            s = sysstats.get(a["domain"], {"files": 0, "bytes": 0})
            present = s["files"] > 0
            files, size = s["files"], s["bytes"]
        if present:
            status, note = "present", ""
        elif a["needs"] == "encrypted" and not backup.encrypted:
            status, note = "needs_encrypted", "Only included in encrypted backups. Re-acquire with a backup password."
        else:
            status, note = "missing", "Not in this backup."
        if a["id"] == "photos" and not present:
            note = "No camera roll in the backup. iCloud Photos may be on; check Photos settings on the device."
        con.execute("INSERT OR REPLACE INTO system_artifacts VALUES (?,?,?,?,?,?)",
                    (a["id"], a["label"], status, files, size, note))


def ingest(case: Case, backup: Backup, progress=None) -> dict:
    """Build case.db from an unlocked backup. Safe to re-run (rebuilds the index)."""
    def step(frac, msg):
        if progress:
            progress(frac, msg)

    t0 = time.time()
    con = case.connect()
    con.executescript(SCHEMA)
    migrate(con)
    w = CaseWriter(con, backup)
    with con:
        # rebuild parsed data; keep evidence hashes, bookmarks and evidence metadata
        for t in ("sources", "artifacts", "conversations", "messages", "calls", "contacts", "identities", "files",
                  "apps", "system_artifacts", "items"):
            con.execute(f"DELETE FROM {t}")
        con.execute("DELETE FROM meta WHERE key LIKE 'device.%'")
        step(0.05, "Reading the backup manifest")
        dev = backup.device_summary()
        for k, v in dev.items():
            con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", ("device." + k, json.dumps(v)))
        con.execute("INSERT OR REPLACE INTO meta VALUES ('backup_root', ?)", (str(backup.root),))
        rows = []
        entries = list(backup.iter_files())
        step(0.08, f"Decoding {len(entries):,} backup records")
        from .backup.reader import decode_all
        for bf, m in zip(entries, decode_all([bf._raw for bf in entries])):
            bf._meta, bf._raw = m, None
        for bf in entries:
            rp = bf.relative_path
            parent, _, name = rp.rpartition("/")
            rows.append((bf.file_id, bf.domain, rp, name or rp, parent, bf.flags, bf.size, bf.mtime, bf.btime,
                         bf.ctime, bf.protection_class))
        con.executemany("INSERT OR REPLACE INTO files VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
        step(0.2, f"Indexed {len(rows):,} backup entries")
        for frac, label, mod in ((0.3, "Contacts", contacts), (0.45, "Messages", messages),
                                 (0.65, "WhatsApp", whatsapp), (0.8, "Call history", calls),
                                 (0.82, "Safari", safari), (0.83, "Notes", notes), (0.84, "Photos", photos),
                                 (0.85, "Calendar", calendar), (0.86, "Reminders", reminders),
                                 (0.865, "Voicemail", voicemail), (0.87, "Wi-Fi networks", wifi),
                                 (0.875, "Accounts", accounts), (0.876, "Device records", device),
                                 (0.877, "Interactions and recents", people), (0.878, "Voice memos", voicememos),
                                 (0.879, "Maps history", maps), (0.88, "Health", health)):
            step(frac, f"Parsing {label.lower()}")
            try:
                mod.parse(backup, w)
                w.flush()
            except Exception as e:  # one broken artifact must not stop the case
                w.artifact(mod.__name__.rsplit(".", 1)[-1], label, "error", 0, f"{type(e).__name__}: {e}")
                case.audit.append("parser.error", {"parser": label, "error": f"{type(e).__name__}: {e}"})
        step(0.88, "Measuring what each app left in the backup")
        _coverage(con, backup, w)
        step(0.94, "Building the search index")
        w.finalize()
        con.execute("INSERT OR REPLACE INTO meta VALUES ('ingested_at', ?)", (now_iso(),))
    counts = {
        "files": con.execute("SELECT COUNT(*) FROM files WHERE flags=1").fetchone()[0],
        "conversations": con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0],
        "messages": con.execute("SELECT COUNT(*) FROM messages").fetchone()[0],
        "calls": con.execute("SELECT COUNT(*) FROM calls").fetchone()[0],
        "contacts": con.execute("SELECT COUNT(*) FROM contacts").fetchone()[0],
    }
    wa_sources = [dict(r) for r in con.execute(
        "SELECT file_id, path FROM sources WHERE artifact IN ('whatsapp','whatsapp_business')")]
    con.close()
    for src in wa_sources:  # made now, so the first chat opens as fast as the rest
        step(0.97, "Preparing WhatsApp chats for fast reading")
        working = case.working / "files" / src["file_id"][:2] / src["file_id"] / safe_component(
            src["path"].rsplit("/", 1)[-1] or "file")
        try:
            build_query_copy(case, working, WA_QUERY_INDEXES)
        except Exception as e:  # the working copy is used instead
            case.audit.append("index.query_copy_failed", {"error": f"{type(e).__name__}: {e}"})
    case.audit.append("case.indexed", {"counts": counts, "seconds": round(time.time() - t0, 2)})
    step(1.0, "Ready")
    return counts
