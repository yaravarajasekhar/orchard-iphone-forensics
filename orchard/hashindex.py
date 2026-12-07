"""Content hashes (MD5, SHA-1, SHA-256) of the files in a case's backup, and hash search.

The index is built from the plaintext (decrypted) content, streamed straight from the backup with
several threads and nothing written to disk. It lives in the case index (table file_hashes) and is
tied to the backup it was built from, so a re-indexed or updated backup gets fresh hashes.

A search takes a hash as people paste it: hex MD5 / SHA-1 / SHA-256, or a base64 SHA-256 as WhatsApp
and many tools print it. Besides the content index it checks the evidence hash list (hashes of the
backup files as stored) and the 32-byte values WhatsApp keeps in ZWAMEDIAITEM.ZMEDIAKEY.
"""
from __future__ import annotations

import base64
import binascii
import csv
import hashlib
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_hashes (
  file_id TEXT PRIMARY KEY, backup TEXT, size INTEGER, md5 TEXT, sha1 TEXT, sha256 TEXT, error TEXT);
CREATE INDEX IF NOT EXISTS file_hashes_md5 ON file_hashes(md5);
CREATE INDEX IF NOT EXISTS file_hashes_sha1 ON file_hashes(sha1);
CREATE INDEX IF NOT EXISTS file_hashes_sha256 ON file_hashes(sha256);
"""
WA_WHERE = "(lower(domain) LIKE '%whatsapp%' OR lower(path) LIKE '%whatsapp%')"
HEX = re.compile(r"^[0-9a-fA-F]+$")


def workers() -> int:
    return max(2, min(16, (os.cpu_count() or 2) * 2))


def parse_hash(q: str) -> dict | None:
    """Recognise a pasted hash. Returns {"algo", "hex"} or None when `q` is not a hash."""
    s = (q or "").strip().strip("\"'")
    m = re.match(r"^(md5|sha-?1|sha-?256)\s*[:=]\s*(.+)$", s, re.I)
    if m:
        s = m.group(2).strip()
    s = s.replace(" ", "")
    if HEX.match(s) and len(s) in (32, 40, 64):
        return {"algo": {32: "md5", 40: "sha1", 64: "sha256"}[len(s)], "hex": s.lower()}
    if len(s.rstrip("=")) in (22, 27, 43) and re.match(r"^[A-Za-z0-9+/_-]+={0,2}$", s) and not HEX.match(s) \
            and re.search(r"[a-z]", s) and re.search(r"[A-Z]", s) and re.search(r"[0-9+/_-]", s):
        try:
            raw = base64.b64decode(s.replace("-", "+").replace("_", "/") + "=" * (-len(s) % 4), validate=True)
        except (binascii.Error, ValueError):
            return None
        algo = {16: "md5", 20: "sha1", 32: "sha256"}.get(len(raw))
        if algo:
            return {"algo": algo, "hex": raw.hex(), "base64": True}
    return None


def ensure_schema(con):
    con.executescript(SCHEMA)


def _scope_sql(scope: str) -> str:
    return "SELECT file_id, size FROM files WHERE flags=1" + (f" AND {WA_WHERE}" if scope == "whatsapp" else "")


def status(case, backup_root: str | None) -> dict:
    con = case.connect()
    try:
        ensure_schema(con)
        out = {}
        for scope in ("whatsapp", "all"):
            total = con.execute(f"SELECT COUNT(*) FROM ({_scope_sql(scope)})").fetchone()[0]
            done = con.execute(f"SELECT COUNT(*) FROM ({_scope_sql(scope)}) f JOIN file_hashes h "
                               "ON h.file_id = f.file_id AND h.backup IS ?", (backup_root,)).fetchone()[0]
            out[scope] = {"total": total, "hashed": done, "complete": done >= total}
        return out
    finally:
        con.close()


def _hash_one(backup, bf):
    md5, sha1, sha256 = hashlib.md5(), hashlib.sha1(), hashlib.sha256()
    n = 0
    for chunk in backup.iter_plain(bf, chunk=1024 * 1024):
        md5.update(chunk)
        sha1.update(chunk)
        sha256.update(chunk)
        n += len(chunk)
    return n, md5.hexdigest(), sha1.hexdigest(), sha256.hexdigest()


def build(case, backup, scope: str = "whatsapp", progress=None, cancel: threading.Event | None = None,
          nworkers: int | None = None) -> dict:
    """Hash every file in scope that is not hashed yet for this backup. Safe to run again; resumes."""
    root = str(backup.root)
    con = case.connect()
    try:
        ensure_schema(con)
        todo = [(fid, size) for fid, size in con.execute(
            f"SELECT f.file_id, f.size FROM ({_scope_sql(scope)}) f LEFT JOIN file_hashes h "
            "ON h.file_id = f.file_id AND h.backup IS ? WHERE h.file_id IS NULL", (root,))]
    finally:
        con.close()
    total_bytes = sum(s or 0 for _f, s in todo) or 1
    t0, done_bytes, done, errors = time.monotonic(), 0, 0, 0
    rows, lock = [], threading.Lock()

    def flush(force=False):
        nonlocal rows
        if rows and (force or len(rows) >= 500):
            c = case.connect()
            try:
                c.executemany("INSERT OR REPLACE INTO file_hashes VALUES (?,?,?,?,?,?,?)", rows)
                c.commit()
            finally:
                c.close()
            rows = []

    def job(fid, size):
        if cancel is not None and cancel.is_set():
            return fid, size, None, "cancelled"
        bf = backup.by_id(fid)
        if not bf:
            return fid, size, None, "not in the backup manifest"
        try:
            return fid, size, _hash_one(backup, bf), None
        except Exception as e:  # a missing or unreadable blob must not stop the others
            return fid, size, None, f"{type(e).__name__}: {e}"

    with ThreadPoolExecutor(max_workers=nworkers or workers()) as ex:
        futs = [ex.submit(job, fid, size) for fid, size in todo]
        for fu in as_completed(futs):
            fid, size, res, err = fu.result()
            if err == "cancelled":
                continue
            with lock:
                if res:
                    n, md5, sha1, sha256 = res
                    rows.append((fid, root, n, md5, sha1, sha256, None))
                else:
                    errors += 1
                    rows.append((fid, root, size, None, None, None, err))
                done += 1
                done_bytes += size or 0
                flush()
            if progress:
                progress(done, len(todo), done_bytes / total_bytes)
    flush(force=True)
    return {"hashed": done, "errors": errors, "seconds": round(time.monotonic() - t0, 2), "files": len(todo)}


def _evidence_hits(case, h: dict) -> list[dict]:
    """Hashes of the backup files as stored (evidence_hashes.csv); equal to content hashes only when
    the backup is not encrypted."""
    out = []
    p = case.folder / "evidence_hashes.csv"
    if not p.exists():
        return out
    col = {"md5": "md5", "sha1": "sha1", "sha256": "sha256"}[h["algo"]]
    try:
        with open(p, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if (r.get(col) or "").lower() == h["hex"]:
                    out.append({"path": r.get("path") or r.get("file"), "size": r.get("size")})
    except Exception:
        pass
    return out


def _protobuf_fields(blob: bytes) -> list[tuple[int, int, object]]:
    """Top-level fields of a protobuf message: (number, wire type, value). Stops at anything malformed."""
    out, i = [], 0
    try:
        while i < len(blob):
            key, i = _varint(blob, i)
            num, wt = key >> 3, key & 7
            if wt == 0:
                v, i = _varint(blob, i)
            elif wt == 2:
                ln, i = _varint(blob, i)
                if i + ln > len(blob):
                    break
                v, i = blob[i:i + ln], i + ln
            elif wt == 1:
                v, i = blob[i:i + 8], i + 8
            elif wt == 5:
                v, i = blob[i:i + 4], i + 4
            else:
                break
            out.append((num, wt, v))
    except IndexError:
        pass
    return out


def _varint(b: bytes, i: int):
    shift = n = 0
    while True:
        x = b[i]
        i += 1
        n |= (x & 0x7F) << shift
        if not x & 0x80:
            return n, i
        shift += 7
        if shift > 63:
            raise IndexError("varint too long")


def media_key_fields(blob) -> list[dict]:
    """ZWAMEDIAITEM.ZMEDIAKEY decoded for display: WhatsApp keeps a small protobuf message there.
    Field 1 is the 32-byte media key used to decrypt the file WhatsApp downloaded."""
    if blob is None:
        return []
    if isinstance(blob, str):
        try:
            blob = bytes.fromhex(blob)
        except ValueError:
            return []
    blob = bytes(blob)
    if len(blob) == 32:
        return [{"field": 1, "kind": "bytes", "hex": blob.hex(), "len": 32, "raw": True}]
    out = []
    for num, wt, v in _protobuf_fields(blob):
        if isinstance(v, (bytes, bytearray)):
            out.append({"field": num, "kind": "bytes", "hex": bytes(v).hex(), "len": len(v)})
        else:
            out.append({"field": num, "kind": "varint" if wt == 0 else "fixed", "value": v})
    return out


def search(case, backup_root: str | None, q: str, store=None) -> dict:
    """Everything in the case that has this hash."""
    h = parse_hash(q)
    if not h:
        return {"is_hash": False}
    col = h["algo"]
    con = case.connect()
    try:
        ensure_schema(con)
        files = [dict(r) for r in con.execute(
            f"SELECT f.file_id, f.domain, f.path, f.name, f.size, f.mtime, h.md5, h.sha1, h.sha256 "
            f"FROM file_hashes h JOIN files f ON f.file_id = h.file_id WHERE h.{col} = ? AND h.backup IS ?",
            (h["hex"], backup_root))]
    finally:
        con.close()
    messages = []
    if store is not None and store.available:
        fids = {f["file_id"] for f in files}
        try:
            messages = store.messages_for_files(fids) if fids else []
        except Exception:
            messages = []
        if col == "sha256":
            try:
                messages += store.messages_with_media_key_value(bytes.fromhex(h["hex"]),
                                                                exclude={m["pk"] for m in messages})
            except Exception:
                pass
    return {"is_hash": True, "algo": col, "hex": h["hex"], "base64": bool(h.get("base64")),
            "files": files, "messages": messages, "evidence": _evidence_hits(case, h),
            "index": status(case, backup_root)}
