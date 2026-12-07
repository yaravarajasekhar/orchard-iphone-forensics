"""Acquisition: run what the examiner selected — fast — then hash and index.

Speed:
  * The backup runs in its own lane; everything else (device profile, crash logs,
    shared files, media, system logs) runs at the same time in a second lane.
    If a side step fails while the backup is running, it is retried once after.
  * Files copied over AFC are hashed while they are written, so the final hash
    pass only reads what Orchard did not write itself (the backup).
  * Hashing and parsing run at the same time at the end.
"""
from __future__ import annotations

import csv
import json
import secrets
import threading
import time
from pathlib import Path

from .backup.reader import Backup
from .case import Case, SCHEMA, ingest
from .diagnose import explain
from .util import DISK_RESERVE, DiskFull, free_space, hash_file, human_size, now_iso

ORDER = ["device_info", "device_profile", "backup", "crash_logs", "shared_docs", "media", "unified_logs", "sysdiagnose"]
WEIGHT = {"device_info": 1, "device_profile": 3, "backup": 50, "media": 20, "crash_logs": 4, "shared_docs": 4,
          "unified_logs": 10, "sysdiagnose": 6, "hash": 6, "index": 6}
LABEL = {"device_info": "Device details and app list", "device_profile": "Device profile",
         "backup": "Encrypted backup", "media": "Media folder", "crash_logs": "Crash and diagnostic logs",
         "shared_docs": "Files shared by apps", "unified_logs": "System logs", "sysdiagnose": "Sysdiagnose",
         "hash": "Hash everything acquired", "index": "Parse and index"}
START_MARGIN = 512 * 1024 ** 2  # below reserve + this, an acquisition does not start at all
UNLOCK_WAIT = 180  # seconds Orchard waits for the examiner to unlock the iPhone
SIDE_LANE = ["device_profile", "crash_logs", "shared_docs", "media", "unified_logs"]
WA_APPS = (("net.whatsapp.WhatsApp", "WhatsApp", "group.net.whatsapp.WhatsApp.shared"),
           ("net.whatsapp.WhatsAppSMB", "WhatsApp Business", "group.net.whatsapp.WhatsAppSMB.shared"))


def _wa_key_files() -> dict:
    """Backup file IDs of WhatsApp's key databases, so the backup can report them the moment they arrive."""
    out = {}
    for bundle, app, group in WA_APPS:
        for rel, label in (("ChatStorage.sqlite", "chat database"), ("ContactsV2.sqlite", "contacts database"),
                           ("CallHistory.sqlite", "call log")):
            out[Backup.file_id_for(f"AppDomainGroup-{group}", rel)] = (app, label)
        out[Backup.file_id_for(f"AppDomain-{bundle}", "Documents/ChatStorage.sqlite")] = (app, "chat database")
    return out


WA_KEY_FILES = _wa_key_files()


class BackupWatch:
    """Counts files as the iPhone sends them and reports WhatsApp's databases as they arrive."""

    def __init__(self, job, log):
        self.job, self.log = job, log
        self.files, self.wa, self._t = 0, [], 0.0
        self.active = False

    def __call__(self, file_name, device_name=None):
        self.active = True
        self.files += 1
        fid = str(file_name).replace("\\", "/").rsplit("/", 1)[-1]
        hit = WA_KEY_FILES.get(fid)
        if hit and hit not in self.wa:
            self.wa.append(hit)
            self.log(f"{hit[0]}: {hit[1]} received from the iPhone.", "action")
        now = time.monotonic()
        if hit or now - self._t > 1.0:
            self._t = now
            self.job.step("backup", received=self.files, note=self.note())

    def chat_db(self, app="WhatsApp") -> bool:
        return (app, "chat database") in self.wa

    def note(self) -> str:
        n = f"{self.files:,} file{'s' if self.files != 1 else ''} received"
        if self.chat_db():
            n += ". WhatsApp chat database received"
        return n


def run_acquisition(job, device, case: Case, selection: list[str], options: dict) -> dict:
    sel = [s for s in ORDER if s in selection or s == "device_info"]
    steps = sel + ["hash"] + (["index"] if "backup" in sel else [])
    total_w = sum(WEIGHT[s] for s in steps)
    acq = case.folder / "acquisition"
    acq.mkdir(exist_ok=True)
    examiner = options.get("examiner") or "examiner"
    parallel = options.get("parallel", True)
    frac = {s: 0.0 for s in steps}
    lock = threading.Lock()
    results: dict = {}
    known_hashes: dict = {}
    for s in steps:
        job.step(s, label=LABEL[s], status="pending")

    def overall():
        return sum(WEIGHT[s] * frac[s] for s in steps) / total_w

    unlock = getattr(device, "ensure_unlocked", None)
    warnings: list[str] = []

    def ui_log(msg, level="info"):
        job.add_log(msg, level)
        if level == "action":
            job.set(None, msg)
        _attention(msg)

    def _attention(msg):
        low = msg.lower()
        if "is locked" in low or "locked before" in low:
            job.attention = msg
        elif "unlocked" in low or "removed" in low:
            job.attention = None

    if unlock:  # the phone must be unlocked for every extraction service
        job.set(0.0, "Checking that the iPhone is unlocked")
        try:
            unlock(ui_log, UNLOCK_WAIT)
        except Exception as e:
            meta = case.load_meta()
            meta["evidence"] = {"type": "acquisition", "outcome": {"ok": False, "finished": now_iso(),
                                "steps": {"device_info": {"ok": False, "error": str(e), "hint": explain(str(e))}}}}
            case.save_meta(meta)
            case.audit.append("acquisition.not_started", {"error": str(e)}, actor=examiner)
            raise
    info = device.info()
    case.audit.append("acquisition.started", {
        "device": {k: info.get(k) for k in ("udid", "device_name", "product_type", "ios_version", "build",
                                            "serial", "imei", "phone_number")},
        "selection": sel, "parallel": parallel, "demo": bool(getattr(device, "demo", False))}, actor=examiner)
    meta = case.load_meta()
    meta["evidence"] = {"type": "acquisition", "device": {k: v for k, v in info.items() if k != "raw"},
                        "demo": bool(getattr(device, "demo", False)), "selection": sel}
    case.save_meta(meta)

    space = space_plan(info, sel, free_space(acq))
    case.audit.append("acquisition.space_check", space, actor=examiner)
    if space["free"] < DISK_RESERVE + START_MARGIN:
        err = DiskFull(acq, space["free"], "Acquisition not started")
        meta["evidence"]["outcome"] = {"ok": False, "finished": now_iso(), "warnings": [],
                                       "steps": {"device_info": {"ok": False, "error": str(err), "hint": explain(str(err))}}}
        case.save_meta(meta)
        raise err
    # Backup encryption already on: either the examiner gave the phone's password, or it is a temporary
    # password an earlier Orchard run could not remove (Orchard knows it from that case's audit log).
    if "backup" in sel and info.get("will_encrypt") and (options.get("leftover_passwords") or not options.get("backup_password")):
        leftovers = options.get("leftover_passwords") or []
        fixer = getattr(device, "remove_leftover_password", None)
        used = fixer([d["password"] for d in leftovers], ui_log) if leftovers and fixer else None
        if not used and options.get("backup_password"):
            leftovers = []  # not Orchard's password after all: use the one the examiner typed
        if used:
            src = next(d for d in leftovers if d["password"] == used)
            case.audit.append("device.leftover_password_removed", {"password": used, "set_by_case": src["case"],
                                                                   "set_at": src.get("set_at")}, actor=examiner)
            from .diagnose import mark_removed
            mark_removed(leftovers, used, by=case.folder.name)
            info["will_encrypt"] = False
            options = {**options, "password_mode": "temporary"}
            job.attention = None
        elif not options.get("backup_password"):
            msg = ("This iPhone has backup encryption turned on and Orchard does not know the password"
                   + (" (the temporary passwords from earlier Orchard cases did not work)" if leftovers else "")
                   + ". Enter it under Backup password and start again, or untick Encrypted backup. Nothing was copied.")
            err = ValueError(msg)
            meta = case.load_meta()
            meta["evidence"]["outcome"] = {"ok": False, "finished": now_iso(), "warnings": [],
                                           "steps": {"backup": {"ok": False, "error": msg, "hint": explain(msg)}}}
            case.save_meta(meta)
            case.audit.append("acquisition.not_started", {"error": msg}, actor=examiner)
            raise err

    if space["tight"]:
        parallel = False  # the backup goes first and gets the space; later steps stop safely at the reserve
        job.add_log(f"Space is tight: {human_size(space['free'])} free on the case drive, this selection may need up to "
                    f"{human_size(space['need'])}. Running the backup first, then the other steps. Anything that does not "
                    f"fit stops safely and is reported.", "warning")

    def runner(sid, fn, attempt=1):
        t0 = time.time()
        job.step(sid, status="running", started=now_iso(), t0=t0, progress=0, error=None)
        job.set(overall(), LABEL[sid])

        def prog(p, b=None):
            p = max(0.0, min(1.0, float(p)))
            el = time.time() - t0
            upd = {"progress": round(p, 4), "elapsed": round(el, 1)}
            if b is not None:
                upd["bytes"] = int(b)
                upd["rate"] = int(b / el) if el > 0.5 else None
            if 0.02 < p < 1:
                upd["eta"] = round(el * (1 - p) / p)
            with lock:
                frac[sid] = p
            job.step(sid, **upd)
            job.set(overall())

        def log(msg, level="info"):
            job.add_log(f"{LABEL[sid]}: {msg}", level)
            _attention(msg)
            if level == "action":
                case.audit.append("device.state_change" if "password" in msg.lower() else "acquisition.note",
                                  {"step": sid, "message": msg}, actor=examiner)
        try:
            out = fn(log, prog) or {}
            records = out.pop("records", None) if isinstance(out, dict) else None
            if records:
                _write_file_list(acq, sid, records, known_hashes)
            if isinstance(out, dict) and out.get("incomplete"):
                reason = out["incomplete"]
                summary = _summary(out)
                job.step(sid, status="error", error=reason, hint=explain(reason), summary=summary,
                         finished=now_iso(), elapsed=round(time.time() - t0, 1), eta=None)
                results[sid] = {"ok": False, "error": reason, "partial": summary,
                                **{k: v for k, v in out.items() if k in ("files", "bytes", "found")}}
                case.audit.append(f"acquisition.{sid}.incomplete", results[sid], actor=examiner)
                return False
            with lock:
                frac[sid] = 1.0
            summary = out.get("summary") or _summary(out)
            job.step(sid, status="done", progress=1.0, finished=now_iso(), elapsed=round(time.time() - t0, 1),
                     summary=summary, eta=None, note=None)
            results[sid] = {"ok": True, **{k: v for k, v in out.items() if k not in ("password",)}}
            case.audit.append(f"acquisition.{sid}.done", {k: v for k, v in results[sid].items()
                                                          if k not in ("saved",)}, actor=examiner)
            return True
        except Exception as e:
            from .device.real import is_lock_error
            if attempt == 1 and unlock and is_lock_error(e):
                job.step(sid, status="running", note="Waiting for the iPhone to be unlocked")
                job.add_log(f"{LABEL[sid]}: the iPhone locked itself. Unlock it to continue.", "warning")
                case.audit.append(f"acquisition.{sid}.paused", {"reason": "device locked"}, actor=examiner)
                try:
                    unlock(ui_log, UNLOCK_WAIT)
                    return runner(sid, fn, attempt=2)
                except Exception as e2:
                    e = e2
            text = str(e) if isinstance(e, DiskFull) else f"{type(e).__name__}: {e}"
            job.step(sid, status="error", error=text, hint=explain(text), finished=now_iso())
            job.add_log(f"{LABEL[sid]} failed (attempt {attempt}): {e}", "error")
            results[sid] = {"ok": False, "error": text, "disk_full": isinstance(e, DiskFull) or getattr(e, "errno", None) == 28}
            case.audit.append(f"acquisition.{sid}.failed", {"error": str(e), "attempt": attempt}, actor=examiner)
            return False

    wa_installed: list = []

    # 1) device details (fast, always first)
    def do_info(log, prog):
        (acq / "device_info.json").write_text(json.dumps(info, indent=2, default=str), encoding="utf-8")
        apps = device.apps()
        (acq / "installed_apps.json").write_text(json.dumps(apps, indent=2, default=str), encoding="utf-8")
        for bundle, app, _g in WA_APPS:
            if bundle in apps:
                wa_installed.append(app)
                v = (apps[bundle] or {}).get("version")
                log(f"{app}{' ' + v if v else ''} is on the iPhone. Its chats come with the backup as long as "
                    f"{app}'s end-to-end encrypted backup is off ({app} › Settings › Chats › Chat backup).")
        prog(1)
        return {"apps": len(apps), "summary": f"{len(apps)} apps"}
    runner("device_info", do_info)

    # 2) the work items
    backup_root = None
    backup_password = None

    def do_backup(log, prog):
        nonlocal backup_root, backup_password
        mode = options.get("password_mode") or ("known" if info.get("will_encrypt") else "temporary")
        if mode == "known":
            pw = options.get("backup_password")
            if not pw:
                raise ValueError("This iPhone encrypts backups. Enter its backup password.")
            temporary = False
        elif mode == "none":
            pw, temporary = None, False
        else:
            pw = options.get("backup_password") or ("orchard-" + secrets.token_hex(4))
            temporary = True
            case.audit.append("device.temporary_backup_password", {
                "password": pw, "reason": "Enable encrypted backup to include call history, Safari, Health, keychain",
                "will_be_removed": True}, actor=examiner)
        backup_password = pw
        watch = BackupWatch(job, log)
        root = device.backup(acq / "backup", pw, temporary, log, prog, on_file=watch)
        backup_root = root
        wa_line = None
        if watch.active:
            job.step("backup", received=watch.files, note=watch.note())
            for app in wa_installed:
                if watch.chat_db(app):
                    wa_line = f"{app} chat database received"
                else:
                    wa_line = f"{app} chat database not received"
                    log(f"{app}'s chat database did not arrive in this backup under its usual name.", "warning")
                    warnings.append(
                        f"{app} is installed but its chat database did not arrive under its usual name. Orchard checks "
                        f"every {app} database when indexing. If the chats are still missing, {app}'s end-to-end "
                        f"encrypted backup is probably on ({app} › Settings › Chats › Chat backup).")
            case.audit.append("acquisition.backup.files_received", {
                "files": watch.files, "whatsapp_databases": [f"{a}: {l}" for a, l in watch.wa]}, actor=examiner)
        if temporary and getattr(device, "temp_password_left", False):
            warnings.append("The temporary backup password is still set on the iPhone. Connect and unlock it, then run "
                            "python -m orchard unset-password (or turn off Encrypt local backup in Finder / Apple Devices "
                            f"with the password {pw}).")
            case.audit.append("device.temporary_backup_password_not_removed", {"password": pw}, actor=examiner)
        return {"path": str(root), "encrypted": bool(pw), "temporary_password": temporary,
                "files_received": watch.files if watch.active else None,
                "summary": ("encrypted" if pw else "not encrypted") + (f", {wa_line}" if wa_line else "")}

    side = {
        "device_profile": lambda log, prog: device.device_profile(acq / "device_profile", log, prog),
        "crash_logs": lambda log, prog: device.pull_crash_logs(acq / "crash_logs", log, prog),
        "shared_docs": lambda log, prog: device.pull_shared_docs(options.get("shared_apps") or [],
                                                                acq / "shared_documents", log, prog),
        "media": lambda log, prog: device.pull_media(acq / "media", log, prog),
        "unified_logs": lambda log, prog: device.collect_unified_logs(acq / "system_logs", log, prog),
    }
    side_steps = [s for s in SIDE_LANE if s in sel]
    retry = []

    if "backup" in sel and parallel and side_steps:
        job.add_log("Running the backup and the other steps at the same time.")
        lane = threading.Thread(target=runner, args=("backup", do_backup), daemon=True, name="lane-backup")
        lane.start()
        for s in side_steps:
            if not runner(s, side[s]) and not results.get(s, {}).get("disk_full") and not results.get(s, {}).get("partial"):
                retry.append(s)
        lane.join()
        for s in retry:
            job.add_log(f"Retrying {LABEL[s].lower()} now that the backup has finished.")
            runner(s, side[s], attempt=2)
    else:
        if "backup" in sel:
            runner("backup", do_backup)
        for s in side_steps:
            runner(s, side[s])

    if "sysdiagnose" in sel:  # needs the examiner to press buttons; run last
        runner("sysdiagnose", lambda log, prog: device.pull_sysdiagnose(acq / "sysdiagnose", log, prog))

    # 3) hash and index at the same time
    _ensure_db(case)

    def do_hash(log, prog):
        r = case.hash_evidence(acq, progress=lambda p, m: prog(p), known=known_hashes)
        return {"files": r["files"], "digest": r["digest"], "reused": r.get("reused", 0),
                "summary": f"{r['files']} files ({r.get('reused', 0)} hashed during copy)"}

    counts = None
    if "backup" in sel and backup_root:
        def do_index(log, prog):
            nonlocal counts, backup_password
            b = Backup(backup_root, case.working)
            if b.encrypted:
                from .passwords import candidates, find_password
                cands = candidates(options.get("cases_root") or case.folder.parent, case.folder,
                                   typed=backup_password, udid=info.get("udid"))
                pw, src = find_password(b, cands, log)
                if pw is None:
                    from .backup.crypto import WrongPassword
                    raise WrongPassword(f"None of the {len(cands)} passwords Orchard knows unlock this backup. "
                                        "Open the case and enter the backup password to index it; nothing has to be "
                                        "acquired again.")
                if pw != backup_password:
                    log(f"The password given did not unlock the backup; the {src} did.", "warning")
                    case.audit.append("backup.password_found", {"source": src}, actor=examiner)
                    backup_password = pw
            counts = ingest(case, b, progress=lambda p, m: (prog(p), job.set(None, m)))
            return {"counts": counts, "summary": f"{counts['messages']:,} messages"}
        hasher = threading.Thread(target=runner, args=("hash", do_hash), daemon=True, name="hash")
        hasher.start()
        runner("index", do_index)
        hasher.join()
        meta = case.load_meta()
        meta["evidence"]["backup_root"] = str(backup_root)
        meta["evidence"]["encrypted"] = bool(backup_password)
        case.save_meta(meta)
        if backup_password and results.get("index", {}).get("ok"):
            _remember_password(case, backup_password)  # only a password that actually opened the backup
    else:
        runner("hash", do_hash)

    ok = all(r.get("ok") for k, r in results.items())
    job.attention = None
    for w in warnings:
        job.add_log(w, "error")
    try:
        meta = case.load_meta()
        meta["evidence"] = meta.get("evidence") or {}
        meta["evidence"]["outcome"] = {
            "ok": ok, "finished": now_iso(), "warnings": warnings, "space": space,
            "steps": {k: {"ok": v.get("ok"), "error": v.get("error"), "partial": v.get("partial"),
                          "hint": explain(v.get("error")) if not v.get("ok") else ""} for k, v in results.items()}}
        case.save_meta(meta)
        case.audit.append("acquisition.finished", {"ok": ok, "steps": {k: v.get("ok") for k, v in results.items()}},
                          actor=examiner)
    except OSError as e:
        job.add_log(f"Could not record the result in the case ({e}).", "error")
    job.set(1.0, "Acquisition complete" if ok else "Acquisition finished with errors")
    return {"case": str(case.folder), "results": results, "counts": counts, "ok": ok}


def space_plan(info: dict, sel: list, free: int) -> dict:
    """Upper estimate of what the selection writes, compared with the free space on the case drive.

    The backup cannot be larger than the data the phone stores (it is usually well below that:
    app binaries are not backed up). The Media folder holds the camera roll, which an iTunes
    backup also contains, so choosing both stores photos twice.
    """
    used = info.get("data_used") or 0
    photos = info.get("photo_usage") or 0
    parts = {}
    if "backup" in sel and used:
        parts["backup"] = int(used)
    if "media" in sel:
        parts["media"] = int(photos) if photos else None
    for s, n in (("crash_logs", 512 * 1024 ** 2), ("unified_logs", 3 * 1024 ** 3), ("sysdiagnose", 1024 ** 3),
                 ("shared_docs", 512 * 1024 ** 2), ("device_profile", 64 * 1024 ** 2)):
        if s in sel:
            parts[s] = n
    need = sum(v for v in parts.values() if v) + DISK_RESERVE
    unknown = [k for k, v in parts.items() if v is None]
    # when the media size is unknown, assume it could be as large as the rest of the phone's data
    tight = free < need + (int(used) if unknown and used else 0)
    return {"free": int(free), "need": int(need), "parts": parts, "unknown": unknown, "tight": bool(tight),
            "data_used": used or None, "photo_usage": photos or None}


def _summary(out: dict) -> str:
    if not isinstance(out, dict):
        return ""
    n = out.get("files")
    b = out.get("bytes")
    if n is None:
        return ""
    from .util import human_size
    return f"{n:,} file{'' if n == 1 else 's'}" + (f", {human_size(b)}" if b else "")


def _write_file_list(acq: Path, sid: str, records: list, known: dict):
    """CSV of every file copied in a step: device path -> local path, times and hashes."""
    p = acq / f"{sid}_files.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["device_path", "local_path", "size", "device_mtime", "device_birthtime", "md5", "sha256", "complete"])
        for r in records:
            try:
                rel = Path(r["local_path"]).resolve().relative_to(acq.resolve()).as_posix()
            except ValueError:
                rel = str(r["local_path"])
            w.writerow([r["device_path"], rel, r["size"], r.get("device_mtime"), r.get("device_birthtime"),
                        r["md5"], r["sha256"], r.get("complete", True)])
            known[rel] = (r["size"], r["md5"], r["sha256"])


def _ensure_db(case: Case):
    con = case.connect()
    con.executescript(SCHEMA)
    con.close()


def _remember_password(case: Case, pw: str):
    """Keep the backup password with the case so it can be reopened (it is also in the audit log)."""
    p = case.folder / ".backup_password"
    p.write_text(pw, encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass


def find_backup_root(case: Case) -> Path | None:
    ev = (case.load_meta().get("evidence") or {})
    if ev.get("backup_root") and (Path(ev["backup_root"]) / "Manifest.plist").exists():
        return Path(ev["backup_root"])
    base = case.folder / "acquisition" / "backup"
    hits = sorted(base.glob("*/Manifest.plist")) if base.is_dir() else []
    return hits[0].parent if hits else None


def reindex(job, case: Case, cases_root, typed: str | None = None, examiner: str = "examiner", search=None) -> dict:
    """Parse and index a backup that is already in the case, e.g. after a wrong password. Read-only on evidence."""
    from .passwords import candidates, find_password, library_agrees
    from .backup.crypto import WrongPassword
    root = find_backup_root(case)
    if not root:
        raise FileNotFoundError("This case has no backup to index. Acquire again with Encrypted backup ticked.")
    meta = case.load_meta()
    udid = ((meta.get("evidence") or {}).get("device") or {}).get("udid")
    b = Backup(root, case.working)
    job.step("password", label="Find the backup password", status="running")
    pw, src = "", "not encrypted"
    if b.encrypted:
        if search:
            job.add_log("Looking for earlier Orchard cases in " + ", ".join(str(x) for x in search) + "…")
        cands = candidates(cases_root, case.folder, typed=typed, udid=udid, extra=search)
        job.add_log(f"Trying {len(cands)} password{'s' if len(cands) != 1 else ''} Orchard knows "
                    "(each takes a few seconds by design).")
        pw, src = find_password(b, cands, job.add_log, progress=lambda p: job.set(p * 0.3, "Trying passwords"))
        if pw is None:
            lib = library_agrees(root, cands)
            if lib:
                raise RuntimeError("The device library opens this backup with one of Orchard's passwords but Orchard's "
                                   "own decryption does not. That is an Orchard bug: please report it with the iOS version.")
            job.step("password", status="error", error="Password not found")
            raise WrongPassword(f"None of the {len(cands)} passwords Orchard knows unlock this backup. The case that "
                                "set it may be on another drive: run python -m orchard reindex <case folder> --search C:\\ "
                                "--search F:\\ , or enter the backup password if you know it.")
    job.step("password", status="done", summary=src)
    case.audit.append("backup.password_found", {"source": src}, actor=examiner)
    from .diagnose import leftover_passwords
    if pw and pw in [d["password"] for d in leftover_passwords(cases_root, udid, extra=search)]:
        job.add_log("This is a temporary password Orchard set earlier, and it is still turned on on the iPhone. "
                    "Connect and unlock the phone and run: python -m orchard unset-password", "warning")
    job.step("index", label="Parse and index", status="running")
    counts = ingest(case, b, progress=lambda p, m: (job.step("index", progress=p), job.set(0.3 + p * 0.7, m)))
    job.step("index", status="done", summary=f"{counts['messages']:,} messages")
    meta = case.load_meta()
    ev = meta.get("evidence") or {}
    meta["evidence"] = ev
    ev["backup_root"], ev["encrypted"] = str(root), b.encrypted
    oc = ev.get("outcome")
    if oc:
        oc.setdefault("steps", {})["index"] = {"ok": True, "error": None, "hint": ""}
        oc["ok"] = all(v.get("ok") for v in oc["steps"].values())
    case.save_meta(meta)
    if pw:
        _remember_password(case, pw)
    case.audit.append("case.reindexed", {"backup_root": str(root), "password_source": src,
                                         "counts": {k: v for k, v in counts.items() if isinstance(v, int)}},
                      actor=examiner)
    job.set(1.0, "Indexed")
    return {"case": str(case.folder), "counts": counts, "password_source": src}


# ------------------------------------------------------------------------------------------------
# Updating a case's backup without starting again
# ------------------------------------------------------------------------------------------------
UPDATE_STEPS = [("prepare", "Check the case and the iPhone"), ("seed", "Prepare the previous backup for comparison"),
                ("backup", "Incremental backup (only what changed)"), ("verify", "Prove the original backup is unchanged"),
                ("hash", "Hash the new evidence"), ("index", "Parse and index the updated backup")]


def _orchard_password(pw: str | None) -> bool:
    import re
    return bool(pw and re.fullmatch(r"orchard-[0-9a-f]{8}", pw))


def update_backup(job, device, case: Case, cases_root, password: str | None = None, examiner: str = "examiner") -> dict:
    """Bring a case's backup up to date with an incremental backup, then re-index from it.

    The phone only sends what changed since the previous backup (for example WhatsApp's chat database
    once its end-to-end encrypted chat backup is turned off), when the folder it backs up into holds
    that previous backup in full. Orchard gives it one made of hard links to the original files,
    guarded so that no write can reach them (see device/linkguard.py), and proves afterwards that
    the original backup is byte-for-byte what it was.
    """
    import os
    from .backup.crypto import WrongPassword
    from .device import linkguard
    from .passwords import candidates, find_password
    for sid, label in UPDATE_STEPS:
        job.step(sid, label=label, status="pending")
    t_all = time.time()

    def run(sid, fn):
        job.step(sid, status="running", started=now_iso())
        t0 = time.time()
        try:
            out = fn()
        except Exception as e:
            job.step(sid, status="error", error=f"{type(e).__name__}: {e}", hint=explain(str(e)), finished=now_iso())
            case.audit.append(f"acquisition.backup_update.{sid}.failed", {"error": str(e)}, actor=examiner)
            raise
        job.step(sid, status="done", finished=now_iso(), elapsed=round(time.time() - t0, 1),
                 summary=(out or {}).get("summary") if isinstance(out, dict) else None)
        return out

    acq = case.folder / "acquisition"
    ctx: dict = {}

    def prepare():
        old = find_backup_root(case)
        if not old:
            raise FileNotFoundError("This case has no backup to update. Acquire with Encrypted backup ticked.")
        b = Backup(old, case.working)
        pw = ""
        if b.encrypted:
            cands = candidates(cases_root, case.folder, typed=password)
            pw, src = find_password(b, cands, job.add_log)
            if pw is None:
                raise WrongPassword("The previous backup's password is needed: enter it, or run reindex first.")
        info = device.info()
        old_udid = (b.info or {}).get("Unique Identifier") or old.name
        if info.get("udid") and old_udid and info["udid"].upper() != str(old_udid).upper():
            raise ValueError(f"This is a different iPhone ({info['udid']}); the case backup is from {old_udid}.")
        unlock = getattr(device, "ensure_unlocked", None)
        if unlock:
            unlock(lambda m, l="info": job.add_log(m, l), UNLOCK_WAIT)
        if not getattr(device, "supports_incremental_update", lambda: False)():
            raise RuntimeError("The installed pymobiledevice3 cannot filter received files, which Orchard needs to keep "
                               "the original backup safe. Update it: python -m pip install -U pymobiledevice3")
        ctx.update(old=old, pw=pw, info=info, encrypted=b.encrypted,
                   will_encrypt=bool(info.get("will_encrypt")))
        case.audit.append("acquisition.backup_update.started", {
            "previous_backup": str(old), "device": {k: info.get(k) for k in ("udid", "product_type", "ios_version", "build")},
            "device_encrypts_backups": ctx["will_encrypt"]}, actor=examiner)
        return {"summary": f"{info.get('device_name') or 'iPhone'} · iOS {info.get('ios_version') or '?'}"}

    def seed():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        parent = acq / f"backup_update_{stamp}"
        dest = parent / ctx["old"].name
        free = free_space(acq)
        size = sum(f.stat().st_size for f in ctx["old"].rglob("*") if f.is_file())
        probe_src, probe_dst = parent / ".link-test-src", parent / ".link-test-dst"
        parent.mkdir(parents=True, exist_ok=True)
        probe_src.write_bytes(b"x")
        linkable = True
        try:
            os.link(ctx["old"] / "Manifest.plist", probe_dst)
        except OSError:
            linkable = False
        finally:
            for p in (probe_src, probe_dst):
                p.unlink(missing_ok=True)
        if not linkable and free < size + DISK_RESERVE:
            raise DiskFull(acq, free, "Preparing the comparison copy stopped")
        job.add_log("Linking the previous backup into the new folder (no copy, no extra space)." if linkable
                    else f"This drive cannot hard-link files; copying the previous backup ({human_size(size)}).")
        if linkable and free < size + DISK_RESERVE:
            job.add_log(f"Only {human_size(free)} free. If the iPhone decides to send everything rather than what "
                        "changed, the drive may run short; Orchard stops safely before it fills.", "warning")
        r = linkguard.seed(ctx["old"], dest, progress=lambda p: job.step("seed", progress=p))
        ctx.update(parent=parent, dest=dest, seed=r)
        case.audit.append("acquisition.backup_update.seeded", {"folder": str(dest), "linked": r["linked"],
                                                               "copied": r["copied"]}, actor=examiner)
        return {"summary": f"{r['files']:,} files ({r['linked']:,} linked, {r['copied']} copied)"}

    def backup():
        received = []
        set_pw = bool(ctx["encrypted"]) and not ctx["will_encrypt"]
        if ctx["encrypted"] and set_pw:
            case.audit.append("device.temporary_backup_password", {"password": ctx["pw"], "reason":
                              "Match the previous encrypted backup so the iPhone can send only what changed",
                              "will_be_removed": True}, actor=examiner)
        prog = lambda p: job.step("backup", progress=max(0.0, min(1.0, p)))  # noqa: E731
        try:
            def got(fn, dn):
                received.append(fn)
                job.step("backup", received=len(received), note=f"{len(received):,} file{'s' if len(received) != 1 else ''} "
                                                               f"received so far")
            job.step("backup", note="The iPhone is comparing its files with the previous backup. It reports no "
                                    "progress in this phase; it can take several minutes.")
            device.backup_update(ctx["parent"], ctx["pw"], set_pw, lambda m, l="info": job.add_log(m, l), prog,
                                 on_file=got)
        finally:
            # leave backup encryption the way it was before Orchard: off, when the password is Orchard's own
            if ctx["encrypted"] and (set_pw or _orchard_password(ctx["pw"])):
                remover = getattr(device, "remove_backup_password", None)
                ok = remover(ctx["pw"], lambda m, l="info": job.add_log(m, l)) if remover else True
                job.add_log("Backup encryption turned off again on the iPhone, as it was before Orchard." if ok else
                            f"Could not turn backup encryption off again. Run: python -m orchard unset-password "
                            f"(password {ctx['pw']}).", "action" if ok else "error")
                case.audit.append("device.temporary_backup_password_removed" if ok else
                                  "device.temporary_backup_password_not_removed", {"password": ctx["pw"]}, actor=examiner)
        ctx["received"] = received
        case.audit.append("acquisition.backup_update.received", {"files": len(received),
                                                                 "sample": received[:50]}, actor=examiner)
        total = ctx["seed"]["files"]
        return {"summary": f"{len(received):,} file{'s' if len(received) != 1 else ''} sent by the iPhone"
                           + (f" (of {total:,})" if total else "")}

    def verify():
        changed = linkguard.verify_unchanged(ctx["old"], ctx["seed"]["snapshot"])
        if changed:
            case.audit.append("acquisition.backup_update.ORIGINAL_CHANGED", {"files": changed[:200]}, actor=examiner)
            raise RuntimeError(f"{len(changed)} file(s) of the original backup changed during the update: "
                               f"{changed[:3]}. Stop and preserve both folders.")
        con = case.connect()
        try:
            known = {r[0]: r[3] for r in con.execute("SELECT path, size, md5, sha256 FROM evidence_hashes")}
        finally:
            con.close()
        old_rel = ctx["old"].relative_to(acq).as_posix()
        rewritten, rechecked, mismatched = [], 0, []
        for rel in ctx["seed"]["snapshot"]:
            a, b = ctx["old"] / rel, ctx["dest"] / rel
            try:
                same = os.path.samefile(a, b)
            except OSError:
                same = False
            if not same:
                rewritten.append(rel)
                k = known.get(f"{old_rel}/{rel}")
                if k:
                    rechecked += 1
                    if hash_file(a)["sha256"] != k:
                        mismatched.append(rel)
        if mismatched:
            case.audit.append("acquisition.backup_update.ORIGINAL_CHANGED", {"files": mismatched}, actor=examiner)
            raise RuntimeError(f"Original files no longer match their first-acquisition hashes: {mismatched[:3]}")
        b2 = Backup(ctx["dest"], case.working)
        if b2.encrypted:
            try:
                b2.keybag.unlock(ctx["pw"])
            except WrongPassword:
                raise WrongPassword("The updated backup uses a different password from the previous one. Enter the "
                                    "iPhone's backup password and run the update again.")
        case.audit.append("acquisition.backup_update.original_verified", {
            "files_checked": len(ctx["seed"]["snapshot"]), "rehashed_against_first_acquisition": rechecked,
            "result": "unchanged"}, actor=examiner)
        ctx["rewritten"] = rewritten
        return {"summary": f"{len(ctx['seed']['snapshot']):,} files unchanged; {rechecked} re-hashed and matching"}

    def hashing():
        con = case.connect()
        try:
            known = {r[0]: (r[1], r[2], r[3]) for r in con.execute("SELECT path, size, md5, sha256 FROM evidence_hashes")}
        finally:
            con.close()
        old_rel, new_rel = ctx["old"].relative_to(acq).as_posix(), ctx["dest"].relative_to(acq).as_posix()
        reuse = 0
        for rel in ctx["seed"]["snapshot"]:
            try:
                if os.path.samefile(ctx["old"] / rel, ctx["dest"] / rel) and f"{old_rel}/{rel}" in known:
                    known[f"{new_rel}/{rel}"] = known[f"{old_rel}/{rel}"]  # the same file on disk: same hash
                    reuse += 1
            except OSError:
                pass
        r = case.hash_evidence(acq, progress=lambda p, m=None: job.step("hash", progress=p), known=known)
        case.audit.append("evidence.hashed", {"root": str(acq), "files": r["files"], "digest": r["digest"],
                                              "reused": r.get("reused")}, actor="orchard")
        return {"summary": f"{r['files']:,} files; {r['files'] - (r.get('reused') or 0):,} read and hashed"}

    def index():
        b2 = Backup(ctx["dest"], case.working)
        if b2.encrypted:
            b2.unlock(ctx["pw"])
        counts = ingest(case, b2, progress=lambda p, m: (job.step("index", progress=p), job.set(None, m)))
        meta = case.load_meta()
        ev = meta.get("evidence") or {}
        meta["evidence"] = ev
        ev.setdefault("backups", [{"root": str(ctx["old"]), "role": "first acquisition"}])
        ev["backups"].append({"root": str(ctx["dest"]), "role": "incremental update", "created": now_iso(),
                              "files_received": len(ctx["received"])})
        ev["backup_root"], ev["encrypted"] = str(ctx["dest"]), b2.encrypted
        oc = ev.get("outcome")
        if oc:
            oc.setdefault("steps", {})["index"] = {"ok": True, "error": None, "hint": ""}
            oc["ok"] = all(v.get("ok") for v in oc["steps"].values())
        case.save_meta(meta)
        if ctx["pw"]:
            _remember_password(case, ctx["pw"])
        ctx["counts"] = counts
        return {"summary": f"{counts.get('messages', 0):,} messages"}

    for sid, fn in (("prepare", prepare), ("seed", seed), ("backup", backup), ("verify", verify), ("hash", hashing),
                    ("index", index)):
        run(sid, fn)
        job.set(sum(1 for s in job.steps if s["status"] == "done") / len(UPDATE_STEPS))
    from .parsers import whatsapp as wa_parser
    b2 = Backup(ctx["dest"], case.working)
    if b2.encrypted:
        b2.unlock(ctx["pw"])
    chats = [r for r in wa_parser.scan(b2) if r["messages"] is not None]
    wa_note = (f"WhatsApp chats are now in the case: {max(r['messages'] for r in chats):,} messages."
               if chats else "WhatsApp's chat database is still not in the backup. Check that WhatsApp's end-to-end "
                             "encrypted chat backup is off, open WhatsApp once, then update again.")
    job.add_log(wa_note, "action" if chats else "warning")
    case.audit.append("acquisition.backup_update.finished", {
        "files_received": len(ctx["received"]), "seconds": round(time.time() - t_all, 1),
        "whatsapp_chats": bool(chats)}, actor=examiner)
    job.set(1.0, "Backup updated")
    return {"ok": True, "case": str(case.folder), "counts": ctx["counts"], "received": len(ctx["received"]),
            "whatsapp": bool(chats), "whatsapp_note": wa_note, "seconds": round(time.time() - t_all, 1)}
