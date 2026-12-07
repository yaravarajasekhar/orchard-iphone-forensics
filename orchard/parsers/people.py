"""Who the device owner interacted with: CoreDuet interactionC.db and the Recents database.

interactionC.db (HomeDomain Library/CoreDuet/People/interactionC.db) follows iLEAPP
(github.com/abrignoni/iLEAPP, scripts/artifacts/interactionCcontacts.py): ZINTERACTIONS joined to ZCONTACTS on
ZSENDER; times are Mac absolute time; ZDIRECTION is shown as stored because its values are not documented.

Recents (HomeDomain Library/Recents/Recents) follows iLEAPP scripts/artifacts/recents.py: last_date is Unix
time in milliseconds; `dates` may hold several comma-separated millisecond values and is shown as stored.
"""
from __future__ import annotations

import re

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

_HANDLE = re.compile(r"^(\+?[\d\s().-]{7,}|[^@\s]+@[^@\s]+)$")


def _name(sink, ident):
    """Contact name for a phone number or email; other identifiers (UUIDs) are not matched."""
    return sink.resolve(ident) if ident and _HANDLE.match(str(ident).strip()) else None

FIELDS = {
    "interaction": [
        ("start", "Started", "time"),
        ("end", "Ended", "time"),
        ("bundle", "App", "mono"),
        ("target_bundle", "Target app", "mono"),
        ("contact", "Contact (sender)", None),
        ("contact_id", "Contact identifier", "mono"),
        ("direction", "ZDIRECTION (as stored)", "raw"),
        ("is_response", "ZISRESPONSE (as stored)", "raw"),
        ("recipient_count", "Recipients", "num"),
        ("content_url", "Content URL", "url"),
        ("created", "Record created", "time"),
    ],
    "recent": [
        ("address", "Address", "mono"),
        ("display_name", "Name", None),
        ("kind", "Kind (as stored)", "raw"),
        ("source", "original_source (as stored)", "mono"),
        ("count", "Count", "num"),
        ("dates", "dates (as stored, Unix ms)", "raw"),
    ],
}


def parse(backup, sink) -> None:
    for aid, label, fn in (("interactions", "Interactions (CoreDuet)", _interactions), ("recents", "Recent addresses", _recents)):
        try:
            fn(backup, sink, aid, label)
        except Exception as e:
            sink.artifact(aid, label, "error", 0, f"{type(e).__name__}: {e}")


def _interactions(backup, sink, aid, label):
    bf = backup.find("HomeDomain", "Library/CoreDuet/People/interactionC.db")
    if not bf:
        sink.artifact(aid, label, "missing", 0, "interactionC.db is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source(aid, bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "ZINTERACTIONS"):
            sink.artifact(aid, label, "error", 0, "interactionC.db has no ZINTERACTIONS table.")
            return
        sel = select_list(table_columns(con, "ZINTERACTIONS"), (
            "Z_PK", "ZSTARTDATE", "ZENDDATE", "ZCREATIONDATE", "ZBUNDLEID", "ZTARGETBUNDLEID", "ZDIRECTION",
            "ZISRESPONSE", "ZRECIPIENTCOUNT", "ZCONTENTURL", "ZSENDER"), "i")
        join = ""
        cc = table_columns(con, "ZCONTACTS")
        if {"Z_PK"} <= cc:
            sel += ", " + ", ".join(f"c.{x} AS C_{x}" if x in cc else f"NULL AS C_{x}" for x in ("ZDISPLAYNAME", "ZIDENTIFIER"))
            join = "LEFT JOIN ZCONTACTS c ON c.Z_PK = i.ZSENDER"
        else:
            sel += ", NULL AS C_ZDISPLAYNAME, NULL AS C_ZIDENTIFIER"
        for r in con.execute(f"SELECT {sel} FROM ZINTERACTIONS i {join} ORDER BY i.ZSTARTDATE, i.Z_PK"):
            row = dict(r)
            ident = row["C_ZIDENTIFIER"]
            name = row["C_ZDISPLAYNAME"] or _name(sink, ident)
            data = {"start": mac_to_unix(row["ZSTARTDATE"]), "end": mac_to_unix(row["ZENDDATE"]),
                    "bundle": row["ZBUNDLEID"], "target_bundle": row["ZTARGETBUNDLEID"], "contact": name,
                    "contact_id": ident, "direction": row["ZDIRECTION"], "is_response": row["ZISRESPONSE"],
                    "recipient_count": row["ZRECIPIENTCOUNT"], "content_url": row["ZCONTENTURL"],
                    "created": mac_to_unix(row["ZCREATIONDATE"]), "raw": raw_row(r)}
            sink.item("interaction", data["start"], "Interaction started", name or ident or "(no contact)", row["ZBUNDLEID"],
                      None, (), data, None, src, "ZINTERACTIONS", row["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact(aid, label, "parsed", n, "")


def _recents(backup, sink, aid, label):
    bf = backup.find("HomeDomain", "Library/Recents/Recents")
    if not bf:
        sink.artifact(aid, label, "missing", 0, "The Recents database is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source(aid, bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "recents"):
            sink.artifact(aid, label, "error", 0, "Recents has no recents table.")
            return
        sel = select_list(table_columns(con, "recents"), ("ROWID", "last_date", "sending_address", "original_source",
                                                          "dates", "count"), "r")
        cc = table_columns(con, "contacts")
        join = ""
        if {"recent_id"} <= cc:
            sel += ", " + ", ".join(f"c.{x} AS C_{x}" if x in cc else f"NULL AS C_{x}" for x in ("kind", "address", "display_name"))
            join = "LEFT JOIN contacts c ON c.recent_id = r.ROWID"
        else:
            sel += ", NULL AS C_kind, NULL AS C_address, NULL AS C_display_name"
        for r in con.execute(f"SELECT {sel} FROM recents r {join} ORDER BY r.last_date, r.ROWID"):
            row = dict(r)
            ts = row["last_date"] / 1000.0 if isinstance(row["last_date"], (int, float)) and row["last_date"] else None
            addr = row["C_address"] or row["sending_address"]
            name = row["C_display_name"] or _name(sink, addr)
            data = {"address": addr, "display_name": name, "kind": row["C_kind"], "source": row["original_source"],
                    "count": row["count"], "dates": row["dates"], "raw": raw_row(r)}
            sink.item("recent", ts, "Last used", name or addr or "(no address)", addr, None, (), data, None, src,
                      "recents", row["ROWID"])
            n += 1
    finally:
        con.close()
    sink.artifact(aid, label, "parsed", n, "")
