"""Apple Notes (NoteStore.sqlite in the group.com.apple.notes app group).

Tables, columns and the note body layout follow iLEAPP (github.com/abrignoni/iLEAPP,
scripts/artifacts/notes.py, itself based on Yogesh Khatri's mac_apt Notes plugin): notes are the
ZICCLOUDSYNCINGOBJECT rows that ZICNOTEDATA.ZNOTE points to; ZICNOTEDATA.ZDATA is a gzip stream holding a
protobuf whose field 2 > field 3 > field 2 is the note text. The note-to-account and creation-date columns
are numbered differently between iOS versions (ZACCOUNT2/4/7, ZCREATIONDATE1/3), so, as iLEAPP does, the
numbered column actually filled on note rows is used.

Password-protected (locked) notes are listed and marked as locked. Orchard does not try to open them.
"""
from __future__ import annotations

import re
import zlib

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row

DOMAIN_PART = "group.com.apple.notes"

FIELDS = {
    "note": [
        ("created", "Created", "time"),
        ("modified", "Last modified", "time"),
        ("folder", "Folder", None),
        ("account", "Account", None),
        ("locked", "ZISPASSWORDPROTECTED (as stored)", "raw"),
        ("hint", "Password hint", None),
        ("deleted", "ZMARKEDFORDELETION (as stored)", "raw"),
        ("pinned", "ZISPINNED (as stored)", "raw"),
        ("attachments", "Attachments", "files"),
        ("identifier", "Note ID", "mono"),
        ("snippet", "Snippet (as stored)", None),
        ("body_note", "Text", None),
    ],
}


# ----------------------------------------------------------------- protobuf
def _varint(b: bytes, i: int):
    shift = val = 0
    while True:
        if i >= len(b) or shift > 63:
            raise ValueError("truncated varint")
        c = b[i]
        i += 1
        val |= (c & 0x7F) << shift
        if c < 0x80:
            return val, i
        shift += 7


def _fields(b: bytes):
    """(field number, wire type, value) of one protobuf message; length-delimited values as bytes."""
    i = 0
    while i < len(b):
        key, i = _varint(b, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _varint(b, i)
        elif wt == 1:
            v, i = b[i:i + 8], i + 8
        elif wt == 2:
            ln, i = _varint(b, i)
            if i + ln > len(b):
                raise ValueError("truncated field")
            v, i = b[i:i + ln], i + ln
        elif wt == 5:
            v, i = b[i:i + 4], i + 4
        else:
            raise ValueError(f"wire type {wt}")
        yield num, wt, v


def _first(b: bytes, num: int):
    for n, wt, v in _fields(b):
        if n == num and wt == 2:
            return v
    return None


def note_text(zdata) -> str | None:
    """The plain text of a note from ZICNOTEDATA.ZDATA, or None when it is not the documented layout."""
    if not zdata:
        return None
    try:
        pb = zlib.decompress(bytes(zdata), 15 + 32)  # gzip or zlib header
        doc = _first(pb, 2)
        note = _first(doc, 3) if doc is not None else None
        text = _first(note, 2) if note is not None else None
    except (zlib.error, ValueError):
        return None
    return text.decode("utf-8", "replace") if text is not None else None


# -------------------------------------------------------------------- parse
def _pick(con, cols: set, prefix: str) -> str | None:
    """The `prefix`N column filled on most note rows (ties: the highest number), as iLEAPP's _pick_note_column."""
    best, best_n, best_suffix = None, 0, -1
    for c in cols:
        if not re.fullmatch(re.escape(prefix) + r"\d*", c):
            continue
        n = con.execute(f"SELECT COUNT(*) FROM ZICCLOUDSYNCINGOBJECT o JOIN ZICNOTEDATA d ON d.ZNOTE = o.Z_PK "
                        f"WHERE o.{c} IS NOT NULL").fetchone()[0]
        suffix = int(c[len(prefix):] or 0)
        if n > best_n or (n == best_n > 0 and suffix > best_suffix):
            best, best_n, best_suffix = c, n, suffix
    return best


def parse(backup, sink) -> None:
    bf = backup.locate_db("NoteStore.sqlite", DOMAIN_PART)
    if not bf:
        sink.artifact("notes", "Notes", "missing", 0, "NoteStore.sqlite is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("notes", bf, path)
    con = open_sqlite_working(path)
    try:
        if not (has_table(con, "ZICCLOUDSYNCINGOBJECT") and has_table(con, "ZICNOTEDATA")):
            sink.artifact("notes", "Notes", "error", 0, "NoteStore.sqlite does not have the Notes tables Orchard reads.")
            return
        cols = table_columns(con, "ZICCLOUDSYNCINGOBJECT")
        dcols = table_columns(con, "ZICNOTEDATA")
        if not {"Z_PK"} <= cols or not {"ZNOTE", "ZDATA"} <= dcols:
            sink.artifact("notes", "Notes", "error", 0, "NoteStore.sqlite does not have the Notes columns Orchard reads.")
            return
        created_col = _pick(con, cols, "ZCREATIONDATE")
        account_col = _pick(con, cols, "ZACCOUNT")

        def c(name):
            return f"o.{name}" if name and name in cols else "NULL"
        rows = con.execute(f"""
            SELECT o.Z_PK AS pk, {c('ZTITLE1')} AS title, {c('ZSNIPPET')} AS snippet, {c(created_col)} AS created,
                   {c('ZMODIFICATIONDATE1')} AS modified, {c('ZISPASSWORDPROTECTED')} AS locked,
                   {c('ZPASSWORDHINT')} AS hint, {c('ZMARKEDFORDELETION')} AS deleted, {c('ZISPINNED')} AS pinned,
                   {c('ZIDENTIFIER')} AS identifier, {c('ZFOLDER')} AS folder_pk, {c(account_col)} AS account_pk,
                   d.ZDATA AS zdata
            FROM ZICCLOUDSYNCINGOBJECT o JOIN ZICNOTEDATA d ON d.ZNOTE = o.Z_PK
            ORDER BY o.Z_PK""").fetchall()
        folders = _names(con, cols, "ZTITLE2")
        accounts = _names(con, cols, "ZNAME")
        atts = _attachments(con, cols, backup, bf)
        n = locked_n = undecoded = 0
        for r in rows:
            locked = r["locked"] == 1
            flags = ["locked" if locked else None, "deleted" if r["deleted"] == 1 else None,
                     "pinned" if r["pinned"] == 1 else None]
            body, body_note = None, None
            if locked:
                body_note = "This note is locked with a password. Orchard does not try to open it."
                locked_n += 1
            else:
                body = note_text(r["zdata"])
                if body is None and r["zdata"]:
                    undecoded += 1
                    body_note = "The note's text is stored in a layout Orchard does not read. See Raw values."
            raw = raw_row(r)
            data = {"created": mac_to_unix(r["created"]), "modified": mac_to_unix(r["modified"]),
                    "folder": folders.get(r["folder_pk"]), "account": accounts.get(r["account_pk"]),
                    "locked": r["locked"], "hint": r["hint"], "deleted": r["deleted"], "pinned": r["pinned"],
                    "attachments": atts.get(r["pk"], []), "identifier": r["identifier"], "body_note": body_note,
                    "snippet": r["snippet"], "raw": raw}
            sink.item("note", data["modified"] or data["created"], "Note modified" if data["modified"] else "Note created",
                      r["title"] or r["snippet"] or "(untitled note)", body, None, flags, data, None, src,
                      "ZICCLOUDSYNCINGOBJECT", r["pk"])
            n += 1
    finally:
        con.close()
    bits = []
    if locked_n:
        bits.append(f"{locked_n} locked note{'s are' if locked_n != 1 else ' is'} listed without its text.")
    if undecoded:
        bits.append(f"The text of {undecoded} note{'s' if undecoded != 1 else ''} could not be decoded.")
    sink.artifact("notes", "Notes", "parsed", n, " ".join(bits))


def _names(con, cols, col) -> dict:
    """Z_PK -> stored name, for the rows that have `col` (folders: ZTITLE2, accounts: ZNAME)."""
    if col not in cols:
        return {}
    return {r[0]: r[1] for r in con.execute(f"SELECT Z_PK, {col} FROM ZICCLOUDSYNCINGOBJECT WHERE {col} IS NOT NULL")}


def _attachments(con, cols, backup, store_bf) -> dict:
    """note Z_PK -> [{name, type, file_id, path}] from the attachment rows (ZNOTE) and their media rows
    (ZATTACHMENT1). A file is linked only when exactly one file of that name sits under
    Accounts/<account>/Media/<media identifier>/ in the Notes domain (iLEAPP's rule)."""
    if not {"ZNOTE", "ZTYPEUTI"} <= cols:
        return {}
    media = {}
    if {"ZATTACHMENT1", "ZFILENAME", "ZIDENTIFIER"} <= cols:
        for r in con.execute("SELECT ZATTACHMENT1, ZFILENAME, ZIDENTIFIER FROM ZICCLOUDSYNCINGOBJECT "
                             "WHERE ZATTACHMENT1 IS NOT NULL"):
            media[r[0]] = (r[1], r[2])
    out: dict[int, list] = {}
    for r in con.execute("SELECT Z_PK, ZNOTE, ZTYPEUTI FROM ZICCLOUDSYNCINGOBJECT WHERE ZNOTE IS NOT NULL "
                         "AND ZTYPEUTI IS NOT NULL ORDER BY Z_PK"):
        name, ident = media.get(r[0], (None, None))
        hit = None
        if name and ident:
            found = [bf for bf in backup.search(basename=name, domain_substr=DOMAIN_PART)
                     if bf.domain == store_bf.domain and f"/Media/{ident}/" in "/" + bf.relative_path]
            hit = found[0] if len(found) == 1 else None
        out.setdefault(r[1], []).append({"name": name, "type": r[2], "file_id": hit.file_id if hit else None,
                                         "path": hit.relative_path if hit else None})
    return out
