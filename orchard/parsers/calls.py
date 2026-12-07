"""Call history (phone, FaceTime and CallKit apps such as WhatsApp)."""
from __future__ import annotations

from ..util import mac_to_unix, open_sqlite_working, table_columns, has_table

DOMAIN, PATH = "HomeDomain", "Library/CallHistoryDB/CallHistory.storedata"
PROVIDERS = {"com.apple.Telephony": "Phone", "com.apple.FaceTime": "FaceTime",
             "net.whatsapp.WhatsApp": "WhatsApp", "net.whatsapp.WhatsAppSMB": "WhatsApp Business",
             "ph.telegra.Telegraph": "Telegram", "org.whispersystems.signal": "Signal",
             "com.skype.skype": "Skype", "com.microsoft.skype.teams": "Teams"}
CALL_TYPES = {1: "Audio", 8: "FaceTime video", 16: "FaceTime audio"}


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        if backup.encrypted:
            sink.artifact("calls", "Call history", "missing", 0, "No call history database in this backup.")
        else:
            sink.artifact("calls", "Call history", "needs_encrypted", 0,
                          "Apple only includes call history in encrypted backups.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("calls", bf, path)
    con = open_sqlite_working(path)
    if not has_table(con, "ZCALLRECORD"):
        sink.artifact("calls", "Call history", "error", 0, "Unexpected CallHistory schema.")
        return
    cols = table_columns(con, "ZCALLRECORD")
    want = ["Z_PK", "ZDATE", "ZDURATION", "ZADDRESS", "ZNAME", "ZORIGINATED", "ZANSWERED", "ZCALLTYPE",
            "ZSERVICE_PROVIDER", "ZLOCATION", "ZISO_COUNTRY_CODE", "ZDISCONNECTED_CAUSE"]
    sel = ", ".join(c for c in want if c in cols)
    n = 0
    for r in con.execute(f"SELECT {sel} FROM ZCALLRECORD ORDER BY ZDATE"):
        row = dict(r)
        addr = row.get("ZADDRESS")
        if isinstance(addr, (bytes, bytearray)):
            addr = addr.decode("utf-8", "replace")
        orig = bool(row.get("ZORIGINATED"))
        answered = bool(row.get("ZANSWERED"))
        direction = "out" if orig else ("in" if answered else "missed")
        prov = row.get("ZSERVICE_PROVIDER") or ""
        sink.call(ts=mac_to_unix(row.get("ZDATE")), app=PROVIDERS.get(prov, prov or "Phone"), address=addr,
                  name=row.get("ZNAME"), direction=direction, answered=answered,
                  duration=row.get("ZDURATION") or 0, call_type=CALL_TYPES.get(row.get("ZCALLTYPE"), str(row.get("ZCALLTYPE"))),
                  location=row.get("ZLOCATION"), source_id=src, src_table="ZCALLRECORD", src_rowid=row.get("Z_PK"))
        n += 1
    con.close()
    sink.artifact("calls", "Call history", "parsed", n, "")
