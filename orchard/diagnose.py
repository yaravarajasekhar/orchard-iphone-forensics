"""Plain-language explanations for acquisition errors, and a report of what went wrong in a case."""
from __future__ import annotations

from pathlib import Path

# (words to look for in the error, what to tell the examiner)
_HINTS = [
    (("passwordrequired", "passwordprotected", "protected with a passcode", "stayed locked"),
     "The iPhone was locked. Set Auto-Lock to Never (Settings › Display & Brightness), unlock it, "
     "keep it on charge, and acquire again."),
    (("pairingdialogresponsepending", "pairing dialog", "userdeniedpairing", "notpaired", "invalidhostid",
      "pairingerror", "trust"),
     "The iPhone does not trust this computer yet. Unlock it, unplug and replug the cable, tap Trust "
     "and enter the passcode."),
    (("nodeviceconnected", "connectionfailed", "connection refused", "usbmux", "devicenotfound",
      "connectionterminated", "broken pipe", "connection reset"),
     "The connection to the iPhone dropped. Use a data cable plugged straight into the computer (no hub), "
     "keep the phone unlocked, and make sure Apple Devices or iTunes is installed so the Apple USB driver runs."),
    (("no space", "disk full", "errno 28", "not enough space", "almost full"),
     "The drive the case is saved on is full. Free space, or pick a bigger drive in “Save the case in”. "
     "Photos take the most room, and choosing both the backup and Media folder stores them twice."),
    (("timeout", "timed out"),
     "The iPhone stopped answering. Unlock it, keep the screen on, replug the cable and try again."),
    (("does not know the password", "encrypts backups. enter"),
     "Backup encryption is on. If an earlier Orchard run left its temporary password on the phone, connect and "
     "unlock it and run python -m orchard unset-password. Otherwise enter the phone's backup password."),
    (("wrongpassword", "wrong password", "bad password", "incorrect password", "passwords orchard knows"),
     "The backup is safely in the case; only the password was wrong. Open the case and use “Find the password "
     "and index” (or run python -m orchard reindex). Orchard tries every password it has used before. "
     "Nothing has to be acquired again."),
    (("permissionerror", "access is denied", "winerror 5"),
     "Windows blocked writing to the case folder. Choose a folder you own, such as one in Documents, "
     "and check that antivirus is not locking it."),
    (("no module named", "pymobiledevice3 is not installed", "library"),
     "A required package is missing. In the Orchard folder run: python -m pip install pymobiledevice3 cryptography"),
]


def explain(error: str | None) -> str:
    text = (error or "").lower()
    for words, hint in _HINTS:
        if any(w in text for w in words):
            return hint
    return ""


def report(folder: Path | str) -> str:
    """A short text report of how an acquisition in this case went, for the examiner to read or paste."""
    from .case import Case
    case = Case(folder)
    meta = case.load_meta()
    ev = meta.get("evidence") or {}
    dev = ev.get("device") or {}
    lines = [f"Case folder: {case.folder}",
             f"Device: {dev.get('device_name') or '—'}  {dev.get('product_type') or ''}  "
             f"iOS {dev.get('ios_version') or '?'} ({dev.get('build') or '?'})"]
    oc = ev.get("outcome")
    if oc:
        lines.append(f"Result: {('all steps finished' + (', with warnings' if oc.get('warnings') else '')) if oc.get('ok') else 'INCOMPLETE'}  ({oc.get('finished', '')})")
        for w in oc.get("warnings") or []:
            lines.append(f"  WARNING {w}")
        for sid, r in (oc.get("steps") or {}).items():
            mark = "ok    " if r.get("ok") else "FAILED"
            lines.append(f"  {mark} {sid}" + (f": {r.get('error')}" if r.get("error") else ""))
    problems = [e for e in case.audit.entries()
                if e["action"].endswith((".failed", ".paused", ".not_started")) or "error" in e.get("details", {})]
    if problems:
        lines.append("Audit log problems:")
        for e in problems:
            d = e.get("details", {})
            lines.append(f"  #{e['seq']} {e['ts']} {e['action']}: {d.get('error') or d.get('reason') or ''}")
    hints = []
    for txt in [r.get("error") for r in ((oc or {}).get("steps") or {}).values()] + \
               [e.get("details", {}).get("error") for e in problems]:
        h = explain(txt)
        if h and h not in hints:
            hints.append(h)
    if hints:
        lines.append("What to do:")
        lines += [f"  - {h}" for h in hints]
    elif not oc:
        lines.append("No acquisition result is recorded in this case (it may have been opened from an existing backup).")
    return "\n".join(lines)


def case_roots(root: Path | str) -> list:
    """The default cases folder plus any other folder the examiner saved cases in."""
    import json
    root = Path(root)
    roots = [root]
    try:
        roots += [Path(r) for r in json.loads((root / ".other_case_folders.json").read_text(encoding="utf-8"))
                  if Path(r).is_dir()]
    except (OSError, ValueError):
        pass
    return [r for r in roots if r.is_dir()]


def all_cases(root: Path | str) -> list:
    return [p for r in case_roots(root) for p in r.iterdir() if (p / "case.json").is_file()]


_SKIP = {"acquisition", "working", ".venv", "venv", "node_modules", "windows", "program files",
         "program files (x86)", "programdata", "$recycle.bin", "system volume information", "appdata",
         "site-packages", ".git", "__pycache__"}


def scan_for_cases(folder: Path | str, max_depth: int = 5, limit_dirs: int = 200_000) -> list:
    """Case folders (holding case.json) under `folder`, skipping evidence and system folders."""
    import os
    out, seen = [], 0
    base = Path(folder)
    if not base.is_dir():
        return out
    base_depth = len(base.resolve().parts)
    for dirpath, dirnames, filenames in os.walk(base, onerror=lambda e: None):
        seen += 1
        if "case.json" in filenames and "audit.log" in filenames:
            out.append(Path(dirpath))
            dirnames[:] = []  # nothing to find inside a case
            continue
        depth = len(Path(dirpath).resolve().parts) - base_depth
        dirnames[:] = [] if depth >= max_depth or seen > limit_dirs else \
            [d for d in dirnames if d.lower() not in _SKIP and not d.startswith(".")]
    return out


def nearby_case_folders(cases_root=None, case_folder=None, extra=None) -> list:
    """Every Orchard case Orchard can reasonably find on this computer:

    the cases folder in use and the other folders recorded in it; cases next to `case_folder`;
    `OrchardCases` folders of other unpacked Orchard versions next to this one (people unzip each
    version into a new folder); and any folder passed with --search.
    """
    pkg = Path(__file__).resolve().parent.parent        # ...\Orchard-v0.1.x\orchard
    roots = []
    if cases_root:
        roots += case_roots(cases_root)
    roots += [Path.cwd() / "OrchardCases", pkg / "OrchardCases", Path.home() / "OrchardCases"]
    for parent in {pkg.parent, pkg.parent.parent}:      # sibling tool folders
        try:
            for sib in parent.iterdir():
                if sib.is_dir():
                    roots += [sib / "OrchardCases", sib / "orchard" / "OrchardCases"]
        except OSError:
            pass
    more = []
    for r in list(roots):
        if r.is_dir():
            more += case_roots(r)
    roots += more
    folders = []
    for r in roots:
        try:
            if r.is_dir():
                folders += [p for p in r.iterdir() if (p / "case.json").is_file()]
        except OSError:
            pass
    if case_folder:
        cf = Path(case_folder)
        folders.append(cf)
        try:
            folders += [p for p in cf.parent.iterdir() if (p / "case.json").is_file()]
        except OSError:
            pass
    for e in extra or []:
        folders += scan_for_cases(e)
    uniq, seen = [], set()
    for f in folders:
        try:
            k = str(f.resolve()).lower()
        except OSError:
            continue
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq


def latest_case(root: Path | str) -> Path | None:
    cases = all_cases(root)
    return max(cases, key=lambda p: (p / "case.json").stat().st_mtime) if cases else None


def leftover_passwords(root: Path | str, udid: str | None = None, extra=None) -> list:
    """Temporary backup passwords Orchard set on an iPhone and never confirmed removing, newest first.

    Each acquisition with a temporary password records it in that case's audit log. A password counts
    as removed once the same case logs its removal (or a later run removed it for that case).
    """
    from .case import Case
    out, seen = [], set()
    for folder in nearby_case_folders(root, extra=extra):
        try:
            c = Case(folder)
            entries = c.audit.entries()
            dev = (c.load_meta().get("evidence") or {}).get("device") or {}
        except Exception:
            continue
        case_udid = dev.get("udid")
        for e in entries:
            if e["action"] == "acquisition.started":
                case_udid = case_udid or ((e.get("details") or {}).get("device") or {}).get("udid")
        if udid and case_udid and case_udid != udid:
            continue
        for i, e in enumerate(entries):
            if e["action"] != "device.temporary_backup_password":
                continue
            pw = (e.get("details") or {}).get("password")
            if not pw:
                continue
            later = entries[i + 1:]
            removed = any(
                x["action"] == "device.temporary_backup_password_removed"
                or (x["action"] == "device.state_change"
                    and "password removed" in str((x.get("details") or {}).get("message", "")).lower())
                for x in later)
            if not removed:
                out.append({"password": pw, "case": folder.name, "folder": str(folder), "set_at": e.get("ts"),
                            "udid": case_udid})
    out.sort(key=lambda d: d.get("set_at") or "", reverse=True)
    uniq = []
    for d in out:
        if d["password"] not in seen:
            seen.add(d["password"])
            uniq.append(d)
    return uniq


def mark_removed(leftovers: list, password: str, by: str):
    """Record in every case that set `password` that it is gone from the iPhone."""
    from .case import Case
    for d in leftovers:
        if d["password"] == password:
            try:
                Case(d["folder"]).audit.append("device.temporary_backup_password_removed",
                                               {"removed_by": by, "note": "removed after the earlier run could not"})
            except Exception:
                pass
