"""Small shared helpers: time conversion, hashing, safe paths."""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import sqlite3
from pathlib import Path

UTC = _dt.timezone.utc
MAC_EPOCH = _dt.datetime(2001, 1, 1, tzinfo=UTC)
UNIX_EPOCH = _dt.datetime(1970, 1, 1, tzinfo=UTC)
MAC_EPOCH_OFFSET = 978307200  # seconds between 1970-01-01 and 2001-01-01


def mac_to_unix(value) -> float | None:
    """Convert an Apple (Cocoa / Mac absolute) timestamp to Unix seconds.

    iOS stores these as seconds (CallHistory, WhatsApp) or, since iOS 11, as
    nanoseconds in sms.db. Values above 1e11 are treated as nanoseconds.
    Returns None for null / zero values so they are never shown as 2001-01-01.
    """
    if value is None:
        return None
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    if abs(v) > 1e11:  # nanoseconds
        v = v / 1e9
    return v + MAC_EPOCH_OFFSET


def iso(unix_seconds: float | None) -> str | None:
    if unix_seconds is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(unix_seconds, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    except (OverflowError, OSError, ValueError):
        return None


def now_iso() -> str:
    return _dt.datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_unix(value) -> float | None:
    """Best-effort conversion of plist dates / numbers to Unix seconds."""
    if value is None:
        return None
    if isinstance(value, _dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.timestamp()
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def hash_file(path: Path | str, algos=("md5", "sha256"), chunk=4 * 1024 * 1024) -> dict:
    hs = {a: hashlib.new(a) for a in algos}
    size = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            size += len(b)
            for h in hs.values():
                h.update(b)
    out = {a: h.hexdigest() for a, h in hs.items()}
    out["size"] = size
    return out


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def open_sqlite_ro(path: Path | str) -> sqlite3.Connection:
    """Open a SQLite file strictly read-only.

    Used for evidence files: `immutable=1` guarantees SQLite never writes a
    journal, WAL or shm file next to the evidence.
    """
    uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def open_sqlite_working(path: Path | str) -> sqlite3.Connection:
    """Open a *working copy* read-only but WAL-aware.

    Working copies live in the case folder, so SQLite may create a -shm file
    there; the -wal content copied from the backup is applied when reading.
    """
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def safe_join(root: Path, *parts: str) -> Path:
    """Join paths and refuse anything that escapes `root`."""
    root = root.resolve()
    p = root.joinpath(*parts).resolve()
    if p != root and root not in p.parents:
        raise ValueError("path escapes case folder")
    return p


def human_size(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def free_space(path: Path | str) -> int:
    """Free bytes on the drive holding `path` (or its nearest existing parent)."""
    p = Path(path)
    while not p.exists() and p.parent != p:
        p = p.parent
    try:
        st = os.statvfs(p)
        return st.f_bavail * st.f_frsize
    except (AttributeError, OSError):  # Windows has no statvfs
        import shutil
        return shutil.disk_usage(p).free


# Orchard never lets an acquisition use the last DISK_RESERVE bytes of the case drive: the case
# database, hash lists and audit log must always be writable, even when an acquisition stops early.
DISK_RESERVE = 3 * 1024 ** 3


class DiskFull(OSError):
    """Raised before the case drive fills up, so the case stays consistent."""

    def __init__(self, path, free: int, what: str = "Copying stopped"):
        self.free = free = max(0, int(free))
        super().__init__(28, f"{what}: the case drive is almost full ({human_size(free)} left on the drive "
                             f"holding {path}). Orchard keeps {human_size(DISK_RESERVE)} free so the case files stay "
                             f"intact. Free space or save the case on a bigger drive, then acquire again.")

    def __str__(self):
        return self.strerror


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info('{table}')")}
    except sqlite3.DatabaseError:
        return set()


def has_table(con: sqlite3.Connection, table: str) -> bool:
    r = con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return r is not None


# ------------------------------------------------------- Windows-safe paths
_WIN_BAD = set('<>:"/\\|?*')
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_component(name: str) -> str:
    """Make one path component valid on Windows, macOS and Linux.

    iOS file names may contain characters Windows forbids (: ? * etc.). The
    original device path is always recorded alongside, so nothing is lost.
    """
    out = "".join("_" if (c in _WIN_BAD or ord(c) < 32) else c for c in name)
    out = out.rstrip(" .") or "_"
    if out.split(".", 1)[0].upper() in _WIN_RESERVED:
        out = "_" + out
    return out[:180]


def long_path(p) -> str:
    """Return a path string Windows accepts even beyond 260 characters."""
    s = os.path.abspath(str(p))
    if os.name != "nt" or s.startswith("\\\\?\\") or len(s) < 240:
        return s
    if s.startswith("\\\\"):
        return "\\\\?\\UNC\\" + s[2:]
    return "\\\\?\\" + s


def jsonable(o, depth=0):
    """Convert plist-ish structures (bytes, datetimes, UIDs) into JSON-safe values."""
    import base64
    if depth > 60:
        return None
    if isinstance(o, dict):
        return {str(k): jsonable(v, depth + 1) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [jsonable(v, depth + 1) for v in o]
    if isinstance(o, (bytes, bytearray)):
        return {"$base64": base64.b64encode(bytes(o)).decode("ascii")} if len(o) <= 65536 else {"$bytes": len(o)}
    if isinstance(o, _dt.datetime):
        return o.isoformat()
    if isinstance(o, (str, int, float, bool)) or o is None:
        return o
    return str(o)
