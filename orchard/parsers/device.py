"""Device-level artifacts: installed apps, app permissions, network data use by app, Bluetooth devices,
SIM history, Lockdown Mode and keyboard text replacements.

Each part cites the iLEAPP module (github.com/abrignoni/iLEAPP, scripts/artifacts/) it follows and runs on
its own, so one unreadable file does not stop the others. Codes whose meaning is not published are shown
as stored.
"""
from __future__ import annotations

import plistlib

from .. import knowledge, nska
from ..util import has_table, jsonable, mac_to_unix, open_sqlite_working, table_columns, to_unix
from .common import raw_row, select_list

FIELDS = {
    "app_installed": [
        ("bundle_id", "Bundle ID", "mono"),
        ("version", "Version", None),
        ("last_used", "Snapshot last used (lastUsedDate)", "time"),
        ("snapshot_created", "Snapshot created (creationDate)", "time"),
        ("bundle_path", "Bundle path", "mono"),
        ("sandbox_path", "Data container", "mono"),
        ("listed_in", "Listed in", None),
    ],
    "permission": [
        ("service", "service (as stored)", "mono"),
        ("client", "client (as stored)", "mono"),
        ("client_type", "client_type (as stored)", "raw"),
        ("auth_value", "auth_value (as stored)", "raw"),
        ("auth_reason", "auth_reason (as stored)", "raw"),
        ("allowed", "allowed (as stored)", "raw"),
        ("prompt_count", "prompt_count (as stored)", "raw"),
        ("last_modified", "Last modified", "time"),
    ],
    "data_usage": [
        ("bundle", "Bundle (ZBUNDLENAME)", "mono"),
        ("process", "Process (ZPROCNAME)", "mono"),
        ("wifi_in", "Wi-Fi received (bytes)", "num"),
        ("wifi_out", "Wi-Fi sent (bytes)", "num"),
        ("wwan_in", "Mobile data received (bytes)", "num"),
        ("wwan_out", "Mobile data sent (bytes)", "num"),
        ("kind", "ZKIND (as stored)", "raw"),
        ("first_seen", "Process first seen (ZFIRSTTIMESTAMP)", "time"),
        ("last_seen", "Process last seen (ZTIMESTAMP)", "time"),
    ],
    "bluetooth_device": [
        ("address", "Address", "mono"),
        ("default_name", "Default name", None),
        ("user_name_key", "UserNameKey (as stored)", None),
        ("product_id", "DeviceIdProduct (as stored)", "raw"),
        ("last_seen_raw", "LastSeenTime (as stored)", "raw"),
        ("last_connection_raw", "LastConnectionTime (as stored)", "raw"),
        ("name_origin", "NameOrigin (as stored)", "raw"),
        ("uuid", "UUID", "mono"),
        ("file", "Read from", "mono"),
    ],
    "sim": [
        ("subscriber_id", "subscriber_id (as stored)", "mono"),
        ("subscriber_mdn", "subscriber_mdn (as stored)", "mono"),
        ("PhoneNumber", "PhoneNumber", "mono"),
        ("ReportedPhoneNumber", "ReportedPhoneNumber", "mono"),
        ("LastKnownICCI", "LastKnownICCI", "mono"),
        ("LastKnownICCID", "LastKnownICCID", "mono"),
        ("CDMANetworkPhoneNumberICCID", "CDMANetworkPhoneNumberICCID", "mono"),
        ("file", "Read from", "mono"),
    ],
    "setting": [
        ("key", "Key", "mono"),
        ("value", "Value (as stored)", "raw"),
        ("file", "Read from", "mono"),
    ],
    "text_replacement": [
        ("shortcut", "Shortcut", "mono"),
        ("phrase", "Phrase", None),
        ("was_deleted", "ZWASDELETED (as stored)", "raw"),
        ("unique_name", "ZUNIQUENAME", "mono"),
    ],
}


def parse(backup, sink) -> None:
    for aid, label, fn in (("apps_installed", "Apps installed", _apps), ("permissions", "App permissions", _tcc),
                           ("data_usage", "Network data use by app", _data_usage),
                           ("bluetooth", "Bluetooth devices", _bluetooth), ("sim", "SIM cards and numbers", _sim),
                           ("device_settings", "Lockdown Mode", _lockdown),
                           ("text_replacements", "Text replacements", _text_replacements)):
        try:
            fn(backup, sink, aid, label)
        except Exception as e:  # one unreadable file must not stop the other device artifacts
            sink.artifact(aid, label, "error", 0, f"{type(e).__name__}: {e}")


def _first(backup, basename, domains=None, under=None):
    hits = [bf for bf in backup.search(basename=basename)
            if (domains is None or bf.domain in domains) and (under is None or under in bf.relative_path)]
    hits.sort(key=lambda bf: (len(bf.relative_path), bf.domain, bf.relative_path))
    return hits[0] if hits else None


def _dates(obj, key, depth=0):
    """Every NSDate stored under `key` anywhere in a decoded archive, as Unix seconds."""
    out = []
    if depth > 40:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key and isinstance(v, dict) and "$date_mac" in v:
                t = mac_to_unix(v["$date_mac"])
                if t:
                    out.append(t)
            else:
                out += _dates(v, key, depth + 1)
    elif isinstance(obj, list):
        for v in obj:
            out += _dates(v, key, depth + 1)
    return out


# ------------------------------------------------------------ installed apps
def _apps(backup, sink, aid, label):
    """Info.plist / Manifest.plist list plus FrontBoard applicationState.db (iLEAPP applicationStateDB.py:
    compatibilityInfo for paths, XBApplicationSnapshotManifest for snapshot creationDate / lastUsedDate,
    which iLEAPP notes do not by themselves prove the app was used in the foreground)."""
    installed = backup.installed_apps()
    state = {}
    src = None
    bf = backup.find("HomeDomain", "Library/FrontBoard/applicationState.db")
    if bf:
        path = backup.extract_sqlite(bf)
        src = sink.source(aid, bf, path)
        con = open_sqlite_working(path)
        try:
            if all(has_table(con, t) for t in ("kvs", "application_identifier_tab", "key_tab")):
                for r in con.execute("SELECT a.application_identifier, k.key, v.value FROM kvs v "
                                     "LEFT JOIN application_identifier_tab a ON a.id = v.application_identifier "
                                     "LEFT JOIN key_tab k ON k.id = v.key"):
                    if r[0] and r[1] in ("compatibilityInfo", "XBApplicationSnapshotManifest") and r[2]:
                        try:
                            state.setdefault(r[0], {})[r[1]] = nska.unarchive(bytes(r[2]))
                        except Exception:
                            continue
        finally:
            con.close()
    bundles = sorted(set(installed) | set(state))
    n = 0
    for b in bundles:
        st = state.get(b, {})
        ci = st.get("compatibilityInfo") if isinstance(st.get("compatibilityInfo"), dict) else {}
        snap = st.get("XBApplicationSnapshotManifest")
        used, made = _dates(snap, "lastUsedDate"), _dates(snap, "creationDate")
        listed = [x for x, ok in (("backup app list", b in installed),
                                  ("applicationState.db", b in state)) if ok]
        data = {"bundle_id": b, "version": (installed.get(b) or {}).get("version"),
                "last_used": max(used) if used else None, "snapshot_created": max(made) if made else None,
                "bundle_path": ci.get("bundlePath"), "sandbox_path": ci.get("sandboxPath"),
                "listed_in": ", ".join(listed)}
        ts, ts_label = ((data["last_used"], "App snapshot last used") if data["last_used"] else
                        (data["snapshot_created"], "App snapshot taken") if data["snapshot_created"] else (None, None))
        sink.item("app_installed", ts, ts_label, knowledge.app_info(b)["name"], b, None, (), data, None,
                  src if b in state else None, "kvs" if b in state else "Installed Applications", None)
        n += 1
    sink.artifact(aid, label, "parsed" if bundles else "missing", n,
                  "" if bundles else "Neither the backup's app list nor applicationState.db is available.")


# --------------------------------------------------------------- permissions
def _tcc(backup, sink, aid, label):
    """TCC.db `access` (iLEAPP tcc.py). last_modified is Unix seconds. auth_value / allowed are shown as stored:
    iLEAPP cites no source for their meanings."""
    bf = backup.find("HomeDomain", "Library/TCC/TCC.db")
    if not bf:
        sink.artifact(aid, label, "missing", 0, "TCC.db is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source(aid, bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "access"):
            sink.artifact(aid, label, "error", 0, "TCC.db has no access table.")
            return
        cols = table_columns(con, "access")
        want = ("service", "client", "client_type", "auth_value", "auth_reason", "allowed", "prompt_count", "last_modified")
        for r in con.execute(f"SELECT rowid AS _rowid, {select_list(cols, want)} FROM access ORDER BY client, rowid"):
            row = dict(r)
            data = {k: row[k] for k in want}
            data["last_modified"] = to_unix(row["last_modified"]) if row["last_modified"] else None
            data["raw"] = raw_row(r)
            service = (row["service"] or "").replace("kTCCService", "") or row["service"]
            sink.item("permission", data["last_modified"], "Permission changed" if data["last_modified"] else None,
                      service, row["client"], None, (), data, None, src, "access", row["_rowid"])
            n += 1
    finally:
        con.close()
    sink.artifact(aid, label, "parsed", n, "")


# ---------------------------------------------------------------- data usage
def _data_usage(backup, sink, aid, label):
    """DataUsage.sqlite (iLEAPP DataUsage.py): ZLIVEUSAGE rows joined to ZPROCESS on ZHASPROCESS; Cocoa times.
    iLEAPP leaves out rows with ZKIND 257 without a documented reason; Orchard lists every row with ZKIND
    as stored."""
    bf = backup.find("WirelessDomain", "Library/Databases/DataUsage.sqlite")
    if not bf:
        sink.artifact(aid, label, "missing", 0, "DataUsage.sqlite is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source(aid, bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not (has_table(con, "ZLIVEUSAGE") and has_table(con, "ZPROCESS")):
            sink.artifact(aid, label, "error", 0, "DataUsage.sqlite lacks ZLIVEUSAGE or ZPROCESS.")
            return
        sel = select_list(table_columns(con, "ZLIVEUSAGE"), ("Z_PK", "ZTIMESTAMP", "ZKIND", "ZWIFIIN", "ZWIFIOUT",
                                                             "ZWWANIN", "ZWWANOUT"), "u")
        pc = table_columns(con, "ZPROCESS")
        sel += ", " + ", ".join(f"p.{c} AS P_{c}" if c in pc else f"NULL AS P_{c}"
                                for c in ("ZBUNDLENAME", "ZPROCNAME", "ZFIRSTTIMESTAMP", "ZTIMESTAMP"))
        for r in con.execute(f"SELECT {sel} FROM ZLIVEUSAGE u LEFT JOIN ZPROCESS p ON p.Z_PK = u.ZHASPROCESS "
                             f"ORDER BY u.ZTIMESTAMP, u.Z_PK"):
            row = dict(r)
            data = {"bundle": row["P_ZBUNDLENAME"], "process": row["P_ZPROCNAME"], "wifi_in": row["ZWIFIIN"],
                    "wifi_out": row["ZWIFIOUT"], "wwan_in": row["ZWWANIN"], "wwan_out": row["ZWWANOUT"],
                    "kind": row["ZKIND"], "first_seen": mac_to_unix(row["P_ZFIRSTTIMESTAMP"]),
                    "last_seen": mac_to_unix(row["P_ZTIMESTAMP"]), "raw": raw_row(r)}
            bundle = row["P_ZBUNDLENAME"]
            # iLEAPP shows the part of ZPROCNAME before the first "/" as the process name
            title = (knowledge.APPS[bundle]["name"] if bundle in knowledge.APPS
                     else (row["P_ZPROCNAME"] or "").split("/")[0] or bundle or "(unknown)")
            sink.item("data_usage", mac_to_unix(row["ZTIMESTAMP"]), "Network use recorded", title, bundle or row["P_ZPROCNAME"],
                      None, (), data, None, src, "ZLIVEUSAGE", row["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact(aid, label, "parsed", n, "")


# ----------------------------------------------------------------- bluetooth
def _bluetooth(backup, sink, aid, label):
    """com.apple.MobileBluetooth.devices.plist (iLEAPP bluetoothPairedReg.py; LastSeenTime as Unix seconds) and
    com.apple.MobileBluetooth.ledevices.paired.db PairedDevices (iLEAPP bluetoothPairedLE.py, which reports
    LastSeenTime and LastConnectionTime as stored, not converted)."""
    n = 0
    found = False
    bf = _first(backup, "com.apple.MobileBluetooth.devices.plist")
    if bf:
        found = True
        path = backup.extract(bf)
        src = sink.source(aid, bf, path)
        pl = plistlib.loads(path.read_bytes())
        for mac, e in (pl.items() if isinstance(pl, dict) else []):
            if not isinstance(e, dict):
                continue
            seen = to_unix(e.get("LastSeenTime"))
            data = {"address": mac, "default_name": e.get("DefaultName"), "user_name_key": e.get("UserNameKey"),
                    "product_id": e.get("DeviceIdProduct"), "last_seen_raw": e.get("LastSeenTime"),
                    "file": bf.relative_path.rsplit("/", 1)[-1], "raw": jsonable(e)}
            sink.item("bluetooth_device", seen, "Bluetooth device last seen" if seen else None,
                      e.get("Name") or e.get("DefaultName") or mac, mac, None, (), data, None, src, "plist", None)
            n += 1
    bf = _first(backup, "com.apple.MobileBluetooth.ledevices.paired.db")
    if bf:
        found = True
        path = backup.extract_sqlite(bf)
        src = sink.source(aid, bf, path)
        con = open_sqlite_working(path)
        try:
            if has_table(con, "PairedDevices"):
                cols = table_columns(con, "PairedDevices")
                want = ("Uuid", "Name", "NameOrigin", "Address", "ResolvedAddress", "LastSeenTime", "LastConnectionTime")
                for r in con.execute(f"SELECT rowid AS _rowid, {select_list(cols, want)} FROM PairedDevices"):
                    row = dict(r)
                    data = {"address": row["ResolvedAddress"] or row["Address"], "uuid": row["Uuid"],
                            "name_origin": row["NameOrigin"], "last_seen_raw": row["LastSeenTime"],
                            "last_connection_raw": row["LastConnectionTime"],
                            "file": bf.relative_path.rsplit("/", 1)[-1], "raw": raw_row(r)}
                    sink.item("bluetooth_device", None, None, row["Name"] or row["Address"] or "(no name)",
                              row["Address"], None, ("le",), data, None, src, "PairedDevices", row["_rowid"])
                    n += 1
        finally:
            con.close()
    sink.artifact(aid, label, "parsed" if found else "missing", n, "" if found else "No Bluetooth device list is in this backup.")


# ----------------------------------------------------------------------- SIM
_COMMCENTER_KEYS = ("PhoneNumber", "ReportedPhoneNumber", "LastKnownICCI", "LastKnownICCID", "CDMANetworkPhoneNumberICCID")


def _sim(backup, sink, aid, label):
    """CellularUsage.db subscriber_info (iLEAPP subscriberInfo.py: last_update_time is Cocoa; that subscriber_id
    is the ICCID and subscriber_mdn the number is not established, so both are shown under their column names)
    and com.apple.commcenter.plist (iLEAPP celWireless.py / imeiImsi.py key names)."""
    n = 0
    found = False
    bf = backup.find("WirelessDomain", "Library/Databases/CellularUsage.db")
    if bf:
        found = True
        path = backup.extract_sqlite(bf)
        src = sink.source(aid, bf, path)
        con = open_sqlite_working(path)
        try:
            if has_table(con, "subscriber_info"):
                cols = table_columns(con, "subscriber_info")
                for r in con.execute(f"SELECT rowid AS _rowid, {select_list(cols, ('subscriber_id', 'subscriber_mdn', 'last_update_time'))} "
                                     f"FROM subscriber_info ORDER BY last_update_time"):
                    data = {"subscriber_id": r["subscriber_id"], "subscriber_mdn": r["subscriber_mdn"],
                            "file": "CellularUsage.db", "raw": raw_row(r)}
                    sink.item("sim", mac_to_unix(r["last_update_time"]), "SIM record updated",
                              r["subscriber_mdn"] or r["subscriber_id"] or "(empty)", r["subscriber_id"], None, (), data,
                              None, src, "subscriber_info", r["_rowid"])
                    n += 1
        finally:
            con.close()
    bf = backup.find("WirelessDomain", "Library/Preferences/com.apple.commcenter.plist")
    if bf:
        found = True
        path = backup.extract(bf)
        src = sink.source(aid, bf, path)
        pl = plistlib.loads(path.read_bytes())
        if isinstance(pl, dict) and any(k in pl for k in _COMMCENTER_KEYS):
            data = {k: pl[k] for k in _COMMCENTER_KEYS if k in pl}
            data["file"] = "com.apple.commcenter.plist"
            sink.item("sim", None, None, pl.get("PhoneNumber") or pl.get("ReportedPhoneNumber") or "SIM settings",
                      pl.get("LastKnownICCI") or pl.get("LastKnownICCID"), None, (), data, None, src, "plist", None)
            n += 1
    sink.artifact(aid, label, "parsed" if found else "missing", n, "" if found else "No SIM records are in this backup.")


# ------------------------------------------------------------- Lockdown Mode
def _lockdown(backup, sink, aid, label):
    """LDMGlobalEnabled in .GlobalPreferences.plist (key as read by MVT, mvt/ios/modules/mixed/global_preferences.py;
    iLEAPP has no module for it). The value is shown as stored; a missing key is reported as missing."""
    bf = backup.find("HomeDomain", "Library/Preferences/.GlobalPreferences.plist")
    if not bf:
        sink.artifact(aid, label, "missing", 0, ".GlobalPreferences.plist is not in this backup.")
        return
    path = backup.extract(bf)
    src = sink.source(aid, bf, path)
    pl = plistlib.loads(path.read_bytes())
    present = isinstance(pl, dict) and "LDMGlobalEnabled" in pl
    value = pl.get("LDMGlobalEnabled") if present else None
    body = (f"LDMGlobalEnabled is {value!r} in .GlobalPreferences.plist." if present
            else "The LDMGlobalEnabled key is not in .GlobalPreferences.plist.")
    sink.item("setting", None, None, "Lockdown Mode", body, None, ("on",) if value is True else (),
              {"key": "LDMGlobalEnabled", "value": value if present else "(key not present)",
               "file": ".GlobalPreferences.plist"}, None, src, "plist", None)
    sink.artifact(aid, label, "parsed", 1, "")


# --------------------------------------------------------- text replacements
def _text_replacements(backup, sink, aid, label):
    """TextReplacements.db ZTEXTREPLACEMENTENTRY (iLEAPP textReplacements.py; ZTIMESTAMP is Cocoa)."""
    bf = backup.find("HomeDomain", "Library/KeyboardServices/TextReplacements.db")
    if not bf:
        sink.artifact(aid, label, "missing", 0, "TextReplacements.db is not in this backup.")
        return
    path = backup.extract_sqlite(bf)
    src = sink.source(aid, bf, path)
    con = open_sqlite_working(path)
    n = 0
    try:
        if not has_table(con, "ZTEXTREPLACEMENTENTRY"):
            sink.artifact(aid, label, "error", 0, "TextReplacements.db has no ZTEXTREPLACEMENTENTRY table.")
            return
        cols = table_columns(con, "ZTEXTREPLACEMENTENTRY")
        for r in con.execute(f"SELECT {select_list(cols, ('Z_PK', 'ZTIMESTAMP', 'ZSHORTCUT', 'ZPHRASE', 'ZWASDELETED', 'ZUNIQUENAME'))} "
                             f"FROM ZTEXTREPLACEMENTENTRY ORDER BY ZTIMESTAMP, Z_PK"):
            data = {"shortcut": r["ZSHORTCUT"], "phrase": r["ZPHRASE"], "was_deleted": r["ZWASDELETED"],
                    "unique_name": r["ZUNIQUENAME"], "raw": raw_row(r)}
            sink.item("text_replacement", mac_to_unix(r["ZTIMESTAMP"]), "Text replacement saved", r["ZSHORTCUT"],
                      r["ZPHRASE"], None, ("deleted",) if r["ZWASDELETED"] == 1 else (), data, None, src,
                      "ZTEXTREPLACEMENTENTRY", r["Z_PK"])
            n += 1
    finally:
        con.close()
    sink.artifact(aid, label, "parsed", n, "")
