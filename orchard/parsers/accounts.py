"""Accounts set up on the device (HomeDomain Library/Accounts/Accounts3.sqlite).

Tables and columns follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/accountData.py): ZACCOUNT
joined to ZACCOUNTTYPE on ZACCOUNT.ZACCOUNTTYPE = ZACCOUNTTYPE.Z_PK. ZDATE is Mac absolute time; iLEAPP
labels it only "Timestamp", so Orchard calls it the date stored with the account and does not say more.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

DOMAIN, PATH = "HomeDomain", "Library/Accounts/Accounts3.sqlite"

FIELDS = {
    "account": [
        ("type", "Account type", None),
        ("username", "User name", None),
        ("description", "Description", None),
        ("bundle", "Owning app", "mono"),
        ("identifier", "Account ID", "mono"),
        ("date", "Date stored with the account (ZDATE)", "time"),
    ],
}


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        sink.artifact("accounts", "Accounts", "missing", 0, "Accounts3.sqlite is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("accounts", bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "ZACCOUNT"):
            sink.artifact("accounts", "Accounts", "error", 0, "Accounts3.sqlite has no ZACCOUNT table.")
            return
        cols = table_columns(con, "ZACCOUNT")
        types = {}
        if has_table(con, "ZACCOUNTTYPE") and {"Z_PK", "ZACCOUNTTYPEDESCRIPTION"} <= table_columns(con, "ZACCOUNTTYPE"):
            types = {r[0]: r[1] for r in con.execute("SELECT Z_PK, ZACCOUNTTYPEDESCRIPTION FROM ZACCOUNTTYPE")}
        want = ("Z_PK", "ZDATE", "ZUSERNAME", "ZACCOUNTDESCRIPTION", "ZIDENTIFIER", "ZOWNINGBUNDLEID", "ZACCOUNTTYPE")
        for r in con.execute(f"SELECT {select_list(cols, want)} FROM ZACCOUNT ORDER BY ZDATE, Z_PK"):
            row = dict(r)
            data = {"type": types.get(row["ZACCOUNTTYPE"]), "username": row["ZUSERNAME"],
                    "description": row["ZACCOUNTDESCRIPTION"], "bundle": row["ZOWNINGBUNDLEID"],
                    "identifier": row["ZIDENTIFIER"], "date": mac_to_unix(row["ZDATE"]), "raw": raw_row(r)}
            title = row["ZUSERNAME"] or row["ZACCOUNTDESCRIPTION"] or data["type"] or "(no name)"
            sink.item("account", data["date"], "Account date", title, data["type"], None, (), data, None, src,
                      "ZACCOUNT", row["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact("accounts", "Accounts", "parsed", n, "")
