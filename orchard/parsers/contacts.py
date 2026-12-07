"""Address book contacts."""
from __future__ import annotations

import re

from ..util import mac_to_unix, open_sqlite_working, has_table

DOMAIN, PATH = "HomeDomain", "Library/AddressBook/AddressBook.sqlitedb"
_LABEL = re.compile(r"_\$!<(.+?)>!\$_")


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        sink.artifact("contacts", "Contacts", "missing", 0, "AddressBook.sqlitedb is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("contacts", bf, path)
    con = open_sqlite_working(path)
    if not has_table(con, "ABPerson"):
        sink.artifact("contacts", "Contacts", "error", 0, "Unexpected address book schema.")
        return
    labels = {}
    if has_table(con, "ABMultiValueLabel"):
        for r in con.execute("SELECT ROWID, value FROM ABMultiValueLabel"):
            m = _LABEL.match(r["value"] or "")
            labels[r["ROWID"]] = m.group(1) if m else r["value"]
    values: dict[int, dict] = {}
    if has_table(con, "ABMultiValue"):
        for r in con.execute("SELECT record_id, property, label, value FROM ABMultiValue"):
            v = values.setdefault(r["record_id"], {"phones": [], "emails": []})
            item = {"value": r["value"], "label": labels.get(r["label"])}
            if r["property"] == 3:
                v["phones"].append(item)
            elif r["property"] == 4:
                v["emails"].append(item)
    n = 0
    for r in con.execute("SELECT * FROM ABPerson"):
        row = dict(r)
        name = " ".join(x for x in (row.get("First"), row.get("Middle"), row.get("Last")) if x) \
            or row.get("Organization") or row.get("Nickname") or "(no name)"
        v = values.get(row["ROWID"], {"phones": [], "emails": []})
        sink.contact(name=name, org=row.get("Organization"), phones=v["phones"], emails=v["emails"],
                     created=mac_to_unix(row.get("CreationDate")), modified=mac_to_unix(row.get("ModificationDate")),
                     note=row.get("Note"), source_id=src, src_rowid=row["ROWID"])
        n += 1
    con.close()
    sink.artifact("contacts", "Contacts", "parsed", n, "")
