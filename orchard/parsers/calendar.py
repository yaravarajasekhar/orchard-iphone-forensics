"""Calendar events (HomeDomain Library/Calendar/Calendar.sqlitedb).

Tables and columns follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/calendarAll.py):
CalendarItem joined to Calendar, Store (the account), Location and Participant/Identity (organizer and
invitees, the latter being Participant rows with entity_type 7). Times are Mac absolute time. iLEAPP notes
that a start_tz of "_float" (all-day and floating events) has no established UTC reading, so the stored
time zone is shown next to every event. Participant status is shown as stored.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

DOMAIN, PATH = "HomeDomain", "Library/Calendar/Calendar.sqlitedb"

FIELDS = {
    "calendar_event": [
        ("start", "Starts", "time"),
        ("end", "Ends", "time"),
        ("all_day", "all_day (as stored)", "raw"),
        ("start_tz", "Time zone (as stored)", "mono"),
        ("calendar", "Calendar", None),
        ("account", "Account", None),
        ("location", "Location", None),
        ("address", "Address", None),
        ("latitude", "Latitude", "num"),
        ("longitude", "Longitude", "num"),
        ("organizer", "Organizer", None),
        ("invitees", "Invitees (status as stored)", "list"),
        ("created", "Created", "time"),
        ("modified", "Last modified", "time"),
        ("status", "status (as stored)", "raw"),
        ("scale", "calendar_scale (as stored)", "raw"),
    ],
}


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        sink.artifact("calendar", "Calendar", "missing", 0, "Calendar.sqlitedb is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("calendar", bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "CalendarItem"):
            sink.artifact("calendar", "Calendar", "error", 0, "Calendar.sqlitedb has no CalendarItem table.")
            return
        cols = table_columns(con, "CalendarItem")
        calendars = _calendars(con)
        locations = {}
        if has_table(con, "Location"):
            lc = table_columns(con, "Location")
            locations = {r["ROWID"]: dict(r) for r in con.execute(
                f"SELECT ROWID, {select_list(lc, ('title', 'address', 'latitude', 'longitude'))} FROM Location")}
        people, invitees = _participants(con)
        want = ("ROWID", "summary", "description", "url", "start_date", "end_date", "all_day", "start_tz",
                "calendar_id", "location_id", "organizer_id", "creation_date", "last_modified", "status",
                "calendar_scale")
        for r in con.execute(f"SELECT {select_list(cols, want)} FROM CalendarItem ORDER BY start_date, ROWID"):
            row = dict(r)
            cal = calendars.get(row["calendar_id"], {})
            loc = locations.get(row["location_id"], {})
            data = {"start": mac_to_unix(row["start_date"]), "end": mac_to_unix(row["end_date"]),
                    "all_day": row["all_day"], "start_tz": row["start_tz"], "calendar": cal.get("title"),
                    "account": cal.get("account"), "location": loc.get("title"), "address": loc.get("address"),
                    "latitude": loc.get("latitude"), "longitude": loc.get("longitude"),
                    "organizer": people.get(row["organizer_id"]), "invitees": invitees.get(row["ROWID"], []),
                    "created": mac_to_unix(row["creation_date"]), "modified": mac_to_unix(row["last_modified"]),
                    "status": row["status"], "scale": row["calendar_scale"], "raw": raw_row(r)}
            sink.item("calendar_event", data["start"], "Event starts", row["summary"], row["description"], row["url"],
                      ("all_day",) if row["all_day"] == 1 else (), data, None, src, "CalendarItem", row["ROWID"])
            n += 1
    finally:
        con.close()
    sink.artifact("calendar", "Calendar", "parsed", n, "")


def _calendars(con) -> dict:
    if not has_table(con, "Calendar"):
        return {}
    cc = table_columns(con, "Calendar")
    stores = {}
    if has_table(con, "Store") and "name" in table_columns(con, "Store"):
        stores = {r[0]: r[1] for r in con.execute("SELECT ROWID, name FROM Store")}
    out = {}
    for r in con.execute(f"SELECT ROWID, {select_list(cc, ('title', 'store_id'))} FROM Calendar"):
        out[r["ROWID"]] = {"title": r["title"], "account": stores.get(r["store_id"])}
    return out


def _participants(con):
    """(Participant ROWID -> "Name <email>", CalendarItem ROWID -> ["Name <email> [status]"])."""
    if not has_table(con, "Participant"):
        return {}, {}
    pc = table_columns(con, "Participant")
    names = {}
    if has_table(con, "Identity") and "identity_id" in pc and "display_name" in table_columns(con, "Identity"):
        names = {r[0]: r[1] for r in con.execute("SELECT ROWID, display_name FROM Identity")}
    people, invitees = {}, {}
    for r in con.execute(f"SELECT ROWID, {select_list(pc, ('email', 'identity_id', 'owner_id', 'entity_type', 'status'))} "
                         f"FROM Participant"):
        who = " ".join(x for x in (names.get(r["identity_id"]), f"<{r['email']}>" if r["email"] else None) if x) or None
        people[r["ROWID"]] = who
        if r["entity_type"] == 7 and r["owner_id"] is not None:
            st = f" [status {r['status']}]" if r["status"] is not None else ""
            invitees.setdefault(r["owner_id"], []).append((who or "(no address)") + st)
    return people, invitees
