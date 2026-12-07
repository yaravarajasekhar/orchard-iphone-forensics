"""HTTP routes of the case-review features (keyword lists, people, map). Registered by server.make_handler."""
from __future__ import annotations

import base64
import binascii
import re
import urllib.parse

from . import geo, keywords, people

MAX_LIST_BYTES = 5 * 1024 * 1024
EXPORT_TYPES = {"csv": "text/csv; charset=utf-8", "kml": "application/vnd.google-earth.kml+xml",
                "geojson": "application/geo+json"}


def routes(state, ApiError) -> list:
    """(method, compiled regex, handler) tuples in the form server.ROUTES uses."""

    def q(fn, *a):
        con = state.con()
        try:
            return fn(con, *a)
        except KeyError:
            raise ApiError(404, "That keyword list or term no longer exists.")
        finally:
            con.close()

    def store():
        try:
            return state.wa()
        except ApiError:
            return None

    # ------------------------------------------------------------ keywords
    def kw_lists(h, qs):
        h._json({"items": q(keywords.lists)})

    def kw_import(h, qs):
        b = h._body()
        try:
            data = base64.b64decode(b.get("data") or "", validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "The list file could not be read. Choose it again.")
        if len(data) > MAX_LIST_BYTES:
            raise ApiError(413, "The list file is larger than 5 MB. Split it into smaller lists.")
        case = state.case

        def work(con):
            try:
                made = keywords.import_list(case, con, b.get("name") or "", b.get("file_name") or "", data)
            except keywords.ListError as e:
                raise ApiError(400, str(e))
            return {"list": made, "run": keywords.run(case, con, made["id"])}
        h._json(q(work))

    def kw_one(h, qs, lid):
        lid = int(lid)

        def work(con):
            lst = next((x for x in keywords.lists(con) if x["id"] == lid), None)
            if not lst:
                raise KeyError(lid)
            return {"list": lst, "terms": keywords.terms(con, lid)}
        h._json(q(work))

    def kw_run(h, qs, lid):
        h._json(q(lambda con: keywords.run(state.case, con, int(lid))))

    def kw_hits(h, qs, tid):
        h._json(q(keywords.hits, int(tid), int(qs.get("offset") or 0), int(qs.get("limit") or 200)))

    def kw_export(h, qs, lid):
        h._json(q(lambda con: keywords.export_csv(state.case, con, int(lid))))

    def kw_delete(h, qs, lid):
        q(lambda con: keywords.delete(state.case, con, int(lid)))
        h._json({"ok": True})

    # -------------------------------------------------------------- people
    def ppl_list(h, qs):
        st = store()
        h._json(q(lambda con: people.listing(con, st, qs.get("q"))))

    def ppl_one(h, qs):
        st = store()
        d = q(lambda con: people.detail(con, st, qs.get("id") or ""))
        if not d:
            raise ApiError(404, "That person is not in this case any more. The case may have been indexed again.")
        h._json(d)

    # ----------------------------------------------------------------- map
    def map_points(h, qs):
        h._json(q(geo.points))

    def map_export(h, qs):
        fmt = (h._body().get("format") or "").lower()
        h._json(q(lambda con: geo.export(state.case, con, fmt)))

    # ------------------------------------------------------------- exports
    def export_file(h, qs, name):
        if not state.case:
            raise ApiError(409, "No case is open.")
        base = (state.case.folder / "exports").resolve()
        p = (base / urllib.parse.unquote(name)).resolve()
        ext = p.suffix.lstrip(".").lower()
        if base not in p.parents or not p.is_file() or ext not in EXPORT_TYPES:
            raise ApiError(404, "No such export.")
        h._send(200, p.read_bytes(), EXPORT_TYPES[ext],
                {"Content-Disposition": 'attachment; filename="%s"' % p.name.replace('"', "")})

    rx = re.compile
    return [
        ("GET", rx(r"/api/case/keywords"), kw_lists),
        ("POST", rx(r"/api/case/keywords"), kw_import),
        ("GET", rx(r"/api/case/keywords/(\d+)"), kw_one),
        ("POST", rx(r"/api/case/keywords/(\d+)/run"), kw_run),
        ("POST", rx(r"/api/case/keywords/(\d+)/export"), kw_export),
        ("DELETE", rx(r"/api/case/keywords/(\d+)"), kw_delete),
        ("GET", rx(r"/api/case/keywords/term/(\d+)"), kw_hits),
        ("GET", rx(r"/api/case/people"), ppl_list),
        ("GET", rx(r"/api/case/person"), ppl_one),
        ("GET", rx(r"/api/case/map"), map_points),
        ("POST", rx(r"/api/case/map/export"), map_export),
        ("GET", rx(r"/api/export/review/([^/]+)"), export_file),
    ]
