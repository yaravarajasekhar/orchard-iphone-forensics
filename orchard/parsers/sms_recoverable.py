"""iMessage "Recently Deleted" (iOS 16 and later) in sms.db.

Following iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/smsRecentlyDeleted.py): a message the user
deleted stays in `message` for about 30 days, its link to the chat moves from chat_message_join to
chat_recoverable_message_join (chat_id, message_id, delete_date in nanoseconds since 2001-01-01), and its text
may be kept in recoverable_message_part (one row per part, part_index order, part_text an NSAttributedString
typedstream, decoded with the same reader as message.attributedBody).
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, table_columns
from .common import decode_attributed_body


def recoverable(con) -> dict[int, dict]:
    """message ROWID -> {"chat_id", "delete_ts", "text"} for messages in Recently Deleted (empty before iOS 16)."""
    out: dict[int, dict] = {}
    if has_table(con, "chat_recoverable_message_join"):
        cols = table_columns(con, "chat_recoverable_message_join")
        if {"chat_id", "message_id"} <= cols:
            dd = "delete_date" if "delete_date" in cols else "NULL"
            for r in con.execute(f"SELECT chat_id, message_id, {dd} AS delete_date FROM chat_recoverable_message_join"):
                out[r["message_id"]] = {"chat_id": r["chat_id"], "delete_ts": mac_to_unix(r["delete_date"]),
                                        "text": None}
    if has_table(con, "recoverable_message_part"):
        cols = table_columns(con, "recoverable_message_part")
        if {"message_id", "part_text"} <= cols:
            sel = ", ".join(c if c in cols else f"NULL AS {c}"
                            for c in ("chat_id", "message_id", "part_index", "delete_date", "part_text"))
            texts: dict[int, list] = {}
            for r in con.execute(f"SELECT {sel} FROM recoverable_message_part ORDER BY message_id, part_index"):
                rec = out.setdefault(r["message_id"], {"chat_id": r["chat_id"],
                                                       "delete_ts": mac_to_unix(r["delete_date"]), "text": None})
                t = decode_attributed_body(r["part_text"])
                if t:
                    texts.setdefault(r["message_id"], []).append(t)
            for mid, parts in texts.items():
                out[mid]["text"] = "\n".join(parts)
    return out
