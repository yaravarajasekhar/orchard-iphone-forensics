"""WhatsApp / WhatsApp Business from the shared app-group ChatStorage.sqlite."""
from __future__ import annotations

from ..util import mac_to_unix, open_sqlite_working, table_columns, has_table

VARIANTS = [
    ("whatsapp", "WhatsApp", "group.net.whatsapp.WhatsApp.shared"),
    ("whatsapp_business", "WhatsApp Business", "group.net.whatsapp.WhatsAppSMB.shared"),
]

TYPES = {0: "text", 1: "image", 2: "video", 3: "audio", 4: "contact", 5: "location", 6: "system",
         7: "link", 8: "document", 10: "call", 11: "gif", 14: "deleted", 15: "sticker"}


def _sel(con, table, cols):
    have = table_columns(con, table)
    return [c for c in cols if c in have]


DB_EXT = (".sqlite", ".sqlite3", ".db")
NOT_IN_BACKUP = (
    "WhatsApp's chat database (ChatStorage.sqlite) is not in this backup, so its chats cannot be read from it. "
    "WhatsApp's media and other files are present. This has been reported when WhatsApp's own "
    "end-to-end encrypted chat backup is turned on (WhatsApp › Settings › Chats › Chat backup): the chat database "
    "is then kept out of iPhone backups. Check that setting on the device; turning it off and acquiring the backup "
    "again should include the chats. Note the change in the case record.")


def _variant(domain: str) -> str:
    return "whatsapp_business" if "whatsappsmb" in domain.lower() else "whatsapp"


def scan(backup) -> list:
    """Every SQLite database WhatsApp left in the backup, opened and tested for chat tables.

    Returns dicts: variant, file (BackupFile), name, domain, size, tables, messages (rows in ZWAMESSAGE or None),
    error. Works whatever the file is called or wherever it sits, so a renamed or moved chat database is found.
    """
    out = []
    for bf in backup.search(domain_substr="whatsapp"):
        rp = bf.relative_path.lower()
        if not rp.endswith(DB_EXT):
            continue
        row = {"variant": _variant(bf.domain), "file": bf, "name": bf.relative_path, "domain": bf.domain,
               "size": bf.size, "tables": 0, "messages": None, "sessions": None, "error": None}
        try:
            path = backup.extract_sqlite(bf)
            con = open_sqlite_working(path)
            try:
                names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")]
                row["tables"] = len(names)
                if "ZWAMESSAGE" in names:
                    row["messages"] = con.execute("SELECT COUNT(*) FROM ZWAMESSAGE").fetchone()[0]
                    if "ZWACHATSESSION" in names:
                        row["sessions"] = con.execute("SELECT COUNT(*) FROM ZWACHATSESSION").fetchone()[0]
            finally:
                con.close()
        except Exception as e:  # not a database, encrypted by WhatsApp, or unreadable
            row["error"] = f"{type(e).__name__}: {e}"
        out.append(row)
    return out


def parse(backup, sink) -> None:
    found = scan(backup)
    chat_dbs = [r for r in found if r["messages"] is not None]
    for art_id, app, group in VARIANTS:
        mine = [r for r in chat_dbs if r["variant"] == art_id]
        if mine:
            best = max(mine, key=lambda r: (r["messages"], r["size"] or 0))
            _parse_one(backup, sink, art_id, app, best["domain"], best["file"])
            continue
        bundle = "net.whatsapp.WhatsAppSMB" if art_id == "whatsapp_business" else "net.whatsapp.WhatsApp"
        installed = bundle in backup.installed_apps()
        if not installed and art_id == "whatsapp_business":
            continue
        dbs = [r for r in found if r["variant"] == art_id]
        listed = ", ".join(sorted({r["name"].rsplit("/", 1)[-1] for r in dbs})) or "none"
        if installed:
            sink.artifact(art_id, app, "missing", 0,
                          NOT_IN_BACKUP.replace("WhatsApp", app, 1) + f" WhatsApp databases in the backup: {listed}.")
        else:
            sink.artifact(art_id, app, "missing", 0, f"{app} is not installed on this device.")


def _parse_one(backup, sink, art_id, app, domain, bf):
    path = backup.extract_sqlite(bf)
    src = sink.source(art_id, bf, path)
    con = open_sqlite_working(path)
    if not has_table(con, "ZWAMESSAGE"):
        sink.artifact(art_id, app, "error", 0, "ChatStorage.sqlite has no ZWAMESSAGE table (unsupported version).")
        return

    sessions = {}
    scols = _sel(con, "ZWACHATSESSION", ["Z_PK", "ZCONTACTJID", "ZPARTNERNAME", "ZSESSIONTYPE", "ZREMOVED", "ZARCHIVED"])
    for r in con.execute(f"SELECT {', '.join(scols)} FROM ZWACHATSESSION"):
        sessions[r["Z_PK"]] = dict(r)
    members = {}
    if has_table(con, "ZWAGROUPMEMBER"):
        gcols = _sel(con, "ZWAGROUPMEMBER", ["Z_PK", "ZMEMBERJID", "ZCONTACTNAME", "ZCHATSESSION"])
        for r in con.execute(f"SELECT {', '.join(gcols)} FROM ZWAGROUPMEMBER"):
            members[r["Z_PK"]] = dict(r)
    push = {}
    if has_table(con, "ZWAPROFILEPUSHNAME"):
        push = {r["ZJID"]: r["ZPUSHNAME"] for r in con.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME")}
    media = {}
    if has_table(con, "ZWAMEDIAITEM"):
        mcols = _sel(con, "ZWAMEDIAITEM", ["Z_PK", "ZMESSAGE", "ZMEDIALOCALPATH", "ZTITLE", "ZFILESIZE",
                                           "ZMOVIEDURATION", "ZLATITUDE", "ZLONGITUDE", "ZVCARDNAME", "ZMEDIAURL"])
        for r in con.execute(f"SELECT {', '.join(mcols)} FROM ZWAMEDIAITEM"):
            media[r["Z_PK"]] = dict(r)

    def media_file(local):
        if not local:
            return None
        for rel in ("Message/" + local, local, local.lstrip("/")):
            f = backup.find(domain, rel)
            if f:
                return f, rel
        return None

    conv_ids = {}
    wcols = _sel(con, "ZWAMESSAGE", ["Z_PK", "ZCHATSESSION", "ZISFROMME", "ZMESSAGETYPE", "ZMESSAGEDATE", "ZSENTDATE",
                                     "ZFROMJID", "ZTOJID", "ZTEXT", "ZGROUPMEMBER", "ZMEDIAITEM", "ZMESSAGESTATUS",
                                     "ZSTARRED", "ZPUSHNAME", "ZSTANZAID"])
    count = 0
    for r in con.execute(f"SELECT {', '.join(wcols)} FROM ZWAMESSAGE ORDER BY ZMESSAGEDATE, Z_PK"):
        row = dict(r)
        s = sessions.get(row.get("ZCHATSESSION"), {})
        jid = s.get("ZCONTACTJID") or row.get("ZFROMJID") or row.get("ZTOJID") or "unknown"
        is_group = (s.get("ZSESSIONTYPE") == 1) or str(jid).endswith("@g.us")
        key = jid
        if key not in conv_ids:
            parts = [m["ZMEMBERJID"] for m in members.values() if m.get("ZCHATSESSION") == row.get("ZCHATSESSION")] \
                if is_group else [jid]
            conv_ids[key] = sink.conversation(app=app, key=key, title=s.get("ZPARTNERNAME"), ident=jid,
                                              is_group=is_group, participants=parts, source_id=src,
                                              extra={"removed": bool(s.get("ZREMOVED")), "archived": bool(s.get("ZARCHIVED"))})
        cid = conv_ids[key]
        mtype = row.get("ZMESSAGETYPE")
        kind = TYPES.get(mtype, f"type {mtype}")
        out = bool(row.get("ZISFROMME"))
        sender = "me" if out else None
        sender_name = None
        if not out:
            if is_group and row.get("ZGROUPMEMBER") in members:
                m = members[row["ZGROUPMEMBER"]]
                sender, sender_name = m.get("ZMEMBERJID"), m.get("ZCONTACTNAME")
            else:
                sender = row.get("ZFROMJID") or jid
            sender_name = sender_name or push.get(sender) or row.get("ZPUSHNAME")
        body = row.get("ZTEXT")
        atts = []
        extra = {"type": mtype, "stanza_id": row.get("ZSTANZAID"), "starred": bool(row.get("ZSTARRED"))}
        mi = media.get(row.get("ZMEDIAITEM"))
        if mi:
            if mtype == 5:
                extra["location"] = {"lat": mi.get("ZLATITUDE"), "lon": mi.get("ZLONGITUDE"), "title": mi.get("ZTITLE")}
                body = body or mi.get("ZTITLE")
            elif mtype == 4:
                body = body or mi.get("ZVCARDNAME")
            else:
                hit = media_file(mi.get("ZMEDIALOCALPATH"))
                local_name = (mi.get("ZMEDIALOCALPATH") or "").rsplit("/", 1)[-1]
                atts.append({
                    "name": (mi.get("ZTITLE") if mtype == 8 and mi.get("ZTITLE") else None) or local_name or mi.get("ZTITLE"),
                    "stored_as": local_name or None,
                    "mime": None, "size": (hit[0].size if hit else None) or mi.get("ZFILESIZE"),
                    "file_id": hit[0].file_id if hit else None, "path": hit[1] if hit else mi.get("ZMEDIALOCALPATH"),
                    "in_backup": bool(hit), "duration": mi.get("ZMOVIEDURATION"),
                })
                if mtype in (1, 2) and mi.get("ZTITLE") and not body:
                    body = mi.get("ZTITLE")  # caption
        flags = []
        if mtype == 14:
            flags.append("deleted")
            body = body or None
        sink.message(conv_id=cid, app=app, ts=mac_to_unix(row.get("ZMESSAGEDATE")),
                     direction="system" if mtype == 6 else ("out" if out else "in"),
                     sender=sender, sender_name=sender_name, body=body, kind=kind,
                     status=str(row.get("ZMESSAGESTATUS")) if row.get("ZMESSAGESTATUS") is not None else None,
                     attachments=atts, extra=extra, source_id=src, src_table="ZWAMESSAGE",
                     src_rowid=row.get("Z_PK"), flags=flags)
        count += 1
    con.close()
    sink.artifact(art_id, app, "parsed", count, "")
