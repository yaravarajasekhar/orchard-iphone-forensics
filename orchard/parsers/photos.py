"""Photos library (CameraRollDomain Media/PhotoData/Photos.sqlite).

Tables and columns follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/Ph001BasicAssetData.py,
Ph005HasLocations.py and photosMetadata.py): one row per asset in ZASSET (iOS 14 and later) or ZGENERICASSET
(iOS 12 and 13), original file names in ZADDITIONALASSETATTRIBUTES (joined on ZASSET.ZADDITIONALATTRIBUTES).
Times are Mac absolute time. A latitude/longitude of -180 means no location (iLEAPP shows it blank).
ZKIND 0 is a photo and 1 a video (iLEAPP's labels); any other code is shown as stored.
The file itself is Media/<ZDIRECTORY>/<ZFILENAME> in CameraRollDomain when it was backed up.
"""
from __future__ import annotations

from ..util import has_table, mac_to_unix, open_sqlite_working, table_columns
from .common import raw_row, select_list

DOMAIN, PATH = "CameraRollDomain", "Media/PhotoData/Photos.sqlite"
KINDS = {0: "Photo", 1: "Video"}

FIELDS = {
    "photo": [
        ("kind", "Type", None),
        ("original_filename", "Original file name", None),
        ("width", "Width (pixels)", "num"),
        ("height", "Height (pixels)", "num"),
        ("duration", "Duration (seconds)", "num"),
        ("latitude", "Latitude", "num"),
        ("longitude", "Longitude", "num"),
        ("added", "Added to the library", "time"),
        ("modified", "Modified", "time"),
        ("trashed_date", "Moved to Recently Deleted", "time"),
        ("hidden", "ZHIDDEN (as stored)", "raw"),
        ("trashed", "ZTRASHEDSTATE (as stored)", "raw"),
        ("favorite", "ZFAVORITE (as stored)", "raw"),
        ("in_backup", "File in this backup", None),
        ("path", "File", "mono"),
        ("uti", "File type (UTI)", "mono"),
        ("timezone", "Time zone name", None),
        ("exif_time", "EXIF time (as stored)", None),
        ("uuid", "Asset ID", "mono"),
    ],
}


def parse(backup, sink) -> None:
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        sink.artifact("photos", "Photos library", "missing", 0,
                      "Photos.sqlite is not in this backup. iCloud Photos may be on; check Photos settings on the device.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source("photos", bf, path)
    con = open_sqlite_working(path)
    try:
        table = "ZASSET" if has_table(con, "ZASSET") else "ZGENERICASSET" if has_table(con, "ZGENERICASSET") else None
        if not table:
            sink.artifact("photos", "Photos library", "error", 0, "Photos.sqlite has neither ZASSET nor ZGENERICASSET.")
            return
        cols = table_columns(con, table)
        sel = select_list(cols, ("Z_PK", "ZDATECREATED", "ZMODIFICATIONDATE", "ZADDEDDATE", "ZTRASHEDDATE",
                                 "ZDIRECTORY", "ZFILENAME", "ZKIND", "ZLATITUDE", "ZLONGITUDE", "ZHIDDEN",
                                 "ZTRASHEDSTATE", "ZFAVORITE", "ZWIDTH", "ZHEIGHT", "ZDURATION",
                                 "ZUNIFORMTYPEIDENTIFIER", "ZUUID", "ZADDITIONALATTRIBUTES"), "a")
        acols = table_columns(con, "ZADDITIONALASSETATTRIBUTES")
        join = ""
        if {"Z_PK"} <= acols and "ZADDITIONALATTRIBUTES" in cols:
            sel += ", " + select_list(acols, ("ZORIGINALFILENAME", "ZTIMEZONENAME", "ZEXIFTIMESTAMPSTRING"), "x")
            join = "LEFT JOIN ZADDITIONALASSETATTRIBUTES x ON x.Z_PK = a.ZADDITIONALATTRIBUTES"
        else:
            sel += ", NULL AS ZORIGINALFILENAME, NULL AS ZTIMEZONENAME, NULL AS ZEXIFTIMESTAMPSTRING"
        n = in_backup = 0
        for r in con.execute(f"SELECT {sel} FROM {table} a {join} ORDER BY a.ZDATECREATED, a.Z_PK"):
            row = dict(r)
            rel = f"Media/{row['ZDIRECTORY']}/{row['ZFILENAME']}" if row["ZDIRECTORY"] and row["ZFILENAME"] else None
            fbf = backup.find(DOMAIN, rel) if rel else None
            lat, lon = row["ZLATITUDE"], row["ZLONGITUDE"]
            if lat == -180 or lon == -180:
                lat = lon = None
            kind = KINDS.get(row["ZKIND"], f"code {row['ZKIND']}" if row["ZKIND"] is not None else None)
            flags = ["hidden" if row["ZHIDDEN"] == 1 else None, "trashed" if row["ZTRASHEDSTATE"] == 1 else None,
                     "favorite" if row["ZFAVORITE"] == 1 else None,
                     "located" if lat is not None and lon is not None else None,
                     "video" if row["ZKIND"] == 1 else None]
            data = {"kind": kind, "original_filename": row["ZORIGINALFILENAME"], "width": row["ZWIDTH"],
                    "height": row["ZHEIGHT"], "duration": row["ZDURATION"] if row["ZKIND"] == 1 else None,
                    "latitude": lat, "longitude": lon, "added": mac_to_unix(row["ZADDEDDATE"]),
                    "modified": mac_to_unix(row["ZMODIFICATIONDATE"]), "trashed_date": mac_to_unix(row["ZTRASHEDDATE"]),
                    "hidden": row["ZHIDDEN"], "trashed": row["ZTRASHEDSTATE"], "favorite": row["ZFAVORITE"],
                    "in_backup": "Yes" if fbf else "No", "path": rel, "uti": row["ZUNIFORMTYPEIDENTIFIER"],
                    "timezone": row["ZTIMEZONENAME"], "exif_time": row["ZEXIFTIMESTAMPSTRING"], "uuid": row["ZUUID"],
                    "raw": raw_row(r)}
            in_backup += bool(fbf)
            sink.item("photo", mac_to_unix(row["ZDATECREATED"]), "Photo or video created", row["ZFILENAME"],
                      row["ZORIGINALFILENAME"], None, flags, data, fbf.file_id if fbf else None, src, table, row["Z_PK"])
            n += 1
    finally:
        con.close()
    note = f"{in_backup:,} of {n:,} files are in this backup." if n else ""
    sink.artifact("photos", "Photos library", "parsed", n, note)
