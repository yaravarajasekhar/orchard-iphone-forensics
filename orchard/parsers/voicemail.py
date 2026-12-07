"""Visual voicemail (HomeDomain Library/Voicemail/voicemail.db, audio as <ROWID>.amr beside it).

Tables, columns and file names follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/voicemail.py):
the voicemail table, the optional map table, and <ROWID>.amr / <ROWID>.transcript (a plist whose
transcriptionString is the text) in the same folder. iLEAPP reports `date` and `trashed_date` as stored
because their epoch is not documented; Orchard shows the stored value too, and reads the time with the
magnitude rule in common.cocoa_or_unix (a value above 978307200 would be after 2032 as Mac time, so it is
read as Unix seconds). `flags` is shown as stored.
"""
from __future__ import annotations

import plistlib

from ..util import has_table, open_sqlite_working, table_columns
from .common import cocoa_or_unix, raw_row, select_list

DOMAIN, FOLDER = "HomeDomain", "Library/Voicemail"

FIELDS = {
    "voicemail": [
        ("sender", "From", None),
        ("callback", "Callback number", None),
        ("receiver", "To", None),
        ("duration", "Duration (seconds)", "num"),
        ("date_raw", "date (as stored)", "raw"),
        ("trashed", "Deleted", "time"),
        ("trashed_raw", "trashed_date (as stored)", "raw"),
        ("flags", "flags (as stored)", "raw"),
        ("audio", "Recording", "mono"),
        ("confidence", "Transcript confidence (as stored)", "raw"),
    ],
}


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, FOLDER + "/voicemail.db")
    if not bf:
        sink.artifact("voicemail", "Voicemail", "missing", 0, "voicemail.db is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("voicemail", bf, path)
    con = open_sqlite_working(path)
    n = with_audio = 0
    try:
        if not has_table(con, "voicemail"):
            sink.artifact("voicemail", "Voicemail", "error", 0, "voicemail.db has no voicemail table.")
            return
        cols = table_columns(con, "voicemail")
        want = ("ROWID", "remote_uid", "date", "sender", "callback_num", "receiver", "duration", "trashed_date",
                "flags", "label")
        for r in con.execute(f"SELECT {select_list(cols, want)} FROM voicemail ORDER BY date, ROWID"):
            row = dict(r)
            audio = backup.find(DOMAIN, f"{FOLDER}/{row['ROWID']}.amr")
            text, conf = _transcript(backup, row["ROWID"])
            sender = row["sender"]
            name = sink.resolve(sender) if sender else None
            trashed = cocoa_or_unix(row["trashed_date"])
            data = {"sender": " ".join(x for x in (name, f"({sender})" if name else sender) if x) or None,
                    "callback": row["callback_num"], "receiver": row["receiver"], "duration": row["duration"],
                    "date_raw": row["date"], "trashed": trashed, "trashed_raw": row["trashed_date"],
                    "flags": row["flags"], "audio": audio.relative_path if audio else "Not in this backup",
                    "confidence": conf, "raw": raw_row(r)}
            with_audio += bool(audio)
            sink.item("voicemail", cocoa_or_unix(row["date"]), "Voicemail received", name or sender or "Unknown caller",
                      text, None, ("trashed",) if trashed else (), data, audio.file_id if audio else None, src,
                      "voicemail", row["ROWID"])
            n += 1
    finally:
        con.close()
    sink.artifact("voicemail", "Voicemail", "parsed", n,
                  f"{with_audio} of {n} recordings are in this backup." if n else "")


def _transcript(backup, rowid):
    tf = backup.find(DOMAIN, f"{FOLDER}/{rowid}.transcript")
    if not tf:
        return None, None
    try:
        pl = plistlib.loads(backup.read_bytes(tf))
    except Exception:
        return None, None
    if not isinstance(pl, dict):
        return None, None
    return pl.get("transcriptionString"), pl.get("confidence")
