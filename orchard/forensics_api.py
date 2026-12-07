"""HTTP routes for the spyware checks, keychain summary, recovered SQLite records, backup comparison and
sysdiagnose pages. Registered by server.make_handler via `routes(state, ApiError, case_roots)`."""
from __future__ import annotations

import base64
import re
from pathlib import Path

from . import carve, compare, ioc, keychain, sysdiag


def routes(state, ApiError, case_roots) -> list:
    def case():
        if not state.case:
            raise ApiError(409, "No case is open.")
        return state.case

    def examiner():
        return (state.case.load_meta() or {}).get("examiner") or "examiner"

    # ------------------------------------------------------------ spyware
    def r_ioc(h, qs):
        c = case()
        con = state.con()
        try:
            res = {"last_run": ioc.last_run(con), "findings": ioc.findings(con)}
        finally:
            con.close()
        res["files"] = ioc.bundled_files() + ioc.imported_files(c)
        h._json(res)

    def r_ioc_run(h, qs):
        c, bk, who = case(), state.backup, examiner()
        h._body()  # read the request body, or it is taken as the start of the next request

        def work(job):
            res = ioc.run(c, bk, lambda f, m: job.set(f, m), actor=who, cancel=job.cancel)
            n = res["counts"]
            job.set(1.0, f"{n['critical']} indicator match(es), {n['high']} sign(s) of tampering, {n['medium']} lead(s)")
            return res
        h._json({"job": state.jobs.start("ioc", "Spyware checks", work).id})

    def r_ioc_import(h, qs):
        b = h._body()
        try:
            data = base64.b64decode(b.get("data") or "", validate=True)
        except ValueError:
            raise ApiError(400, "The file could not be read.")
        if not data:
            raise ApiError(400, "The file is empty.")
        h._json(ioc.import_file(case(), b.get("name") or "indicators.stix2", data, actor=examiner()))

    def r_ioc_remove(h, qs, name):
        from urllib.parse import unquote
        ioc.remove_imported(case(), unquote(name), actor=examiner())
        h._json({"ok": True})

    # ----------------------------------------------------------- keychain
    def r_keychain(h, qs):
        c = case()
        bk = state.backup
        if bk is None:
            h._json({"status": "unavailable"})
            return
        res = keychain.summary(bk)
        if res.get("status") == "ok" and qs.get("first") == "1":
            c.audit.append("keychain.summarised", {"items": res["total"], "recoverable": res["recoverable"],
                                                   "access_groups": len(res["groups"]), "wifi": len(res["wifi"]),
                                                   "web": len(res["web"])}, actor=examiner())
        h._json(res)

    def r_keychain_reveal(h, qs):
        b = h._body()
        ref = str(b.get("ref") or "")
        res = keychain.reveal(state.require_backup(), ref)
        case().audit.append("keychain.revealed", {"ref": ref, "access_group": res["agrp"], "service": res["service"],
                                                  "account": res["account"], "server": res["server"],
                                                  "secret_bytes": res["secret_bytes"]}, actor=examiner())
        h._json(res)

    # ---------------------------------------------------------- recovered
    def r_recovered(h, qs):
        con = state.con()
        try:
            res = {"files": carve.overview(con), "candidates": carve.candidates(con)}
        finally:
            con.close()
        bk = state.backup
        res["defaults"] = [{"label": lbl, "file_id": bf.file_id, "domain": bf.domain, "path": bf.relative_path}
                           for lbl, bf in (carve.default_files(bk) if bk else [])]
        res["backup_available"] = bk is not None
        h._json(res)

    def r_recovered_run(h, qs):
        c, bk, who = case(), state.require_backup(), examiner()
        ids = (h._body().get("file_ids") or [])
        if ids:
            targets = []
            for fid in ids:
                if not re.fullmatch(r"[0-9a-f]{40}", str(fid)):
                    raise ApiError(400, "Bad file id.")
                bf = bk.by_id(fid)
                if not bf or not bf.is_file:
                    raise ApiError(404, "That file is not in the backup.")
                targets.append((bf.relative_path.rsplit("/", 1)[-1], bf))
        else:
            targets = carve.default_files(bk)
        if not targets:
            raise ApiError(400, "None of the usual databases is in this backup. Choose a database.")

        def work(job):
            res = carve.run(c, bk, targets, lambda f, m: job.set(f, m), job.cancel, actor=who)
            n = sum(f.get("records", 0) for f in res["files"])
            job.set(1.0, f"{n:,} record(s) recovered from {len(res['files'])} database(s)")
            return res
        h._json({"job": state.jobs.start("carve", "Recover deleted records", work).id})

    def r_recovered_records(h, qs):
        con = state.con()
        try:
            h._json(carve.records(con, int(qs.get("file") or 0), qs.get("table") or None, qs.get("status") or None,
                                  int(qs.get("offset") or 0), min(500, int(qs.get("limit") or 200))))
        finally:
            con.close()

    # ------------------------------------------------------------ compare
    def _udid():
        con = state.con()
        try:
            r = con.execute("SELECT value FROM meta WHERE key='device.udid'").fetchone()
        finally:
            con.close()
        import json
        return json.loads(r[0]) if r and r[0] else None

    def r_compare(h, qs):
        c = case()
        udid = _udid()
        h._json({"udid": udid, "latest": compare.latest(c), "backup_available": state.backup is not None,
                 "cases": compare.same_phone_cases(case_roots(state), udid, c.folder) if udid else []})

    def r_compare_run(h, qs):
        c, bk, who = case(), state.require_backup(), examiner()
        b = h._body()
        password = (b.get("password") or "").strip() or None
        if b.get("folder"):
            folder = Path(b["folder"])
            if not (folder / "case.json").exists():
                raise ApiError(400, "That folder is not an Orchard case.")
            root = compare.case_backup_root(folder)
            if not root:
                raise ApiError(400, "The backup of that case cannot be found.")
            pw_file = folder / ".backup_password"
            if not password and pw_file.exists():
                password = pw_file.read_text(encoding="utf-8").rstrip("\r\n")
            label = f"Case {folder.name}"
        elif b.get("backup_path"):
            from .backup.reader import locate_backup_root
            root = locate_backup_root(b["backup_path"])
            label = f"Backup folder {root}"
        else:
            raise ApiError(400, "Choose a case or a backup folder to compare with.")

        def work(job):
            res = compare.compare(c, bk, Path(root), password, label, lambda f, m: job.set(f, m), actor=who)
            job.set(1.0, "Comparison finished")
            return {"file": res["file"]}
        h._json({"job": state.jobs.start("compare", "Compare backups", work).id})

    # ------------------------------------------------------------ sysdiag
    def r_sysdiag(h, qs):
        c = case()
        con = state.con()
        try:
            res = sysdiag.overview(con)
        finally:
            con.close()
        res["archives_found"] = [p.relative_to(c.folder).as_posix() for p in sysdiag.archives(c)]
        h._json(res)

    def r_sysdiag_run(h, qs):
        c, who = case(), examiner()
        h._body()  # read the request body, or it is taken as the start of the next request
        if not sysdiag.archives(c):
            raise ApiError(400, "No sysdiagnose was acquired for this case.")

        def work(job):
            res = sysdiag.build(c, lambda f, m: job.set(f, m), actor=who)
            job.set(1.0, f"{res['install_events']:,} install event(s), {res['reboots']} shutdown(s)")
            return res
        h._json({"job": state.jobs.start("sysdiag", "Read the sysdiagnose", work).id})

    import re as _re
    return [
        ("GET", _re.compile(r"/api/case/ioc"), r_ioc),
        ("POST", _re.compile(r"/api/case/ioc/run"), r_ioc_run),
        ("POST", _re.compile(r"/api/case/ioc/import"), r_ioc_import),
        ("DELETE", _re.compile(r"/api/case/ioc/import/([^/]+)"), r_ioc_remove),
        ("GET", _re.compile(r"/api/case/keychain"), r_keychain),
        ("POST", _re.compile(r"/api/case/keychain/reveal"), r_keychain_reveal),
        ("GET", _re.compile(r"/api/case/recovered"), r_recovered),
        ("POST", _re.compile(r"/api/case/recovered"), r_recovered_run),
        ("GET", _re.compile(r"/api/case/recovered/records"), r_recovered_records),
        ("GET", _re.compile(r"/api/case/compare"), r_compare),
        ("POST", _re.compile(r"/api/case/compare"), r_compare_run),
        ("GET", _re.compile(r"/api/case/sysdiag"), r_sysdiag),
        ("POST", _re.compile(r"/api/case/sysdiag"), r_sysdiag_run),
    ]
