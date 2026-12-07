"""HTTP routes of the Export centre (export.py). Registered by server.make_handler."""
from __future__ import annotations

import mimetypes
import os
import re
import subprocess
import sys
import urllib.parse

from . import export, queries

INLINE = {".html", ".htm", ".css", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".pdf", ".mp4", ".m4v", ".mov", ".mp3",
          ".m4a", ".aac", ".opus", ".ogg", ".txt"}
TYPES = {".csv": "text/csv; charset=utf-8", ".kml": "application/vnd.google-earth.kml+xml", ".ics": "text/calendar; charset=utf-8",
         ".vcf": "text/vcard; charset=utf-8", ".json": "application/json; charset=utf-8", ".txt": "text/plain; charset=utf-8",
         ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".opus": "audio/ogg", ".sha256": "text/plain; charset=utf-8",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".zip": "application/zip",
         ".jsonl": "application/x-ndjson; charset=utf-8"}
# Exported pages are evidence views: no scripts, nothing from outside this computer.
PAGE_CSP = ("default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
            "frame-ancestors 'self'; base-uri 'none'; form-action 'none'")


def routes(state, ApiError) -> list:
    def case():
        if not state.case:
            raise ApiError(409, "No case is open.")
        return state.case

    def options(h, qs):
        c = case()
        con = state.con()
        try:
            n = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
            items = queries.has_items(con)
            ik = (lambda kinds: n(f"SELECT COUNT(*) FROM items WHERE kind IN ({','.join('?' * len(kinds))})", *kinds)
                  if items else 0)
            from . import geo
            counts = {"whatsapp": n("SELECT COUNT(*) FROM messages WHERE app LIKE 'WhatsApp%'"),
                      "messages": n("SELECT COUNT(*) FROM messages WHERE app NOT LIKE 'WhatsApp%'"),
                      "calls": n("SELECT COUNT(*) FROM calls"), "contacts": n("SELECT COUNT(*) FROM contacts"),
                      "photos": ik(["photo"]), "locations": len(geo.points(con)["items"]),
                      "web": ik(list(export.WEB_KINDS)), "notes": ik(["note"]), "calendar": ik(list(export.CAL_KINDS)),
                      "other": (n("SELECT COUNT(*) FROM items WHERE kind NOT IN ('photo','note',"
                                  + ",".join(f"'{k}'" for k in export.WEB_KINDS + export.CAL_KINDS) + ")") if items else 0),
                      "bookmarks": n("SELECT COUNT(*) FROM bookmarks")}
            chats = [{"id": r["id"], "app": r["app"], "title": r["title"], "ident": r["ident"], "messages": r["msg_count"],
                      "group": bool(r["is_group"])}
                     for r in con.execute("SELECT id, app, title, ident, msg_count, is_group FROM conversations "
                                          "ORDER BY app LIKE 'WhatsApp%' DESC, last_ts DESC")]
            bcols = {r[1] for r in con.execute("PRAGMA table_info(bookmarks)")}
            tags = ([r[0] or "" for r in con.execute("SELECT DISTINCT tag FROM bookmarks")] if "tag" in bcols else [])
        finally:
            con.close()
        meta = c.load_meta()
        try:
            wa_ok = state.wa().available
        except ApiError:
            wa_ok = False
        try:
            import PIL  # noqa: F401
            pillow = True
        except ImportError:
            pillow = False
        h._json({"scopes": [{"id": k, "label": lab, "count": counts.get(k, 0)} for k, lab in export.SCOPES],
                 "formats": [{"id": k, "label": lab} for k, lab in export.FORMATS],
                 "tz": export.case_tz(meta), "chats": chats, "tags": sorted(tags, key=lambda t: (t == "", t)),
                 "backup": state.backup is not None, "whatsapp": wa_ok, "pillow": pillow,
                 "case": {k: meta.get(k) for k in ("case_number", "exhibit", "examiner")},
                 "folder": str(c.folder / "exports")})

    def start(h, qs):
        c = case()
        b = h._body()
        try:
            export.normalise(b, c.load_meta())  # report a wrong choice now, not as a failed job
        except ValueError as e:
            raise ApiError(400, str(e))
        backup = state.backup
        try:
            st = state.wa()
            st = st if st.available else None
        except ApiError:
            st = None

        def work(job):
            def prog(frac, msg):
                job.set(frac, msg)
            try:
                res = export.run(c, backup, st, b, prog, job.cancel)
            except export.Cancelled:
                raise RuntimeError("Export cancelled. Nothing was kept.")
            job.set(1.0, f"Exported {res['files']:,} files in {res['seconds']} s")
            return res
        job = state.jobs.start("export", "Export", work)
        h._json({"job": job.id})

    def listing(h, qs):
        c = case()
        h._json({"items": export.list_exports(c), "folder": str(c.folder / "exports")})

    def verify(h, qs):
        c = case()
        name = str(h._body().get("name") or "")
        try:
            h._json(export.verify_export(c, name))
        except FileNotFoundError as e:
            raise ApiError(404, str(e))

    def open_folder(h, qs):
        """Show the exports folder, or one export in it, in the computer's file manager."""
        c = case()
        base = (c.folder / "exports")
        base.mkdir(exist_ok=True)
        name = str(h._body().get("name") or "")
        p = (base / name).resolve() if name else base.resolve()
        if p != base.resolve() and base.resolve() not in p.parents:
            raise ApiError(400, "Unknown folder.")
        if not p.is_dir():
            raise ApiError(404, "That export is no longer in the case folder.")
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(p))  # noqa: S606 - a local folder of this case
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(p)])
            else:
                subprocess.Popen(["xdg-open", str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            raise ApiError(500, f"Could not open the folder: {e}")
        h._json({"ok": True, "path": str(p)})

    def get_file(h, qs, rel):
        c = case()
        base = (c.folder / "exports").resolve()
        p = (base / urllib.parse.unquote(rel)).resolve()
        if base not in p.parents or not p.is_file():
            raise ApiError(404, "No such export file.")
        ext = p.suffix.lower()
        ctype = TYPES.get(ext) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        inline = ext in INLINE and not qs.get("download")
        name = re.sub(r'[\r\n"\\]', "", p.name)
        h.send_response(200)
        h.send_header("Content-Type", ctype)
        h.send_header("Content-Length", str(p.stat().st_size))
        h.send_header("Content-Disposition", ("inline" if inline else "attachment") +
                      f"; filename=\"{name.encode('ascii', 'replace').decode()}\"; filename*=UTF-8''{urllib.parse.quote(name)}")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("Cache-Control", "no-store")
        if ext in (".html", ".htm"):
            h.send_header("Content-Security-Policy", PAGE_CSP)
        h.end_headers()
        with open(p, "rb") as f:  # streamed: exports can be many gigabytes
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.wfile.write(chunk)

    rx = re.compile
    return [
        ("GET", rx(r"/api/case/export/options"), options),
        ("POST", rx(r"/api/case/export"), start),
        ("GET", rx(r"/api/case/exports"), listing),
        ("POST", rx(r"/api/case/exports/verify"), verify),
        ("POST", rx(r"/api/case/exports/open"), open_folder),
        ("GET", rx(r"/api/export/f/(.+)"), get_file),
    ]
