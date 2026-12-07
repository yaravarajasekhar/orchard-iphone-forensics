"""iMessage / SMS / RCS from HomeDomain/Library/SMS/sms.db."""
from __future__ import annotations

import shutil

from ..util import mac_to_unix, open_sqlite_ro, open_sqlite_working, table_columns, has_table
from .common import decode_attributed_body, sms_attachment_location
from .sms_recoverable import recoverable

DOMAIN, PATH = "HomeDomain", "Library/SMS/sms.db"

TAPBACKS = {2000: "Loved", 2001: "Liked", 2002: "Disliked", 2003: "Laughed at",
            2004: "Emphasized", 2005: "Questioned", 2006: "Reacted to"}


def _wal_only_rowids(path) -> set[int]:
    """ROWIDs that exist only in the -wal file (recent, not yet checkpointed)."""
    wal = path.with_name(path.name + "-wal")
    if not wal.exists() or wal.stat().st_size == 0:
        return set()
    main_only = path.with_name(path.name + ".main-only")
    if not main_only.exists():
        shutil.copyfile(path, main_only)
    try:
        con = open_sqlite_ro(main_only)
        base = {r[0] for r in con.execute("SELECT ROWID FROM message")}
        con.close()
    except Exception:
        return set()
    con = open_sqlite_working(path)
    allrows = {r[0] for r in con.execute("SELECT ROWID FROM message")}
    con.close()
    return allrows - base


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        sink.artifact("messages", "iMessage, SMS and RCS", "missing", 0, "sms.db is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("messages", bf, path)
    con = open_sqlite_working(path)
    if not has_table(con, "message"):
        sink.artifact("messages", "iMessage, SMS and RCS", "error", 0, "sms.db has no message table.")
        return
    wal_rows = _wal_only_rowids(path)

    handles = {r["ROWID"]: r["id"] for r in con.execute("SELECT ROWID, id FROM handle")} if has_table(con, "handle") else {}
    chat_cols = table_columns(con, "chat")
    chats = {}
    if chat_cols:
        sel = ", ".join(c for c in ("ROWID", "guid", "chat_identifier", "service_name", "display_name", "style")
                        if c in chat_cols)
        for r in con.execute(f"SELECT {sel} FROM chat"):
            chats[r["ROWID"]] = dict(r)
    parts = {}
    if has_table(con, "chat_handle_join"):
        for r in con.execute("SELECT chat_id, handle_id FROM chat_handle_join"):
            parts.setdefault(r["chat_id"], []).append(handles.get(r["handle_id"]))

    attachments: dict[int, list] = {}
    if has_table(con, "message_attachment_join") and has_table(con, "attachment"):
        acols = table_columns(con, "attachment")
        asel = ", ".join("a." + c for c in ("ROWID", "filename", "mime_type", "transfer_name", "total_bytes", "uti")
                         if c in acols)
        for r in con.execute(f"SELECT maj.message_id AS mid, {asel} FROM message_attachment_join maj "
                             f"JOIN attachment a ON a.ROWID = maj.attachment_id"):
            loc = sms_attachment_location(r["filename"])
            fbf = backup.find(*loc) if loc else None
            attachments.setdefault(r["mid"], []).append({
                "name": r["transfer_name"] if "transfer_name" in r.keys() else None,
                "mime": r["mime_type"] if "mime_type" in r.keys() else None,
                "size": (fbf.size if fbf else None) or (r["total_bytes"] if "total_bytes" in r.keys() else None),
                "file_id": fbf.file_id if fbf else None,
                "path": loc[1] if loc else r["filename"],
                "in_backup": bool(fbf),
            })

    mcols = table_columns(con, "message")
    want = ["ROWID", "guid", "text", "attributedBody", "handle_id", "service", "date", "date_read",
            "date_delivered", "is_from_me", "is_read", "cache_has_attachments", "associated_message_type",
            "associated_message_guid", "date_edited", "date_retracted", "item_type", "group_title", "subject"]
    sel = ", ".join("m." + c for c in want if c in mcols)
    join = has_table(con, "chat_message_join")
    q = f"SELECT {sel}{', cmj.chat_id AS chat_id' if join else ''} FROM message m " + \
        ("LEFT JOIN chat_message_join cmj ON cmj.message_id = m.ROWID " if join else "") + "ORDER BY m.date, m.ROWID"

    conv_ids: dict[object, int] = {}
    count = 0
    deleted = recoverable(con)  # iOS 16+ "Recently Deleted": message ROWID -> chat, delete time, kept text
    shown_deleted = 0
    for r in con.execute(q):
        row = dict(r)
        rd = deleted.get(row.get("ROWID"))
        if rd and row.get("chat_id") is None:
            row["chat_id"] = rd["chat_id"]  # the chat link moved to chat_recoverable_message_join
        chat = chats.get(row.get("chat_id"))
        handle = handles.get(row.get("handle_id"))
        if chat:
            key = chat.get("guid") or chat.get("chat_identifier")
            service = chat.get("service_name") or row.get("service") or "SMS"
            members = [p for p in parts.get(row.get("chat_id"), []) if p]
            is_group = len(members) > 1 or (chat.get("style") == 43)
            title = chat.get("display_name") or None
            ident = chat.get("chat_identifier")
        else:
            key = f"orphan:{handle or 'unknown'}"
            service = row.get("service") or "SMS"
            members = [handle] if handle else []
            is_group = False
            title = None
            ident = handle
        app = {"iMessage": "iMessage", "SMS": "SMS", "RCS": "RCS"}.get(service, service)
        if key not in conv_ids:
            conv_ids[key] = sink.conversation(app=app, key=key, title=title, ident=ident, is_group=is_group,
                                              participants=members, source_id=src)
        cid = conv_ids[key]

        text = row.get("text")
        if text is None:
            text = decode_attributed_body(row.get("attributedBody"))
        kind = "text"
        flags = []
        amt = row.get("associated_message_type") or 0
        extra = {"guid": row.get("guid"), "service": row.get("service")}
        if 2000 <= amt <= 2006:
            kind = "reaction"
            extra["reaction"] = TAPBACKS.get(amt, "Reacted")
        elif 3000 <= amt <= 3006:
            kind = "reaction"
            extra["reaction"] = "Removed " + TAPBACKS.get(amt - 1000, "reaction").lower()
        if (row.get("item_type") or 0) != 0:
            kind = "system"
            if row.get("group_title"):
                text = f"Group renamed to “{row['group_title']}”"
        if row.get("date_retracted"):
            flags.append("unsent")
        if row.get("date_edited"):
            flags.append("edited")
        if row.get("ROWID") in wal_rows:
            flags.append("wal")
        if rd:
            flags.append("recoverable")  # in Recently Deleted (Apple: chat_recoverable_message_join)
            extra["deleted_ts"] = rd["delete_ts"]
            if text is None and rd["text"]:
                text = rd["text"]
                extra["text_from"] = "recoverable_message_part"
            shown_deleted += 1
        atts = attachments.get(row.get("ROWID"), [])
        if atts and not text:
            kind = "attachment"
        if text:
            text = text.replace("￼", "").strip() or None
        out = bool(row.get("is_from_me"))
        sink.message(conv_id=cid, app=app, ts=mac_to_unix(row.get("date")),
                     direction="out" if out else "in",
                     sender="me" if out else handle, body=text, kind=kind,
                     status=("read" if row.get("date_read") else "delivered" if row.get("date_delivered") else None),
                     attachments=atts, extra=extra, source_id=src, src_table="message",
                     src_rowid=row.get("ROWID"), flags=flags,
                     read_ts=mac_to_unix(row.get("date_read")), delivered_ts=mac_to_unix(row.get("date_delivered")))
        count += 1
    con.close()
    note = f"{len(wal_rows)} recent messages were recovered from the database's write-ahead log." if wal_rows else ""
    if deleted:
        gone = len(deleted) - shown_deleted
        note = (note + " " if note else "") + f"{shown_deleted} messages are in Recently Deleted." + (
            f" {gone} more are listed there whose message row is gone; see the tables chat_recoverable_message_join "
            "and recoverable_message_part in Files." if gone else "")
    sink.artifact("messages", "iMessage, SMS and RCS", "parsed", count, note)
