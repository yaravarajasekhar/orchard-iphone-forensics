"""Apple Maps history (MapsSync_0.0.1 in the group.com.apple.Maps app group).

Follows iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/mapsSync.py): ZHISTORYITEM rows, ZCREATETIME and
ZMODIFICATIONTIME as Mac absolute time, ZQUERY / ZLOCATIONDISPLAY / ZLATITUDE / ZLONGITUDE where the store has
them, and the entity name for the row's Z_ENT from the store's own Z_PRIMARYKEY table. iLEAPP also decodes
addresses from protobuf blobs (ZMAPITEMSTORAGE, ZROUTEREQUESTSTORAGE); Orchard does not yet, and shows their
size in the raw values.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

FIELDS = {
    "maps_history": [
        ("entity", "Entry type (Z_PRIMARYKEY name for Z_ENT)", "mono"),
        ("query", "Search text (ZQUERY)", None),
        ("display", "Location shown (ZLOCATIONDISPLAY)", None),
        ("latitude", "Latitude", "num"),
        ("longitude", "Longitude", "num"),
        ("modified", "Modified", "time"),
    ],
}


def parse(backup, sink) -> None:
    hits = [bf for bf in backup.search(basename="MapsSync_0.0.1")]
    if not hits:
        sink.artifact("maps", "Maps history", "missing", 0, "The Maps history database is not in this backup.")
        return
    bf = sorted(hits, key=lambda b: (len(b.relative_path), b.domain))[0]
    path = backup.extract_sqlite(bf)
    src = sink.source("maps", bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "ZHISTORYITEM"):
            sink.artifact("maps", "Maps history", "error", 0, "MapsSync_0.0.1 has no ZHISTORYITEM table.")
            return
        names = {}
        if has_table(con, "Z_PRIMARYKEY"):
            names = {r[0]: r[1] for r in con.execute("SELECT Z_ENT, Z_NAME FROM Z_PRIMARYKEY")}
        cols = table_columns(con, "ZHISTORYITEM")
        want = ("Z_PK", "Z_ENT", "ZCREATETIME", "ZMODIFICATIONTIME", "ZQUERY", "ZLOCATIONDISPLAY", "ZLATITUDE",
                "ZLONGITUDE", "ZMAPITEMSTORAGE", "ZROUTEREQUESTSTORAGE")
        for r in con.execute(f"SELECT {select_list(cols, want)} FROM ZHISTORYITEM ORDER BY ZCREATETIME, Z_PK"):
            row = dict(r)
            ent = names.get(row["Z_ENT"], f"Z_ENT {row['Z_ENT']}" if row["Z_ENT"] is not None else None)
            data = {"entity": ent, "query": row["ZQUERY"], "display": row["ZLOCATIONDISPLAY"],
                    "latitude": row["ZLATITUDE"], "longitude": row["ZLONGITUDE"],
                    "modified": mac_to_unix(row["ZMODIFICATIONTIME"]), "raw": raw_row(r)}
            title = row["ZQUERY"] or row["ZLOCATIONDISPLAY"] or ent or "(no text)"
            sink.item("maps_history", mac_to_unix(row["ZCREATETIME"]), "Maps entry created", title, row["ZLOCATIONDISPLAY"],
                      None, ("located",) if row["ZLATITUDE"] is not None else (), data, None, src, "ZHISTORYITEM", row["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact("maps", "Maps history", "parsed", n, "")
