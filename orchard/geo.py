"""Location points already in the case index, for the map page and KML / GeoJSON exports.

Sources: any record of the other iOS artifacts (case.db `items`) whose parser stored a latitude and longitude
(today Photos and Calendar events), and locations shared in messages (`messages.extra.location`, today WhatsApp).
Coordinates are shown as stored; values outside -90..90 / -180..180 are left out and counted.
No map tiles are used: Orchard makes no network requests for this.
"""
from __future__ import annotations

import json
import xml.sax.saxutils as sx

from . import queries, review


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None  # NaN


def points(con) -> dict:
    out, invalid = [], 0
    by_source: dict[str, int] = {}

    def add(p):
        nonlocal invalid
        if p["lat"] is None or p["lon"] is None:
            return
        if not (-90 <= p["lat"] <= 90 and -180 <= p["lon"] <= 180):
            invalid += 1
            return
        out.append(p)
        by_source[p["source"]] = by_source.get(p["source"], 0) + 1

    if queries.has_items(con):
        for r in con.execute("SELECT id, kind, ts, ts_label, title, data, src_table, src_rowid, source_id FROM items "
                             "WHERE data LIKE '%\"latitude\"%' AND data LIKE '%\"longitude\"%'"):
            d = json.loads(r["data"] or "{}")
            label = d.get("location") or d.get("address") or None
            add({"source": queries.ITEM_KINDS.get(r["kind"], r["kind"]), "ref_kind": "item", "ref": r["id"],
                 "kind": r["kind"], "lat": _num(d.get("latitude")), "lon": _num(d.get("longitude")),
                 "ts": r["ts"], "ts_label": r["ts_label"], "title": r["title"], "place": label,
                 "src_table": r["src_table"], "src_rowid": r["src_rowid"], "source_id": r["source_id"]})
    for r in con.execute("SELECT m.id, m.conv_id, m.app, m.ts, m.direction, m.sender_name, m.extra, m.src_table, "
                         "m.src_rowid, m.source_id, c.title AS conv_title FROM messages m "
                         "LEFT JOIN conversations c ON c.id = m.conv_id WHERE m.extra LIKE '%\"location\"%'"):
        loc = (json.loads(r["extra"] or "{}") or {}).get("location") or {}
        if not isinstance(loc, dict):
            continue
        who = "Device owner" if r["direction"] == "out" else (r["sender_name"] or "")
        add({"source": f"{r['app']} location", "ref_kind": "message", "ref": r["id"], "conv_id": r["conv_id"],
             "kind": "message", "lat": _num(loc.get("lat")), "lon": _num(loc.get("lon")), "ts": r["ts"],
             "ts_label": "Sent", "title": loc.get("title") or "Shared location",
             "place": f"{r['conv_title'] or ''} · {who}".strip(" ·"),
             "src_table": r["src_table"], "src_rowid": r["src_rowid"], "source_id": r["source_id"]})
    out.sort(key=lambda p: (p["ts"] is None, p["ts"] or 0))
    for i, p in enumerate(out, 1):
        p["n"] = i
    srcs = {r["id"]: r for r in con.execute("SELECT id, domain, path FROM sources")}
    for p in out:
        s = srcs.get(p.pop("source_id"))
        p["src_file"] = f"{s['domain']}/{s['path']}" if s else None
    wifi = con.execute("SELECT COUNT(*) FROM items WHERE kind='wifi_network'").fetchone()[0] if queries.has_items(con) else 0
    return {"items": out, "by_source": by_source, "invalid": invalid, "wifi_networks": wifi}


def _desc(p) -> str:
    parts = [p["source"], f"{p['ts_label'] or 'Time'}: {review.utc(p['ts']) or 'not stored'}"
             + (f" ({review.ist(p['ts'])})" if p["ts"] is not None else "")]
    if p.get("place"):
        parts.append(p["place"])
    parts.append(f"Source: {p.get('src_file') or '—'}, table {p.get('src_table')}, row {p.get('src_rowid')}")
    return "\n".join(parts)


def kml(pts: list[dict], title: str) -> bytes:
    e = sx.escape
    out = ['<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>',
           f"<name>{e(title)}</name>"]
    for p in pts:
        out.append(f"<Placemark><name>{e(str(p['n']))}. {e(p['title'] or '')}</name>"
                   f"<description>{e(_desc(p))}</description>"
                   + (f"<TimeStamp><when>{e(review.utc(p['ts']).replace(' UTC', 'Z').replace(' ', 'T'))}</when></TimeStamp>"
                      if p["ts"] is not None else "")
                   + f"<Point><coordinates>{p['lon']!r},{p['lat']!r}</coordinates></Point></Placemark>")
    out.append("</Document></kml>\n")
    return "".join(out).encode("utf-8")


def geojson(pts: list[dict], title: str) -> bytes:
    feats = [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [p["lon"], p["lat"]]},
              "properties": {"n": p["n"], "source": p["source"], "title": p["title"], "place": p.get("place"),
                             "time_label": p["ts_label"], "time_utc": review.utc(p["ts"]), "time_ist": review.ist(p["ts"]),
                             "source_file": p.get("src_file"), "source_table": p.get("src_table"),
                             "source_row": p.get("src_rowid"), "record": f"{p['ref_kind']} {p['ref']}"}}
             for p in pts]
    return json.dumps({"type": "FeatureCollection", "name": title, "features": feats}, ensure_ascii=False,
                      indent=1).encode("utf-8")


def export(case, con, fmt: str) -> dict:
    pts = points(con)["items"]
    meta = case.load_meta()
    title = f"Case {meta.get('case_number') or ''} locations".replace("  ", " ")
    if fmt == "kml":
        data, ext = kml(pts, title), "kml"
    elif fmt == "geojson":
        data, ext = geojson(pts, title), "geojson"
    else:
        raise ValueError("Choose KML or GeoJSON.")
    return review.write_export(case, "locations", ext, data, "map.exported", {"format": fmt, "points": len(pts)})
