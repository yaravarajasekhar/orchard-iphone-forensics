"""Find pictures that look the same, even after WhatsApp recompressed or resized them.

Each picture gets a 64-bit difference hash (dHash): shrink to 9x8 grey pixels and record, for each
row, whether each pixel is brighter than the next. Recompression, resizing and small edits change few
bits; a different picture changes about half. Pictures are compared by how many bits differ:

    0      visually identical (often a recompressed copy of the same picture)
    1-6    near-identical (resized, recompressed, slightly cropped or edited)
    7-12   similar (same scene or a close variant): worth a look, not proof

Exact copies are found by SHA-256 instead (hash search). Decoding uses Pillow, which pymobiledevice3
already installs; HEIC photos are read only when pillow-heif is installed too. The index is built from
the decrypted pictures by several threads, writes nothing to the evidence, and resumes if stopped.
"""
from __future__ import annotations

import io
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .hashindex import WA_WHERE, workers

SCHEMA = """
CREATE TABLE IF NOT EXISTS visual_hashes (
  file_id TEXT PRIMARY KEY, backup TEXT, dhash TEXT, width INTEGER, height INTEGER, error TEXT);
"""
EXTS = ("jpg", "jpeg", "png", "webp", "gif", "bmp", "tif", "tiff", "thumb", "heic", "heif")
TIERS = [(0, "Visually identical"), (6, "Near-identical"), (12, "Similar")]
MAX_BYTES = 60 * 1024 * 1024


def pillow():
    try:
        from PIL import Image  # noqa: F401
        return Image
    except Exception:
        return None


def heic_ok() -> bool:
    try:
        import pillow_heif  # noqa: F401
        pillow_heif.register_heif_opener()
        return True
    except Exception:
        return False


def available() -> dict:
    return {"pillow": pillow() is not None, "heic": heic_ok()}


def _scope_sql(scope: str) -> str:
    ext = " OR ".join(f"lower(name) LIKE '%.{e}'" for e in EXTS)
    base = f"SELECT file_id, size, name FROM files WHERE flags=1 AND size > 0 AND ({ext})"
    return base + (f" AND {WA_WHERE}" if scope == "whatsapp" else "")


def dhash_bytes(data: bytes) -> tuple[int, int, int]:
    """(dhash, width, height) of an image given as bytes."""
    Image = pillow()
    if Image is None:
        raise RuntimeError("Pillow is not installed.")
    im = Image.open(io.BytesIO(data))
    w, h = im.size
    try:
        im.draft("L", (max(9, w // 8), max(8, h // 8)))  # JPEG: decode at reduced size, much faster
    except Exception:
        pass
    if getattr(im, "is_animated", False):
        im.seek(0)
    g = im.convert("L").resize((9, 8), Image.BILINEAR)
    px = g.tobytes()  # 72 grey values, row by row
    bits = 0
    for row in range(8):
        r = px[row * 9:(row + 1) * 9]
        for col in range(8):
            bits = (bits << 1) | (1 if r[col] > r[col + 1] else 0)
    return bits, w, h


def distance(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def tier(d: int) -> str | None:
    for limit, label in TIERS:
        if d <= limit:
            return label
    return None


def status(case, backup_root: str | None) -> dict:
    con = case.connect()
    try:
        con.executescript(SCHEMA)
        out = available()
        for scope in ("whatsapp", "all"):
            total = con.execute(f"SELECT COUNT(*) FROM ({_scope_sql(scope)})").fetchone()[0]
            done = con.execute(f"SELECT COUNT(*) FROM ({_scope_sql(scope)}) f JOIN visual_hashes v ON v.file_id = f.file_id "
                               "AND v.backup IS ?", (backup_root,)).fetchone()[0]
            out[scope] = {"total": total, "hashed": done, "complete": done >= total}
        return out
    finally:
        con.close()


def build(case, backup, scope: str = "whatsapp", progress=None, cancel: threading.Event | None = None,
          nworkers: int | None = None) -> dict:
    if pillow() is None:
        raise RuntimeError("Visual search needs Pillow, which pymobiledevice3 installs. Run: pip install pillow")
    heic = heic_ok()
    root = str(backup.root)
    con = case.connect()
    try:
        con.executescript(SCHEMA)
        todo = [(fid, size, name) for fid, size, name in con.execute(
            f"SELECT f.file_id, f.size, f.name FROM ({_scope_sql(scope)}) f LEFT JOIN visual_hashes v "
            "ON v.file_id = f.file_id AND v.backup IS ? WHERE v.file_id IS NULL", (root,))]
    finally:
        con.close()
    t0, done, errors, rows = time.monotonic(), 0, 0, []
    lock = threading.Lock()

    def flush(force=False):
        nonlocal rows
        if rows and (force or len(rows) >= 500):
            c = case.connect()
            try:
                c.executemany("INSERT OR REPLACE INTO visual_hashes VALUES (?,?,?,?,?,?)", rows)
                c.commit()
            finally:
                c.close()
            rows = []

    def one(fid, size, name):
        if cancel is not None and cancel.is_set():
            return None
        if (name or "").lower().endswith((".heic", ".heif")) and not heic:
            return (fid, root, None, None, None, "HEIC needs pillow-heif")
        if (size or 0) > MAX_BYTES:
            return (fid, root, None, None, None, "larger than 60 MB")
        bf = backup.by_id(fid)
        if not bf:
            return (fid, root, None, None, None, "not in the manifest")
        try:
            d, w, h = dhash_bytes(b"".join(backup.iter_plain(bf)))
            return (fid, root, f"{d:016x}", w, h, None)
        except Exception as e:
            return (fid, root, None, None, None, f"{type(e).__name__}")

    with ThreadPoolExecutor(max_workers=nworkers or workers()) as ex:
        futs = [ex.submit(one, *t) for t in todo]
        for fu in as_completed(futs):
            r = fu.result()
            if r is None:
                continue
            with lock:
                rows.append(r)
                done += 1
                errors += r[5] is not None
                flush()
            if progress:
                progress(done, len(todo))
    flush(force=True)
    return {"hashed": done, "unreadable": errors, "files": len(todo), "seconds": round(time.monotonic() - t0, 2)}


def similar(case, backup, store=None, file_id: str | None = None, data: bytes | None = None,
            max_distance: int = 12, limit: int = 200) -> dict:
    """Pictures in the index that look like the given backup file or uploaded picture."""
    root = str(backup.root) if backup is not None else None
    if data is None:
        bf = backup.by_id(file_id) if (backup is not None and file_id) else None
        if not bf:
            raise KeyError(file_id)
        data = b"".join(backup.iter_plain(bf))
    q, w, h = dhash_bytes(data)
    con = case.connect()
    try:
        con.executescript(SCHEMA)
        rows = con.execute("SELECT v.file_id, v.dhash, v.width, v.height, f.domain, f.path, f.name, f.size, f.mtime "
                           "FROM visual_hashes v JOIN files f ON f.file_id = v.file_id WHERE v.backup IS ? AND v.dhash IS NOT NULL",
                           (root,)).fetchall()
        sha = {}
        try:
            sha = {r[0]: r[1] for r in con.execute("SELECT file_id, sha256 FROM file_hashes WHERE backup IS ?", (root,))}
        except Exception:
            pass
    finally:
        con.close()
    hits = []
    for fid, dh, ww, hh, dom, path, name, size, mtime in rows:
        if fid == file_id:
            continue
        d = distance(q, int(dh, 16))
        if d <= max_distance:
            hits.append({"file_id": fid, "distance": d, "tier": tier(d), "width": ww, "height": hh, "domain": dom,
                         "path": path, "name": name, "size": size, "mtime": mtime,
                         "same_sha256": bool(file_id and sha.get(fid) and sha.get(fid) == sha.get(file_id))})
    hits.sort(key=lambda x: (x["distance"], x["path"]))
    hits = hits[:limit]
    if store is not None and store.available and hits:
        msgs = store.messages_for_files({x["file_id"] for x in hits if "whatsapp" in x["domain"].lower()})
        by = {}
        for m in msgs:
            by.setdefault(m["file_id"], []).append(m)
        for x in hits:
            x["messages"] = by.get(x["file_id"], [])
    return {"query": {"file_id": file_id, "dhash": f"{q:016x}", "width": w, "height": h}, "items": hits,
            "indexed": len(rows), "tiers": [{"max": a, "label": b} for a, b in TIERS]}
