"""Finding the password of an encrypted backup Orchard already acquired, without touching the iPhone.

Every password Orchard has used is in a case: the temporary ones in the audit log, the one used to
open a backup in `.backup_password`. When a backup will not open, Orchard tries those, newest first,
against the backup's keybag. A wrong guess costs a few seconds of key derivation and changes nothing.
"""
from __future__ import annotations

import time
from pathlib import Path

from .backup.crypto import WrongPassword


def _read_pw_file(folder: Path) -> str | None:
    try:
        t = (folder / ".backup_password").read_text(encoding="utf-8").strip()
        return t or None
    except OSError:
        return None


def candidates(cases_root: Path | str, case_folder: Path | str | None = None, typed: str | None = None,
               udid: str | None = None, extra=None) -> list:
    """(password, where it came from) pairs, most likely first, without duplicates."""
    from .case import Case
    from .diagnose import nearby_case_folders
    out: list = []

    def add(pw, src):
        if pw and pw not in [p for p, _ in out]:
            out.append((pw, src))

    add(typed, "the password you entered")
    folders = nearby_case_folders(cases_root, case_folder, extra)
    if case_folder:
        cf = Path(case_folder)
        folders = [cf] + [f for f in folders if f.resolve() != cf.resolve()]

    found = []  # (same phone?, time, password, source)
    for f in folders:
        try:
            c = Case(f)
            dev = (c.load_meta().get("evidence") or {}).get("device") or {}
            entries = c.audit.entries()
        except Exception:
            continue
        same = (not udid) or (dev.get("udid") == udid)
        own = case_folder is not None and Path(f).resolve() == Path(case_folder).resolve()
        for e in entries:
            if e["action"] in ("device.temporary_backup_password", "device.leftover_password_removed",
                               "device.temporary_backup_password_not_removed"):
                pw = (e.get("details") or {}).get("password")
                found.append((own, same, e.get("ts") or "", pw, f"temporary password from case {f.name} (in {f.parent})"))
        pw = _read_pw_file(f)
        if pw:
            found.append((own, same, "", pw, f"password saved with case {f.name} (in {f.parent})"))
    # this case first, then the same phone, then newest
    found.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    for _, _, _, pw, src in found:
        add(pw, src)
    return out


def find_password(backup, cands: list, log=lambda m, l="info": None, progress=None):
    """Try each candidate on the backup's keybag. Returns (password, source) or (None, None)."""
    if not backup.encrypted:
        return "", "the backup is not encrypted"
    kb = backup.keybag
    for i, (pw, src) in enumerate(cands):
        if progress:
            progress(i / max(1, len(cands)))
        t = time.time()
        try:
            kb.unlock(pw)
            log(f"Unlocked with the {src} ({time.time() - t:.1f}s).")
            return pw, src
        except WrongPassword:
            log(f"Not the {src}.")
    return None, None


def library_agrees(backup_root: Path | str, cands: list):
    """Second opinion from the device library's own decryption (pymobiledevice3 + pyiosbackup).

    Returns the password it accepts, False if it rejects them all, or None when it is not installed.
    Used only when Orchard rejects every candidate, to tell a wrong password from a decoding problem.
    """
    try:
        from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
        from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service as MB
    except Exception:
        return None
    import tempfile
    root = Path(backup_root)
    for pw, _ in cands:
        with tempfile.TemporaryDirectory() as td:
            try:
                MB._decrypt_backup_manifest_db(root, pw, Path(td) / "Manifest.db")
                return pw
            except InvalidUnwrap:
                continue
            except Exception:
                return None
    return False
