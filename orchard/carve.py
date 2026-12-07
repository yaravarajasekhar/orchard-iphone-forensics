"""Recover deleted and older SQLite records from the working copy of a database (and its -wal file).

Reads the database file format directly (sqlite.org/fileformat2.html):
  * WAL frames: every frame's page is decoded. A frame that SQLite will not apply (bad salt or checksum,
    left from before the last checkpoint) or an earlier version of a page holds rows as they were before.
  * Pages of the main file that the WAL replaces: their rows are the state before the WAL changes.
  * Free blocks inside table pages, the unallocated gap of each page, and freelist pages: space SQLite
    released when rows were deleted, often still holding the deleted record.

Every decoded record is compared with the live database (opened with its WAL, as SQLite reads it).
A record identical to a live row is dropped. What remains is reported as
  deleted         the row number no longer exists
  older version   the row number exists with different values (the row was changed)
  deleted (row number not recovered)   the record survived but the bytes holding its row number did not
Each result keeps its file, page, byte offset and WAL frame. Values are reported as stored: no time or
meaning is read into them. Records in free space can be partly overwritten; those are marked partial.

Only working copies in CASE/working are read; nothing is written next to the evidence.
"""
from __future__ import annotations

import json
import mmap
import re
import sqlite3
import struct
import time
from pathlib import Path

from .util import hash_file, now_iso, open_sqlite_working

SCHEMA = """
CREATE TABLE IF NOT EXISTS recovered_files (id INTEGER PRIMARY KEY, file_id TEXT, domain TEXT, path TEXT,
    label TEXT, working_sha256 TEXT, wal_sha256 TEXT, built_at TEXT, pages INTEGER, wal_frames INTEGER,
    wal_valid INTEGER, freelist_pages INTEGER, records INTEGER, seconds REAL, note TEXT, stats TEXT);
CREATE TABLE IF NOT EXISTS recovered_records (id INTEGER PRIMARY KEY, file_ref INTEGER, tbl TEXT, rowid INTEGER,
    status TEXT, source TEXT, page INTEGER, offset INTEGER, frame INTEGER, columns TEXT, vals TEXT,
    partial INTEGER, note TEXT);
CREATE INDEX IF NOT EXISTS recovered_records_file ON recovered_records(file_ref, tbl);
"""

SIZES = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 6, 6: 8, 7: 8, 8: 0, 9: 0}
MAX_CANDIDATES = 50000


def varint(b, i: int) -> tuple[int, int]:
    v = 0
    for k in range(8):
        if i + k >= len(b):
            raise IndexError("varint past end")
        c = b[i + k]
        v = (v << 7) | (c & 0x7F)
        if c < 0x80:
            return v, i + k + 1
    if i + 8 >= len(b):
        raise IndexError("varint past end")
    return (v << 8) | b[i + 8], i + 9


def enc_varint(v: int) -> bytes:
    if v < 0 or v > 0x00FFFFFFFFFFFFFF:
        return b""  # rowids above 2^56 use the 9-byte form; not needed for matching here
    out = [v & 0x7F]
    v >>= 7
    while v:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    return bytes(reversed(out))


def _st_size(st: int) -> int | None:
    if st >= 12:
        return (st - 12) // 2
    return SIZES.get(st)


class Table:
    def __init__(self, name, root, cols, types, ipk, without_rowid):
        self.name, self.root, self.cols, self.types = name, root, cols, types
        self.ipk = ipk  # index of the INTEGER PRIMARY KEY column (stored as NULL; its value is the rowid)
        self.without_rowid = without_rowid

    def affinity(self, i):
        t = (self.types[i] if i < len(self.types) else "").upper()
        if "INT" in t:
            return "int"
        if any(x in t for x in ("CHAR", "CLOB", "TEXT")):
            return "text"
        if "BLOB" in t or not t:
            return "any"
        if any(x in t for x in ("REAL", "FLOA", "DOUB")):
            return "real"
        return "num"


class Carver:
    def __init__(self, db_path: Path, wal_path: Path | None = None, budget_s: float = 240.0, cancel=None):
        self.db_path = Path(db_path)
        self.wal_path = Path(wal_path) if wal_path and Path(wal_path).exists() and Path(wal_path).stat().st_size else None
        self.f = open(self.db_path, "rb")
        self.size = self.db_path.stat().st_size
        self.data = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ) if self.size else b""
        h = self.data[:100]
        if h[:16] != b"SQLite format 3\x00":
            raise ValueError("Not a SQLite database.")
        ps = struct.unpack(">H", h[16:18])[0]
        self.page_size = 65536 if ps == 1 else ps
        self.usable = self.page_size - h[20]
        self.encoding = {1: "utf-8", 2: "utf-16-le", 3: "utf-16-be"}.get(struct.unpack(">I", h[56:60])[0], "utf-8")
        self.n_pages = self.size // self.page_size
        self.free_trunk = struct.unpack(">I", h[32:36])[0]
        self.free_count = struct.unpack(">I", h[36:40])[0]
        self.deadline = time.time() + budget_s
        self.cancel = cancel
        self.out_of_time = False
        self.stats = {"free_blocks": 0, "unallocated_regions": 0, "freelist_pages": 0, "wal_frames": 0,
                      "wal_valid_frames": 0, "wal_pages_replaced": 0, "decoded": 0}
        self.tables: list[Table] = []
        self.owner: dict[int, Table] = {}

    def close(self):
        try:
            if self.size:
                self.data.close()
        finally:
            self.f.close()

    # --------------------------------------------------------------- schema
    def load_schema(self, con: sqlite3.Connection):
        for name, root, sql in con.execute("SELECT name, rootpage, sql FROM sqlite_master WHERE type='table' "
                                           "AND rootpage > 0 AND name NOT LIKE 'sqlite_%'"):
            info = list(con.execute(f'PRAGMA table_info("{name}")'))
            cols = [r[1] for r in info]
            types = [r[2] or "" for r in info]
            pks = [r for r in info if r[5]]
            ipk = None
            if len(pks) == 1 and (pks[0][2] or "").upper() == "INTEGER":
                ipk = pks[0][0]
            wr = bool(sql and re.search(r"WITHOUT\s+ROWID", sql, re.I))
            t = Table(name, root, cols, types, ipk, wr)
            self.tables.append(t)
            if not wr:
                self._walk(root, t, set())

    def page(self, n: int) -> bytes:
        o = (n - 1) * self.page_size
        return self.data[o:o + self.page_size]

    def _walk(self, n, t, seen):
        if n < 1 or n > self.n_pages or n in seen:
            return
        seen.add(n)
        self.owner[n] = t
        pg = self.page(n)
        hdr = 100 if n == 1 else 0
        if pg[hdr] == 0x05:
            cells = struct.unpack(">H", pg[hdr + 3:hdr + 5])[0]
            for k in range(cells):
                off = struct.unpack(">H", pg[hdr + 12 + 2 * k:hdr + 14 + 2 * k])[0]
                if off + 4 <= len(pg):
                    self._walk(struct.unpack(">I", pg[off:off + 4])[0], t, seen)
            self._walk(struct.unpack(">I", pg[hdr + 8:hdr + 12])[0], t, seen)

    # --------------------------------------------------------------- record
    def local_size(self, p: int) -> int:
        u = self.usable
        x = u - 35
        if p <= x:
            return p
        m = ((u - 12) * 32 // 255) - 23
        k = m + ((p - m) % (u - 4))
        return k if k <= x else m

    def overflow(self, first: int, need: int) -> bytes | None:
        out, n, seen = bytearray(), first, set()
        while n and len(out) < need:
            if n in seen or n > self.n_pages:
                return None
            seen.add(n)
            pg = self.page(n)
            out += pg[4:self.usable]
            n = struct.unpack(">I", pg[:4])[0]
        return bytes(out[:need]) if len(out) >= need else None

    def decode_record(self, buf, start: int, end: int, strict: bool):
        """(values, serials, record end, partial) for a record header at buf[start], or None."""
        try:
            hlen, j = varint(buf, start)
        except IndexError:
            return None
        if hlen < 2 or start + hlen > end or hlen > 1000:
            return None
        serials = []
        while j < start + hlen:
            try:
                st, j = varint(buf, j)
            except IndexError:
                return None
            if st in (10, 11) or (strict and st > 2 * 1024 * 1024 * 1024):
                return None
            serials.append(st)
        if j != start + hlen or not serials:
            return None
        return self._values(buf, j, end, serials, strict)

    def _values(self, buf, j, end, serials, strict):
        vals, partial = [], False
        for st in serials:
            n = _st_size(st)
            if n is None:
                return None
            if j + n > end:
                if strict:
                    return None
                partial = True
                vals.append(None)
                j = end
                continue
            raw = bytes(buf[j:j + n])
            j += n
            if st == 0:
                v = None
            elif 1 <= st <= 6:
                v = int.from_bytes(raw, "big", signed=True)
            elif st == 7:
                v = struct.unpack(">d", raw)[0]
            elif st == 8:
                v = 0
            elif st == 9:
                v = 1
            elif st % 2 == 0:
                v = raw
            else:
                try:
                    v = raw.decode(self.encoding)
                except UnicodeDecodeError:
                    if strict:
                        return None
                    v = raw.decode(self.encoding, "replace")
                    partial = True
            vals.append(v)
        return vals, serials, j, partial

    def fits(self, t: Table | None, serials, vals) -> Table | None:
        """The table a carved record belongs to: the page's table if the shape fits, else a unique match."""
        cands = [t] if t else [x for x in self.tables if not x.without_rowid]
        best, best_score = None, None
        for x in cands:
            n = len(x.cols)
            if t is not None:
                if not (max(1, n - 12) <= len(serials) <= n):
                    continue
            elif len(serials) != n:
                continue
            bad = 0
            for i, v in enumerate(vals):
                a = x.affinity(i)
                if v is None:
                    continue
                if a == "int" and not isinstance(v, int):
                    bad += 1
                elif a == "text" and isinstance(v, (int, float)) and not isinstance(v, bool):
                    bad += 1
                elif a == "real" and isinstance(v, (str, bytes)):
                    bad += 1
            if bad > max(1, len(vals) // 5):
                continue
            if best_score is None or bad < best_score:
                best, best_score = x, bad
            elif bad == best_score and t is None:
                best = None  # two tables fit equally: do not guess
        return best

    @staticmethod
    def plausible(vals) -> bool:
        meaningful = [v for v in vals if v not in (None, 0, 1, b"", "")]
        if not meaningful:
            return False
        for v in vals:
            if isinstance(v, str) and v and sum(1 for c in v if c == "�" or (ord(c) < 32 and c not in "\t\r\n")) > max(2, len(v) // 10):
                return False
        return True

    # ---------------------------------------------------------------- cells
    def cells(self, pg: bytes, hdr: int, max_bytes=None):
        """Every cell the page's pointer array lists: (offset, rowid, values, partial)."""
        n = struct.unpack(">H", pg[hdr + 3:hdr + 5])[0]
        out = []
        for k in range(min(n, (len(pg) - hdr - 8) // 2)):
            off = struct.unpack(">H", pg[hdr + 8 + 2 * k:hdr + 10 + 2 * k])[0]
            if off < hdr + 8 or off >= self.usable:
                continue
            try:
                p, i = varint(pg, off)
                rowid, i = varint(pg, i)
            except IndexError:
                continue
            local = self.local_size(p)
            if i + local > len(pg):
                continue
            payload = bytes(pg[i:i + local])
            partial = False
            if p > local:
                more = self.overflow(struct.unpack(">I", pg[i + local:i + local + 4])[0], p - local) \
                    if i + local + 4 <= len(pg) else None
                if more is None:
                    partial = True
                else:
                    payload += more
            rec = self.decode_record(payload, 0, len(payload), strict=False)
            if rec:
                out.append((off, rowid, rec[0], partial or rec[3]))
        return out

    def carve_region(self, buf: bytes, base: int, lo: int, hi: int, table: Table | None, reconstruct: bool):
        """Records in free bytes buf[lo:hi]. Yields (offset, rowid or None, values, table, partial, note)."""
        if hi - lo < 4 or not bytes(buf[lo:hi]).strip(b"\x00"):
            return
        region = bytes(buf[lo:hi])
        found_end = 0
        tables = [table] if table else [x for x in self.tables if not x.without_rowid]
        maxcols = max((len(x.cols) for x in tables), default=0)
        if not maxcols:
            return
        # candidate header-length bytes: SQLite headers hold one varint per column plus their own length
        allowed = bytes(range(2, min(127, maxcols * 3 + 2) + 1))
        for m in re.finditer(b"[" + re.escape(allowed) + b"]", region):
            pos = m.start()
            if pos < found_end:
                continue
            if time.time() > self.deadline or (self.cancel is not None and self.cancel.is_set()):
                self.out_of_time = True
                return
            rec = self.decode_record(region, pos, len(region), strict=True)
            if not rec:
                continue
            vals, serials, end, partial = rec
            t = self.fits(table, serials, vals)
            if not t or not self.plausible(vals):
                continue
            rowid = self._rowid_before(region, pos, end - pos)
            found_end = end
            yield base + lo + pos, rowid, vals, t, partial, None
        if reconstruct and table is not None and table.ipk == 0 and found_end == 0:
            # The free-block header (4 bytes) overwrote the cell's length and row number and, depending on their
            # sizes, the record's header length and perhaps the first column's type. That first column is the
            # row number alias, always stored as NULL (type 0), so the column types can still be read from byte 4:
            # either all of them (only the header length was lost) or all but the first.
            n = len(table.cols)
            for lost in (0, 1):
                serials, j = [0] * lost, 4
                try:
                    while len(serials) < n and j < len(region):
                        st, j = varint(region, j)
                        if st in (10, 11):
                            break
                        serials.append(st)
                except IndexError:
                    continue
                if len(serials) != n or serials[0] != 0:
                    continue
                rec = self._values(region, j, len(region), serials, strict=True)
                if rec and self.plausible(rec[0]) and self.fits(table, serials, rec[0]):
                    yield base + lo, None, rec[0], table, True, "The first bytes were overwritten when the space " \
                        "was freed; the record was read from the remaining header."
                    return

    @staticmethod
    def _rowid_before(region: bytes, pos: int, payload_len: int):
        """Read the row number stored just before a record header, if the cell's first bytes survived."""
        ep = enc_varint(payload_len)
        for k in range(1, 10):
            s = pos - k
            if s - len(ep) < 0:
                break
            try:
                v, e = varint(region, s)
            except IndexError:
                continue
            if e == pos and region[s - len(ep):s] == ep:
                return v
        return None

    # ------------------------------------------------------------ scanning
    def scan_page(self, pg: bytes, pgno: int, hdr: int, table: Table | None, source: str, frame=None,
                  all_cells: bool = False):
        out = []
        kind = pg[hdr]
        if kind != 0x0D:
            return out
        if all_cells:
            for off, rowid, vals, partial in self.cells(pg, hdr):
                t = table or self.fits(None, [0] * len(vals), vals)
                if t:
                    out.append(dict(table=t, rowid=rowid, vals=vals, source=source, page=pgno, offset=off,
                                    frame=frame, partial=partial, note=None))
        # free blocks
        fb, seen = struct.unpack(">H", pg[hdr + 1:hdr + 3])[0], set()
        while fb and fb not in seen and fb + 4 <= len(pg):
            seen.add(fb)
            nxt, size = struct.unpack(">HH", pg[fb:fb + 4])
            self.stats["free_blocks"] += 1
            for off, rowid, vals, t, partial, note in self.carve_region(pg, 0, fb, min(len(pg), fb + size), table, True):
                out.append(dict(table=t, rowid=rowid, vals=vals, source=source + ", free block", page=pgno,
                                offset=off, frame=frame, partial=partial, note=note))
            fb = nxt
        # unallocated gap between the cell pointer array and the cell content area
        ncells = struct.unpack(">H", pg[hdr + 3:hdr + 5])[0]
        start = struct.unpack(">H", pg[hdr + 5:hdr + 7])[0] or 65536
        lo, hi = hdr + 8 + 2 * ncells, min(start, len(pg))
        if hi - lo > 4:
            self.stats["unallocated_regions"] += 1
            for off, rowid, vals, t, partial, note in self.carve_region(pg, 0, lo, hi, table, False):
                out.append(dict(table=t, rowid=rowid, vals=vals, source=source + ", unallocated space", page=pgno,
                                offset=off, frame=frame, partial=partial, note=note))
        return out

    def freelist(self) -> list[int]:
        pages, n, seen = [], self.free_trunk, set()
        while n and n <= self.n_pages and n not in seen:
            seen.add(n)
            pages.append(n)
            pg = self.page(n)
            nxt, cnt = struct.unpack(">II", pg[:8])
            for k in range(min(cnt, (self.usable - 8) // 4)):
                leaf = struct.unpack(">I", pg[8 + 4 * k:12 + 4 * k])[0]
                if 0 < leaf <= self.n_pages:
                    pages.append(leaf)
            n = nxt
        return pages

    def wal_frames(self) -> list[dict]:
        """Frames of the -wal file with SQLite's own validity rules (salts and running checksum)."""
        if not self.wal_path:
            return []
        w = self.wal_path.read_bytes()
        if len(w) < 32:
            return []
        magic = struct.unpack(">I", w[:4])[0]
        if magic not in (0x377F0682, 0x377F0683):
            return []
        big = magic == 0x377F0683
        page_size = struct.unpack(">I", w[8:12])[0]
        salt = w[16:24]
        fmt = ">" if big else "<"

        def cks(data, s0, s1):
            words = struct.unpack(f"{fmt}{len(data) // 4}I", data)
            for i in range(0, len(words), 2):
                s0 = (s0 + words[i] + s1) & 0xFFFFFFFF
                s1 = (s1 + words[i + 1] + s0) & 0xFFFFFFFF
            return s0, s1

        s0, s1 = cks(w[:24], 0, 0)
        hdr_ok = (s0, s1) == struct.unpack(">II", w[24:32])
        frames, off, idx, chain_ok = [], 32, 0, hdr_ok
        while off + 24 + page_size <= len(w):
            fh = w[off:off + 24]
            pgno, commit = struct.unpack(">II", fh[:8])
            body = w[off + 24:off + 24 + page_size]
            idx += 1
            salt_ok = fh[8:16] == salt
            if chain_ok and salt_ok:
                s0, s1 = cks(fh[:8] + body, s0, s1)
                ok = (s0, s1) == struct.unpack(">II", fh[16:24])
                chain_ok = ok
            else:
                ok = False
            frames.append({"frame": idx, "page": pgno, "commit": commit, "valid": ok, "data": body, "offset": off})
            off += 24 + page_size
        # only frames up to the last valid commit are applied by SQLite
        last_commit = max((f["frame"] for f in frames if f["valid"] and f["commit"]), default=0)
        for f in frames:
            f["applied"] = f["valid"] and f["frame"] <= last_commit
        return frames


# ----------------------------------------------------------------- driver
def recover(db_path: Path, wal_path: Path | None = None, progress=None, cancel=None, budget_s: float = 240.0) -> dict:
    """Carve one database. Returns {records: [...], stats, note}."""
    c = Carver(db_path, wal_path, budget_s=budget_s, cancel=cancel)
    try:
        live = open_sqlite_working(db_path)
        try:
            c.load_schema(live)
            cands = []

            def add(lst):
                for x in lst:
                    if len(cands) < MAX_CANDIDATES:
                        cands.append(x)

            frames = c.wal_frames()
            c.stats["wal_frames"] = len(frames)
            c.stats["wal_valid_frames"] = sum(1 for f in frames if f["applied"])
            replaced = sorted({f["page"] for f in frames if f["applied"]})
            c.stats["wal_pages_replaced"] = len(replaced)
            # 1. WAL frames: every version of every page
            for f in frames:
                t = c.owner.get(f["page"])
                hdr = 100 if f["page"] == 1 else 0
                if t is None and f["data"][hdr] != 0x0D:
                    continue
                state = "WAL frame" + ("" if f["applied"] else " not applied by SQLite")
                add(c.scan_page(f["data"], f["page"], hdr, t, state, frame=f["frame"], all_cells=True))
            # 2. main-file pages the WAL replaces: the state before those changes
            for n in replaced:
                if n <= c.n_pages:
                    add(c.scan_page(c.page(n), n, 100 if n == 1 else 0, c.owner.get(n),
                                    "Main file page replaced by the WAL", all_cells=True))
            if progress:
                progress(0.2, "Reading free space in table pages")
            # 3. free blocks and unallocated space of the table pages
            pages = sorted(c.owner)
            for i, n in enumerate(pages):
                if c.out_of_time:
                    break
                if n in replaced:
                    continue
                add(c.scan_page(c.page(n), n, 100 if n == 1 else 0, c.owner[n], "Table page"))
                if progress and i % 500 == 0:
                    progress(0.2 + 0.5 * i / max(1, len(pages)), f"Read {i:,} of {len(pages):,} pages")
            # 4. freelist pages: released pages often still hold their old rows
            fl = c.freelist()
            c.stats["freelist_pages"] = len(fl)
            for n in fl:
                if c.out_of_time:
                    break
                pg = c.page(n)
                if pg[0] == 0x0D:
                    add(c.scan_page(pg, n, 0, None, "Freelist page", all_cells=True))
                else:
                    for off, rowid, vals, t, partial, note in c.carve_region(pg, 0, 8, c.usable, None, False):
                        add([dict(table=t, rowid=rowid, vals=vals, source="Freelist page", page=n, offset=off,
                                  frame=None, partial=partial, note=note)])
            if progress:
                progress(0.8, "Comparing with the live database")
            records = _compare(live, cands)
        finally:
            live.close()
    finally:
        c.close()
    note = None
    if c.out_of_time:
        note = "Stopped early (time limit or cancelled); some free space was not read."
    if len(cands) >= MAX_CANDIDATES:
        note = (note + " " if note else "") + f"Only the first {MAX_CANDIDATES:,} records found were compared."
    c.stats["decoded"] = len(cands)
    return {"records": records, "stats": c.stats, "pages": c.n_pages, "note": note}


def _key(v):
    return ("b", bytes(v)) if isinstance(v, (bytes, bytearray, memoryview)) else ("v", v)


def _compare(con, cands) -> list[dict]:
    out, seen = [], set()
    live_cache: dict = {}
    for c in cands:
        t: Table = c["table"]
        vals = list(c["vals"])
        if t.ipk is not None and t.ipk < len(vals) and vals[t.ipk] is None and c["rowid"] is not None:
            vals[t.ipk] = c["rowid"]
        vals += [None] * (len(t.cols) - len(vals))  # columns added after the record was written
        sig = (t.name, c["rowid"], tuple(_key(v) for v in vals))
        if sig in seen:
            continue
        seen.add(sig)
        status = None
        if c["rowid"] is not None:
            k = (t.name, c["rowid"])
            if k not in live_cache:
                try:
                    r = con.execute(f'SELECT * FROM "{t.name}" WHERE rowid=?', (c["rowid"],)).fetchone()
                except sqlite3.Error:
                    r = None
                live_cache[k] = tuple(r) if r is not None else None
            lv = live_cache[k]
            if lv is None:
                status = "deleted"
            elif [_key(x) for x in lv] == [_key(x) for x in vals]:
                continue
            else:
                status = "older version"
        else:
            where = [(col, v) for col, v in zip(t.cols, vals) if v is not None][:12]
            if where:
                try:
                    hit = con.execute(f'SELECT 1 FROM "{t.name}" WHERE ' + " AND ".join(f'"{col}" IS ?' for col, _ in where)
                                      + " LIMIT 1", [v for _, v in where]).fetchone()
                except sqlite3.Error:
                    hit = None
                if hit:
                    continue
            status = "deleted (row number not recovered)"
        out.append({"table": t.name, "rowid": c["rowid"], "status": status, "source": c["source"], "page": c["page"],
                    "offset": c["offset"], "frame": c["frame"], "columns": t.cols, "vals": [_jsonable(v) for v in vals],
                    "partial": bool(c["partial"]), "note": c["note"]})
    return out


def _jsonable(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return {"blob": len(b), "hex": b[:64].hex()}
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return str(v)
    return v


# ------------------------------------------------------------------ case
DEFAULT_TARGETS = [
    ("Messages (sms.db)", "HomeDomain", "Library/SMS/sms.db"),
    ("Call history", "HomeDomain", "Library/CallHistoryDB/CallHistory.storedata"),
    ("Contacts", "HomeDomain", "Library/AddressBook/AddressBook.sqlitedb"),
]
SQLITE_NAMES = re.compile(r"\.(sqlite|sqlite3|db|sqlitedb|storedata)$", re.I)


def default_files(backup) -> list:
    out = []
    for label, dom, path in DEFAULT_TARGETS:
        bf = backup.find(dom, path)
        if bf:
            out.append((label, bf))
    wa = backup.locate_db("ChatStorage.sqlite", "whatsapp")
    if wa:
        out.append(("WhatsApp (ChatStorage.sqlite)", wa))
    return out


def candidates(con) -> list[dict]:
    """SQLite-looking files in the backup, for the examiner to choose from."""
    return [dict(r) for r in con.execute(
        "SELECT file_id, domain, path, size FROM files WHERE flags=1 AND size >= 512 AND ("
        "path LIKE '%.sqlite' OR path LIKE '%.sqlite3' OR path LIKE '%.db' OR path LIKE '%.sqlitedb' OR "
        "path LIKE '%.storedata') ORDER BY domain, path")]


def run(case, backup, targets: list, progress=None, cancel=None, actor="examiner") -> dict:
    """Carve each (label, BackupFile) and store the results in case.db."""
    con = case.connect()
    con.executescript(SCHEMA)
    done = []
    try:
        for i, (label, bf) in enumerate(targets):
            if cancel is not None and cancel.is_set():
                break
            t0 = time.time()
            main = backup.extract_sqlite(bf)
            wal = main.with_name(main.name + "-wal")
            with open(main, "rb") as fh:
                if fh.read(16) != b"SQLite format 3\x00":
                    done.append({"label": label, "path": bf.relative_path, "error": "not a SQLite database"})
                    continue

            def prog(frac, msg, i=i):
                if progress:
                    progress((i + frac) / len(targets), f"{label}: {msg}")
            res = recover(main, wal if wal.exists() else None, prog, cancel)
            sha = hash_file(main, algos=("sha256",))["sha256"]
            wsha = hash_file(wal, algos=("sha256",))["sha256"] if wal.exists() and wal.stat().st_size else None
            with con:
                old = [r[0] for r in con.execute("SELECT id FROM recovered_files WHERE file_id=?", (bf.file_id,))]
                for oid in old:
                    con.execute("DELETE FROM recovered_records WHERE file_ref=?", (oid,))
                    con.execute("DELETE FROM recovered_files WHERE id=?", (oid,))
                fid = con.execute(
                    "INSERT INTO recovered_files (file_id, domain, path, label, working_sha256, wal_sha256, built_at, "
                    "pages, wal_frames, wal_valid, freelist_pages, records, seconds, note, stats) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (bf.file_id, bf.domain, bf.relative_path, label, sha, wsha, now_iso(), res["pages"],
                     res["stats"]["wal_frames"], res["stats"]["wal_valid_frames"], res["stats"]["freelist_pages"],
                     len(res["records"]), round(time.time() - t0, 2), res["note"], json.dumps(res["stats"]))).lastrowid
                con.executemany(
                    "INSERT INTO recovered_records (file_ref, tbl, rowid, status, source, page, offset, frame, columns, "
                    "vals, partial, note) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    [(fid, r["table"], r["rowid"], r["status"], r["source"], r["page"], r["offset"], r["frame"],
                      json.dumps(r["columns"]), json.dumps(r["vals"], ensure_ascii=False, default=str),
                      1 if r["partial"] else 0, r["note"]) for r in res["records"]])
            counts = {}
            for r in res["records"]:
                counts[r["status"]] = counts.get(r["status"], 0) + 1
            entry = {"label": label, "domain": bf.domain, "path": bf.relative_path, "working_sha256": sha,
                     "wal_sha256": wsha, "records": len(res["records"]), "by_status": counts, "note": res["note"]}
            case.audit.append("sqlite.recovered", entry, actor=actor)
            done.append(entry)
    finally:
        con.close()
    return {"files": done}


def overview(con) -> list[dict]:
    con.executescript(SCHEMA)
    out = []
    for f in con.execute("SELECT * FROM recovered_files ORDER BY label, path"):
        d = dict(f)
        d["stats"] = json.loads(d["stats"] or "{}")
        d["tables"] = [dict(r) for r in con.execute(
            "SELECT tbl, COUNT(*) AS n, SUM(status='deleted') AS deleted, SUM(status='older version') AS older, "
            "SUM(status LIKE 'deleted (%') AS lost, SUM(partial) AS partial FROM recovered_records WHERE file_ref=? "
            "GROUP BY tbl ORDER BY n DESC", (d["id"],))]
        out.append(d)
    return out


def records(con, file_ref: int, table: str | None = None, status: str | None = None, offset: int = 0,
            limit: int = 200) -> dict:
    con.executescript(SCHEMA)
    sql, args = "FROM recovered_records WHERE file_ref=?", [file_ref]
    if table:
        sql += " AND tbl=?"
        args.append(table)
    if status:
        sql += " AND status=?"
        args.append(status)
    total = con.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
    rows = []
    for r in con.execute("SELECT * " + sql + " ORDER BY tbl, page, offset, id LIMIT ? OFFSET ?", args + [limit, offset]):
        d = dict(r)
        d["columns"] = json.loads(d["columns"] or "[]")
        d["vals"] = json.loads(d["vals"] or "[]")
        rows.append(d)
    return {"total": total, "rows": rows, "offset": offset}
