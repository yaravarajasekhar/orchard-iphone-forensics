"""Voice Memos (CloudRecordings.db, or Recordings.db on older iOS).

Follows iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/voiceRecordings.py): ZCLOUDRECORDING of
CloudRecordings.db when present, otherwise ZRECORDING of Recordings.db; ZDATE is Mac absolute time. iLEAPP
notes that a stored ZPATH does not establish that the audio file is in the extraction, so Orchard looks the
file up in the backup (same folder as the database) and says whether it was found.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

FIELDS = {
    "voice_memo": [
        ("duration", "Duration (seconds)", "num"),
        ("path", "ZPATH (as stored)", "mono"),
        ("audio", "Recording", "mono"),
        ("database", "Read from", "mono"),
    ],
}


def _db(backup):
    for name in ("CloudRecordings.db", "Recordings.db"):
        hits = [bf for bf in backup.search(basename=name) if "Recordings" in bf.relative_path]
        if hits:
            return sorted(hits, key=lambda bf: (len(bf.relative_path), bf.domain))[0], name
    return None, None


def parse(backup, sink) -> None:
    bf, name = _db(backup)
    if not bf:
        sink.artifact("voice_memos", "Voice memos", "missing", 0, "No Voice Memos database is in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("voice_memos", bf, path)
    con = open_sqlite_working(path)
    table = "ZCLOUDRECORDING" if name == "CloudRecordings.db" else "ZRECORDING"
    label_col = "ZCUSTOMLABELFORSORTING" if table == "ZCLOUDRECORDING" else "ZCUSTOMLABEL"
    folder = bf.relative_path.rsplit("/", 1)[0]
    n = found = 0
    try:
        if not has_table(con, table):
            sink.artifact("voice_memos", "Voice memos", "error", 0, f"{name} has no {table} table.")
            return
        cols = table_columns(con, table)
        for r in con.execute(f"SELECT {select_list(cols, ('Z_PK', 'ZDATE', 'ZDURATION', label_col, 'ZPATH'))} "
                             f"FROM {table} ORDER BY ZDATE, Z_PK"):
            row = dict(r)
            stored = row["ZPATH"]
            audio = backup.find(bf.domain, f"{folder}/{stored.rsplit('/', 1)[-1]}") if stored else None
            found += bool(audio)
            data = {"duration": row["ZDURATION"], "path": stored,
                    "audio": audio.relative_path if audio else "Not in this backup", "database": name, "raw": raw_row(r)}
            sink.item("voice_memo", mac_to_unix(row["ZDATE"]), "Voice memo recorded", row[label_col] or "(no title)",
                      None, None, (), data, audio.file_id if audio else None, src, table, row["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact("voice_memos", "Voice memos", "parsed", n, f"{found} of {n} recordings are in this backup." if n else "")
