"""Read-only access to iTunes / Finder / Apple Devices style iOS backups.

Evidence files are only ever opened with mode 'rb' (or SQLite immutable).
Decrypted material is written to the case working folder, never next to the
evidence.
"""
from __future__ import annotations

import hashlib
import plistlib
import shutil
import sqlite3
import threading
from pathlib import Path

from .. import nska
from ..util import open_sqlite_ro, safe_component, to_unix
from . import crypto

FLAG_FILE, FLAG_DIR, FLAG_SYMLINK = 1, 2, 4


class BackupError(RuntimeError):
    pass


class PasswordRequired(BackupError):
    pass


def _src_tag(path: Path, short: bool = False) -> str:
    """Identity of a backup blob: size, modification time and file ID (hard links share all three)."""
    st = path.stat()
    tag = f"{st.st_size}:{st.st_mtime_ns}:{st.st_ino}"
    return hashlib.sha1(tag.encode()).hexdigest()[:12] if short else tag


class BackupFile:
    """One Manifest.db entry. Its MBFile metadata is decoded only when first used."""

    __slots__ = ("file_id", "domain", "relative_path", "flags", "_raw", "_meta")

    def __init__(self, file_id, domain, relative_path, flags, raw=None, meta=None):
        self.file_id = file_id
        self.domain = domain
        self.relative_path = relative_path
        self.flags = flags
        self._raw = raw
        self._meta = meta

    @property
    def meta(self) -> dict:
        if self._meta is None:
            self._meta = _decode_meta(self._raw)
            self._raw = None
        return self._meta

    @property
    def is_file(self) -> bool:
        return self.flags == FLAG_FILE

    @property
    def size(self) -> int:
        try:
            return int(self.meta.get("Size") or 0)
        except (TypeError, ValueError):
            return 0

    @property
    def mtime(self):
        return to_unix(self.meta.get("LastModified"))

    @property
    def btime(self):
        return to_unix(self.meta.get("Birth"))

    @property
    def ctime(self):
        return to_unix(self.meta.get("LastStatusChange"))

    @property
    def protection_class(self):
        return self.meta.get("ProtectionClass")


def locate_backup_root(path: Path | str) -> Path:
    """Accept either the backup folder itself or a parent containing one backup."""
    p = Path(path).expanduser()
    if (p / "Manifest.plist").exists():
        return p
    if p.is_dir():
        cands = [c for c in p.iterdir() if c.is_dir() and (c / "Manifest.plist").exists()]
        if len(cands) == 1:
            return cands[0]
        if len(cands) > 1:
            raise BackupError(
                "This folder holds several backups. Choose one of: "
                + ", ".join(c.name for c in cands)
            )
    raise BackupError("No Manifest.plist found. Choose the backup folder (named after the device UDID).")


def _load_plist(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        with open(p, "rb") as f:
            return plistlib.load(f)
    except Exception:
        return {}


_MBFILE_KEYS = ("Size", "LastModified", "Birth", "LastStatusChange", "ProtectionClass", "Mode", "InodeNumber",
                "UserID", "GroupID", "Flags")


def _decode_meta(blob) -> dict:
    """Decode an MBFile NSKeyedArchiver record quickly (falls back to the generic decoder)."""
    if not blob:
        return {}
    try:
        pl = plistlib.loads(bytes(blob))
        objs = pl["$objects"]
        top = objs[pl["$top"]["root"].data]
        out = {k: top[k] for k in _MBFILE_KEYS if k in top}
        ek = top.get("EncryptionKey")
        if isinstance(ek, plistlib.UID):
            o = objs[ek.data]
            out["EncryptionKey"] = o.get("NS.data") if isinstance(o, dict) else o
        rp = top.get("RelativePath")
        if isinstance(rp, plistlib.UID):
            out["RelativePath"] = objs[rp.data]
        return out
    except Exception:
        try:
            obj = nska.unarchive(bytes(blob))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}


def _decode_chunk(blobs):
    return [_decode_meta(b) for b in blobs]


def decode_all(blobs: list, workers: int | None = None) -> list[dict]:
    """Decode many MBFile records, using several processes for large backups.

    Python's plist parser is the slowest part of indexing a big backup; spreading it
    over CPU cores makes a 300,000-file backup index several times faster.
    """
    import os
    n = len(blobs)
    workers = workers or min(8, os.cpu_count() or 1)
    if n < 20000 or workers < 2:
        return _decode_chunk(blobs)
    size = max(2000, n // (workers * 4))
    chunks = [blobs[i:i + size] for i in range(0, n, size)]
    try:
        from concurrent.futures import ProcessPoolExecutor
        with ProcessPoolExecutor(max_workers=workers) as ex:
            out = []
            for part in ex.map(_decode_chunk, chunks):
                out.extend(part)
            return out
    except Exception:  # restricted environments without process support
        return _decode_chunk(blobs)


class Backup:
    def __init__(self, path: Path | str, workdir: Path | str):
        self.root = locate_backup_root(path)
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.info = _load_plist(self.root / "Info.plist")
        self.manifest = _load_plist(self.root / "Manifest.plist")
        self.status = _load_plist(self.root / "Status.plist")
        if not self.manifest:
            raise BackupError("Manifest.plist is missing or unreadable.")
        self.encrypted = bool(self.manifest.get("IsEncrypted"))
        self.keybag = crypto.Keybag(self.manifest["BackupKeyBag"]) if self.manifest.get("BackupKeyBag") else None
        self._db: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._index: dict[tuple[str, str], BackupFile] | None = None

    # ----------------------------------------------------------------- unlock
    def unlock(self, password: str | None) -> None:
        if not self.encrypted:
            return
        if not password:
            raise PasswordRequired("This backup is encrypted. Enter the backup password.")
        if self.keybag is None:
            raise BackupError("Encrypted backup without a keybag.")
        self.keybag.unlock(password)

    @property
    def locked(self) -> bool:
        return self.encrypted and not (self.keybag and self.keybag.unlocked)

    # --------------------------------------------------------------- manifest
    def _manifest_db_path(self) -> Path:
        src = self.root / "Manifest.db"
        if not src.exists():
            raise BackupError("Manifest.db is missing. Backups from iOS 9 and earlier (Manifest.mbdb) are not supported yet.")
        if not self.encrypted:
            return src
        if self.locked:
            raise PasswordRequired("Unlock the backup first.")
        # one decrypted copy per Manifest.db: a case can hold several backups of the same phone
        out = self.workdir / f"Manifest.{_src_tag(src, short=True)}.decrypted.db"
        if not out.exists():
            mk = self.manifest.get("ManifestKey")
            if not mk:
                raise BackupError("ManifestKey missing from Manifest.plist.")
            key = self.keybag.unwrap_persistent_key(mk)
            tmp = out.with_suffix(".tmp")
            with open(src, "rb") as fi, open(tmp, "wb") as fo:
                crypto.decrypt_stream(key, fi, fo)
            with open(tmp, "rb") as f:
                ok = f.read(16) == b"SQLite format 3\x00"
            if not ok:
                tmp.unlink()
                raise crypto.WrongPassword("Manifest.db did not decrypt to a database; the password may be wrong.")
            tmp.replace(out)
        return out

    def db(self) -> sqlite3.Connection:
        with self._lock:
            if self._db is None:
                self._db = open_sqlite_ro(self._manifest_db_path())
            return self._db

    def iter_files(self):
        with self._lock:
            rows = self.db().execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        build = self._index is None
        idx = {} if build else None
        for r in rows:
            bf = BackupFile(r[0], r[1], r[2] or "", int(r[3] or 0), r[4])
            if build:
                idx[(bf.domain, bf.relative_path)] = bf
            yield bf
        if build:
            self._index = idx

    def _ensure_index(self):
        if self._index is None:
            for _ in self.iter_files():
                pass

    def find(self, domain: str, relative_path: str) -> BackupFile | None:
        self._ensure_index()
        return self._index.get((domain, relative_path))

    def find_in_domains(self, domain_pred, relative_path: str) -> BackupFile | None:
        self._ensure_index()
        for (d, rp), bf in self._index.items():
            if rp == relative_path and domain_pred(d):
                return bf
        return None

    def search(self, name_substr: str = None, domain_substr: str = None, basename: str = None,
               limit: int = 0) -> list:
        """Files whose basename/path/domain match. Case-insensitive. For locating a DB whose exact
        path or domain prefix varies between app or iOS versions."""
        self._ensure_index()
        name_substr = (name_substr or "").lower()
        domain_substr = (domain_substr or "").lower()
        basename = (basename or "").lower()
        out = []
        for (d, rp), bf in self._index.items():
            if bf.flags == 2:  # directory
                continue
            base = rp.rsplit("/", 1)[-1].lower()
            if basename and base != basename:
                continue
            if name_substr and name_substr not in rp.lower():
                continue
            if domain_substr and domain_substr not in d.lower():
                continue
            out.append(bf)
            if limit and len(out) >= limit:
                break
        return out

    def locate_db(self, basename: str, domain_substr: str):
        """Find a database file by name within any matching domain, preferring the shortest path
        (the real DB sits at the container root; -wal/-shm and temp copies sit deeper or have suffixes)."""
        hits = [bf for bf in self.search(basename=basename, domain_substr=domain_substr)]
        if not hits:
            return None
        hits.sort(key=lambda bf: (len(bf.relative_path), bf.relative_path))
        return hits[0]

    def by_id(self, file_id: str) -> BackupFile | None:
        with self._lock:
            r = self.db().execute(
                "SELECT fileID, domain, relativePath, flags, file FROM Files WHERE fileID=?", (file_id,)
            ).fetchone()
        if not r:
            return None
        if self._index is not None:
            hit = self._index.get((r["domain"], r["relativePath"] or ""))
            if hit is not None:
                return hit
        return BackupFile(r["fileID"], r["domain"], r["relativePath"] or "", int(r["flags"] or 0), r["file"])

    @staticmethod
    def file_id_for(domain: str, relative_path: str) -> str:
        return hashlib.sha1(f"{domain}-{relative_path}".encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------ files
    def blob_path(self, file_id: str) -> Path:
        p = self.root / file_id[:2] / file_id
        if p.exists():
            return p
        legacy = self.root / file_id  # pre-iOS 10 flat layout
        return legacy

    def _file_key(self, bf: BackupFile) -> bytes:
        ek = bf.meta.get("EncryptionKey")
        if isinstance(ek, dict):
            ek = ek.get("NS.data")
        if not isinstance(ek, (bytes, bytearray)) or len(ek) < 8:
            raise BackupError(f"No encryption key recorded for {bf.domain}/{bf.relative_path}")
        return self.keybag.unwrap_persistent_key(bytes(ek))

    def working_path(self, bf: BackupFile) -> Path:
        """Short, unique, Windows-safe location for a decrypted / copied file."""
        name = safe_component(bf.relative_path.rsplit("/", 1)[-1] or "file")
        return self.workdir / "files" / bf.file_id[:2] / bf.file_id / name

    def extract(self, bf: BackupFile, dest: Path | None = None) -> Path:
        """Return a readable plaintext copy of `bf` inside the case folder."""
        if not bf.is_file:
            raise BackupError("Not a regular file.")
        src = self.blob_path(bf.file_id)
        if not src.exists():
            raise BackupError(f"Backup blob missing for {bf.domain}/{bf.relative_path}")
        out = dest or self.working_path(bf)
        side = out.with_name(out.name + ".src")
        tag = _src_tag(src)
        # reuse only a copy made from this very blob: a changed file can keep its size (SQLite pages)
        if out.exists() and (not bf.size or out.stat().st_size == bf.size) and side.exists() \
                and side.read_text(encoding="utf-8") == tag:
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".part")
        if self.encrypted:
            key = self._file_key(bf)
            with open(src, "rb") as fi, open(tmp, "wb") as fo:
                crypto.decrypt_stream(key, fi, fo, plain_size=bf.size or None)
        else:
            shutil.copyfile(src, tmp)
        tmp.replace(out)
        side.write_text(tag, encoding="utf-8")
        return out

    def iter_plain(self, bf: BackupFile, chunk: int = 4 * 1024 * 1024):
        """Yield the plaintext of `bf` in chunks, without writing anything to disk.

        Uses the decrypted working copy when one already exists for this very blob."""
        src = self.blob_path(bf.file_id)
        if not src.exists():
            raise BackupError(f"Backup blob missing for {bf.domain}/{bf.relative_path}")
        if self.encrypted:
            out = self.working_path(bf)
            side = out.with_name(out.name + ".src")
            try:
                cached = out.exists() and side.exists() and side.read_text(encoding="utf-8") == _src_tag(src) \
                    and (not bf.size or out.stat().st_size == bf.size)
            except OSError:
                cached = False
            if cached:
                src = out
            else:
                yield from crypto.iter_decrypt(self._file_key(bf), src, plain_size=bf.size or None, chunk=chunk)
                return
        with open(src, "rb") as f:
            while True:
                b = f.read(chunk)
                if not b:
                    return
                yield b

    def read_bytes(self, bf: BackupFile, limit: int | None = None) -> bytes:
        if not self.encrypted:
            with open(self.blob_path(bf.file_id), "rb") as f:
                return f.read(limit) if limit else f.read()
        p = self.extract(bf)
        with open(p, "rb") as f:
            return f.read(limit) if limit else f.read()

    def extract_sqlite(self, bf: BackupFile) -> Path:
        """Extract a database together with its -wal/-shm siblings if backed up."""
        main = self.extract(bf)
        for suffix in ("-wal", "-journal", "-shm"):
            sib = self.find(bf.domain, bf.relative_path + suffix) if suffix != "-shm" else None
            target = main.with_name(main.name + suffix)
            if sib and sib.is_file:
                try:
                    self.extract(sib, target)
                    continue
                except BackupError:
                    pass
            # not in this backup: a journal left from an earlier backup would be replayed onto this one
            for stale in (target, target.with_name(target.name + ".src")):
                try:
                    stale.unlink()
                except OSError:  # absent, or held open by a reader (Windows): SQLite rebuilds -shm itself
                    pass
        return main

    # ------------------------------------------------------------ summaries
    def device_summary(self) -> dict:
        lk = self.manifest.get("Lockdown", {}) or {}
        info = self.info
        return {
            "device_name": info.get("Device Name") or lk.get("DeviceName"),
            "product_type": info.get("Product Type") or lk.get("ProductType"),
            "product_name": info.get("Product Name"),
            "ios_version": info.get("Product Version") or lk.get("ProductVersion"),
            "build": info.get("Build Version") or lk.get("BuildVersion"),
            "serial": info.get("Serial Number") or lk.get("SerialNumber"),
            "udid": info.get("Unique Identifier") or lk.get("UniqueDeviceID") or self.root.name,
            "imei": info.get("IMEI"),
            "imei2": info.get("IMEI 2"),
            "meid": info.get("MEID"),
            "iccid": info.get("ICCID"),
            "phone_number": info.get("Phone Number"),
            "last_backup": to_unix(info.get("Last Backup Date") or self.manifest.get("Date")),
            "encrypted": self.encrypted,
            "passcode_set": self.manifest.get("WasPasscodeSet"),
            "full_backup": self.status.get("IsFullBackup"),
            "backup_state": self.status.get("SnapshotState"),
            "itunes_version": info.get("iTunes Version"),
        }

    def installed_apps(self) -> dict[str, dict]:
        apps: dict[str, dict] = {}
        for bid, meta in (self.manifest.get("Applications") or {}).items():
            apps[bid] = {
                "bundle_id": bid,
                "version": (meta or {}).get("CFBundleVersion"),
                "path": (meta or {}).get("Path"),
            }
        for bid in self.info.get("Installed Applications") or []:
            apps.setdefault(bid, {"bundle_id": bid})
        return apps
