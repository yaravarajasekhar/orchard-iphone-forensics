"""Reminders (Container_v1/Stores/*.sqlite).

Following iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/reminders.py): on iOS 16 and later each
store has a ZREMCDREMINDER table and every property sits in its unnumbered column (ZTITLE, ZNOTES,
ZCREATIONDATE ...). iOS 17 and later keep the stores in the group.com.apple.reminders app group, earlier
versions in HomeDomain Library/Reminders/. Times are Mac absolute time. The flags are shown as stored.

Stores from iOS 13 to 15 keep reminders in ZREMCDOBJECT with numbered columns whose meaning has to be
worked out from the Core Data model cached in each store; Orchard does not read that layout yet and says so.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

FIELDS = {
    "reminder": [
        ("created", "Created", "time"),
        ("modified", "Last modified", "time"),
        ("due", "Due", "time"),
        ("completed_at", "Completed", "time"),
        ("list", "List", None),
        ("completed", "ZCOMPLETED (as stored)", "raw"),
        ("flagged", "ZFLAGGED (as stored)", "raw"),
        ("deleted", "ZMARKEDFORDELETION (as stored)", "raw"),
        ("store", "Store file", "mono"),
    ],
}


def _stores(backup) -> list:
    out = []
    for bf in backup.search(name_substr="Container_v1/Stores/"):
        if not bf.relative_path.endswith(".sqlite"):
            continue
        if bf.domain == "HomeDomain" and bf.relative_path.startswith("Library/Reminders/"):
            out.append(bf)
        elif bf.domain == "AppDomainGroup-group.com.apple.reminders":
            out.append(bf)
    return sorted(out, key=lambda bf: (bf.domain, bf.relative_path))


def parse(backup, sink) -> None:
    stores = _stores(backup)
    if not stores:
        sink.artifact("reminders", "Reminders", "missing", 0, "No Reminders database is in this backup.")
        return
    n = 0
    older = []
    for bf in stores:
        path = backup.extract_sqlite(bf)
        src = sink.source("reminders", bf, path)
        con = open_sqlite_working(path)
        try:
            if not has_table(con, "ZREMCDREMINDER"):
                if has_table(con, "ZREMCDOBJECT"):
                    older.append(bf.relative_path.rsplit("/", 1)[-1])
                continue
            cols = table_columns(con, "ZREMCDREMINDER")
            lists = {}
            if "ZLIST" in cols and has_table(con, "ZREMCDBASELIST") and \
                    {"Z_PK", "ZNAME"} <= table_columns(con, "ZREMCDBASELIST"):
                lists = {r[0]: r[1] for r in con.execute("SELECT Z_PK, ZNAME FROM ZREMCDBASELIST")}
            want = ("Z_PK", "ZTITLE", "ZNOTES", "ZCREATIONDATE", "ZLASTMODIFIEDDATE", "ZDUEDATE", "ZCOMPLETIONDATE",
                    "ZCOMPLETED", "ZFLAGGED", "ZMARKEDFORDELETION", "ZLIST")
            for r in con.execute(f"SELECT {select_list(cols, want)} FROM ZREMCDREMINDER ORDER BY ZCREATIONDATE, Z_PK"):
                row = dict(r)
                data = {"created": mac_to_unix(row["ZCREATIONDATE"]), "modified": mac_to_unix(row["ZLASTMODIFIEDDATE"]),
                        "due": mac_to_unix(row["ZDUEDATE"]), "completed_at": mac_to_unix(row["ZCOMPLETIONDATE"]),
                        "list": lists.get(row["ZLIST"]), "completed": row["ZCOMPLETED"], "flagged": row["ZFLAGGED"],
                        "deleted": row["ZMARKEDFORDELETION"], "store": bf.relative_path.rsplit("/", 1)[-1],
                        "raw": raw_row(r)}
                flags = ["completed" if row["ZCOMPLETED"] == 1 else None, "flagged" if row["ZFLAGGED"] == 1 else None,
                         "deleted" if row["ZMARKEDFORDELETION"] == 1 else None]
                sink.item("reminder", data["created"], "Reminder created", row["ZTITLE"], row["ZNOTES"], None, flags,
                          data, None, src, "ZREMCDREMINDER", row["Z_PK"])
                n += 1
        finally:
            con.close()
    if older and not n:
        sink.artifact("reminders", "Reminders", "unsupported", 0,
                      "These Reminders databases use the iOS 13–15 layout, which Orchard does not read yet. "
                      "Open them in Files to see the tables.")
        return
    note = (f"{len(older)} database{'s' if len(older) != 1 else ''} in the iOS 13–15 layout not read." if older else "")
    sink.artifact("reminders", "Reminders", "parsed", n, note)
