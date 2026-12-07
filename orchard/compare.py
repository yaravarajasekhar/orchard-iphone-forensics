"""Compare two backups of the same phone: files added, removed and changed, and rows that were in the older
backup's messages, WhatsApp and call-history databases but are missing from the newer one (deleted between
the two backups or seizures).

The other backup is another Orchard case of the same device (matched by UDID) or a backup folder. Its
files are decrypted into this case's working folder (CASE/working/compare/...); evidence is only read.
Each comparison is saved as CASE/compare/compare-<time>.json, hashed, and written to the audit log.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

from .backup.reader import Backup
from .parsers.common import decode_attributed_body
from .util import mac_to_unix, now_iso, open_sqlite_working, safe_component

LIST_LIMIT = 5000

DATABASES = [
    {"id": "sms", "label": "Messages (iMessage, SMS, RCS)", "domain": "HomeDomain", "path": "Library/SMS/sms.db",
     "table": "message", "pk": "ROWID", "time": "date",
     "cols": ["date", "handle_id", "is_from_me", "service", "text", "attributedBody"], "compare": ["text", "attributedBody", "date"]},
    {"id": "whatsapp", "label": "WhatsApp messages", "locate": ("ChatStorage.sqlite", "whatsapp"), "table": "ZWAMESSAGE",
     "pk": "Z_PK", "time": "ZMESSAGEDATE", "cols": ["ZMESSAGEDATE", "ZCHATSESSION", "ZFROMJID", "ZTOJID", "ZISFROMME", "ZTEXT"],
     "compare": ["ZTEXT", "ZMESSAGEDATE"]},
    {"id": "calls", "label": "Call history", "domain": "HomeDomain", "path": "Library/CallHistoryDB/CallHistory.storedata",
     "table": "ZCALLRECORD", "pk": "Z_PK", "time": "ZDATE",
     "cols": ["ZDATE", "ZADDRESS", "ZDURATION", "ZORIGINATED", "ZANSWERED", "ZSERVICE_PROVIDER"], "compare": ["ZADDRESS", "ZDATE", "ZDURATION"]},
]


def case_udid(folder: Path) -> str | None:
    try:
        m = json.loads((folder / "case.json").read_text(encoding="utf-8"))
        u = ((m.get("evidence") or {}).get("device") or {}).get("udid")
        if u:
            return u
    except (OSError, ValueError):
        pass
    db = folder / "case.db"
    if db.exists():
        try:
            con = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
            try:
                r = con.execute("SELECT value FROM meta WHERE key='device.udid'").fetchone()
                return json.loads(r[0]) if r and r[0] else None
            finally:
                con.close()
        except sqlite3.Error:
            return None
    return None


def case_backup_root(folder: Path) -> Path | None:
    try:
        m = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    root = ((m.get("evidence") or {}).get("backup_root"))
    if root and Path(root).exists():
        return Path(root)
    base = folder / "acquisition" / "backup"
    if base.is_dir():
        for p in sorted(base.rglob("Manifest.plist")):
            return p.parent
    return None


def same_phone_cases(roots: list[Path], udid: str, exclude: Path) -> list[dict]:
    out = []
    for root in roots:
        if not root.is_dir():
            continue
        for p in sorted(root.iterdir(), reverse=True):
            if not (p / "case.json").exists() or p.resolve() == exclude.resolve():
                continue
            if case_udid(p) != udid:
                continue
            try:
                m = json.loads((p / "case.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                m = {}
            br = case_backup_root(p)
            out.append({"folder": str(p), "name": p.name, "case_number": m.get("case_number"), "exhibit": m.get("exhibit"),
                        "created": m.get("created"), "backup_root": str(br) if br else None,
                        "last_backup": _last_backup(br), "indexed": (p / "case.db").exists()})
    return out


def _last_backup(root: Path | None):
    if not root:
        return None
    try:
        import plistlib
        with open(root / "Info.plist", "rb") as f:
            v = plistlib.load(f).get("Last Backup Date")
        return v.timestamp() if hasattr(v, "timestamp") else None
    except Exception:
        return None


def _files(b: Backup) -> dict:
    out = {}
    for bf in b.iter_files():
        if bf.is_file:
            out[(bf.domain, bf.relative_path)] = (bf.size, bf.mtime)
    return out


def _db_rows(b: Backup, spec: dict) -> tuple[dict | None, str | None]:
    if "locate" in spec:
        bf = b.locate_db(*spec["locate"])
    else:
        bf = b.find(spec["domain"], spec["path"])
    if not bf:
        return None, None
    con = open_sqlite_working(b.extract_sqlite(bf))
    try:
        have = {r[1] for r in con.execute(f"PRAGMA table_info({spec['table']})")}
        if not have:
            return None, f"{bf.domain}/{bf.relative_path}"
        cols = [c for c in spec["cols"] if c in have]
        rows = {}
        for r in con.execute(f"SELECT {spec['pk']} AS pk, {', '.join(cols)} FROM {spec['table']}"):
            d = {c: r[c] for c in cols}
            if "attributedBody" in d:
                if not d.get("text"):
                    d["text"] = decode_attributed_body(d.get("attributedBody"))
                d["attributedBody"] = hashlib.sha256(d["attributedBody"]).hexdigest()[:16] if d["attributedBody"] else None
            rows[r["pk"]] = d
        return rows, f"{bf.domain}/{bf.relative_path}"
    finally:
        con.close()


def _show(spec, pk, d) -> dict:
    t = d.get(spec["time"])
    return {"pk": pk, "ts": mac_to_unix(t), "values": {k: (v.hex()[:64] if isinstance(v, bytes) else v)
                                                      for k, v in d.items() if k != "attributedBody"}}


def compare(case, this_backup: Backup, other_root: Path, other_password: str | None, other_label: str,
            progress=None, actor="examiner") -> dict:
    t0 = time.time()
    work = case.working / "compare" / safe_component(other_root.name + "-" + hashlib.sha1(str(other_root).encode()).hexdigest()[:8])
    other = Backup(other_root, work)
    other.unlock(other_password)
    u1 = this_backup.device_summary().get("udid")
    u2 = other.device_summary().get("udid")
    if u1 and u2 and u1 != u2:
        raise ValueError(f"The other backup is of a different phone (UDID {u2}, this case {u1}).")
    t_this = this_backup.device_summary().get("last_backup")
    t_other = other.device_summary().get("last_backup")
    this_is_newer = (t_this or 0) >= (t_other or 0)
    older, newer = (other, this_backup) if this_is_newer else (this_backup, other)
    if progress:
        progress(0.1, "Listing the files of both backups")
    fo, fn = _files(older), _files(newer)
    added = sorted(set(fn) - set(fo))
    removed = sorted(set(fo) - set(fn))
    changed = sorted(k for k in set(fo) & set(fn) if fo[k] != fn[k])
    res = {"built_at": now_iso(), "udid": u1 or u2,
           "this": {"label": "This case", "backup_root": str(this_backup.root), "last_backup": t_this, "role": "newer" if this_is_newer else "older"},
           "other": {"label": other_label, "backup_root": str(other_root), "last_backup": t_other, "role": "older" if this_is_newer else "newer"},
           "files": {"older_count": len(fo), "newer_count": len(fn), "added": len(added), "removed": len(removed),
                     "changed": len(changed),
                     "added_list": [{"domain": d, "path": p, "size": fn[(d, p)][0]} for d, p in added[:LIST_LIMIT]],
                     "removed_list": [{"domain": d, "path": p, "size": fo[(d, p)][0], "mtime": fo[(d, p)][1]} for d, p in removed[:LIST_LIMIT]],
                     "changed_list": [{"domain": d, "path": p, "older_size": fo[(d, p)][0], "newer_size": fn[(d, p)][0],
                                       "older_mtime": fo[(d, p)][1], "newer_mtime": fn[(d, p)][1]} for d, p in changed[:LIST_LIMIT]],
                     "note": "Changed means the size or the modification time recorded in the backup manifest differs."},
           "databases": []}
    for i, spec in enumerate(DATABASES):
        if progress:
            progress(0.3 + 0.6 * i / len(DATABASES), f"Comparing {spec['label'].lower()}")
        try:
            ro, po = _db_rows(older, spec)
            rn, pn = _db_rows(newer, spec)
        except Exception as e:
            res["databases"].append({"id": spec["id"], "label": spec["label"], "error": f"{type(e).__name__}: {e}"})
            continue
        if ro is None or rn is None:
            res["databases"].append({"id": spec["id"], "label": spec["label"], "older_path": po, "newer_path": pn,
                                     "error": "Not in " + ("either backup" if ro is None and rn is None else
                                                           "the older backup" if ro is None else "the newer backup") + "."})
            continue
        missing = sorted(set(ro) - set(rn))
        new = sorted(set(rn) - set(ro))
        cmp_cols = [c for c in spec["compare"] if c in next(iter(ro.values()), {})]
        diff = sorted(k for k in set(ro) & set(rn) if [ro[k].get(c) for c in cmp_cols] != [rn[k].get(c) for c in cmp_cols])
        res["databases"].append({
            "id": spec["id"], "label": spec["label"], "table": spec["table"], "pk": spec["pk"],
            "older_path": po, "newer_path": pn, "older_rows": len(ro), "newer_rows": len(rn),
            "missing": len(missing), "added": len(new), "changed": len(diff),
            "missing_list": [_show(spec, k, ro[k]) for k in missing[:LIST_LIMIT]],
            "changed_list": [{"pk": k, "older": _show(spec, k, ro[k]), "newer": _show(spec, k, rn[k])} for k in diff[:LIST_LIMIT]],
            "time_note": "Times read as Mac absolute time, as Orchard's parsers do for this table."})
    res["seconds"] = round(time.time() - t0, 2)
    out_dir = case.folder / "compare"
    out_dir.mkdir(exist_ok=True)
    path = out_dir / f"compare-{time.strftime('%Y%m%d-%H%M%S')}.json"
    data = json.dumps(res, indent=1, ensure_ascii=False, default=str).encode("utf-8")
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    case.audit.append("backups.compared", {
        "other": other_label, "other_backup_root": str(other_root), "udid": res["udid"], "file": path.name,
        "sha256": digest, "files": {k: res["files"][k] for k in ("added", "removed", "changed")},
        "rows_missing": {d["id"]: d.get("missing") for d in res["databases"]}}, actor=actor)
    res["file"] = path.name
    res["sha256"] = digest
    return res


def latest(case) -> dict | None:
    d = case.folder / "compare"
    if not d.is_dir():
        return None
    files = sorted(d.glob("compare-*.json"))
    if not files:
        return None
    data = files[-1].read_bytes()
    res = json.loads(data)
    res["file"] = files[-1].name
    res["sha256"] = hashlib.sha256(data).hexdigest()
    return res
