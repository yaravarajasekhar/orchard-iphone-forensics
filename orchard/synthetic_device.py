"""Synthetic device-level artifacts for the synthetic backups (called from synthetic.add_ios_artifacts).

Installed-app state, app permissions, network data use, Bluetooth, SIM history, Lockdown Mode, text
replacements, CoreDuet interactions, Recents, Voice Memos, Maps history and Health. Table and column layouts
follow the iLEAPP modules each parser cites. All people, numbers and places are fictional.
"""
from __future__ import annotations

import datetime as dt
import plistlib
import random
import uuid
from plistlib import UID

from .synthetic import T0, _mac


def _when(hours: float) -> dt.datetime:
    return dt.datetime.fromtimestamp(T0 + hours * 3600, dt.timezone.utc).replace(tzinfo=None)


def keyed_archive(root) -> bytes:
    """A small NSKeyedArchiver writer: dicts with "$class" become that class, other dicts NSDictionary,
    lists NSArray, datetimes NSDate, strings objects; numbers and booleans stay inline."""
    objs: list = ["$null"]
    classes: dict = {}

    def cls(name, chain):
        if name not in classes:
            objs.append({"$classname": name, "$classes": chain})
            classes[name] = UID(len(objs) - 1)
        return classes[name]

    def enc(o):
        if o is None:
            return UID(0)
        if isinstance(o, (bool, int, float)):
            return o
        i = len(objs)
        objs.append(None)
        if isinstance(o, str):
            objs[i] = o
        elif isinstance(o, dt.datetime):
            t = (o.replace(tzinfo=dt.timezone.utc) - dt.datetime(2001, 1, 1, tzinfo=dt.timezone.utc)).total_seconds()
            objs[i] = {"NS.time": t, "$class": cls("NSDate", ["NSDate", "NSObject"])}
        elif isinstance(o, list):
            objs[i] = {"NS.objects": [enc(x) for x in o], "$class": cls("NSArray", ["NSArray", "NSObject"])}
        elif isinstance(o, dict) and "$class" in o:
            d = {k: enc(v) for k, v in o.items() if k != "$class"}
            d["$class"] = cls(o["$class"], [o["$class"], "NSObject"])
            objs[i] = d
        elif isinstance(o, dict):
            keys = list(o)
            objs[i] = {"NS.keys": [enc(k) for k in keys], "NS.objects": [enc(o[k]) for k in keys],
                       "$class": cls("NSDictionary", ["NSDictionary", "NSObject"])}
        else:
            objs[i] = str(o)
        return UID(i)

    top = enc(root)
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": top}, "$objects": objs},
                          fmt=plistlib.FMT_BINARY)


# ------------------------------------------------------------- app state
APP_STATE = {
    # bundle id: (snapshot created h, last used h)
    "net.whatsapp.WhatsApp": (190, 212),
    "ph.telegra.Telegraph": (150, 214),
    "com.phonepe.PhonePeApp": (34, 35),
    "com.google.chrome.ios": (60, None),
}


def _build_app_state(con, phase):
    from .synthetic import APPS
    con.executescript("""
    CREATE TABLE application_identifier_tab (id INTEGER PRIMARY KEY, application_identifier TEXT UNIQUE NOT NULL);
    CREATE TABLE key_tab (id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL);
    CREATE TABLE kvs (id INTEGER PRIMARY KEY, application_identifier INTEGER REFERENCES application_identifier_tab(id), key INTEGER REFERENCES key_tab(id), value BLOB, UNIQUE(application_identifier, key));
    INSERT INTO key_tab (id, key) VALUES (1, 'compatibilityInfo'), (2, 'XBApplicationSnapshotManifest'), (3, '_SBApplicationResultsKey');
    """)
    for i, bid in enumerate(sorted(APPS), start=1):
        con.execute("INSERT INTO application_identifier_tab VALUES (?, ?)", (i, bid))
        u = uuid.UUID(int=0x5A0000 + i)
        ci = keyed_archive({"$class": "LSApplicationCompatibilityInfo", "bundleIdentifier": bid,
                            "bundlePath": f"/private/var/containers/Bundle/Application/{str(u).upper()}/App.app",
                            "sandboxPath": f"/private/var/mobile/Containers/Data/Application/{str(uuid.UUID(int=0x5B0000 + i)).upper()}"})
        con.execute("INSERT INTO kvs (application_identifier, key, value) VALUES (?, 1, ?)", (i, ci))
        if bid in APP_STATE:
            made, used = APP_STATE[bid]
            snap = {"$class": "XBApplicationSnapshot", "identifier": str(uuid.UUID(int=0x5C0000 + i)).upper(),
                    "creationDate": _when(made), "relativePath": f"{bid}/sceneID:{bid}-default/snap.ktx"}
            if used is not None:
                snap["lastUsedDate"] = _when(used)
            group = {"$class": "XBApplicationSnapshotGroup", "identifier": f"sceneID:{bid}-default", "snapshots": [snap]}
            manifest = {"$class": "XBApplicationSnapshotManifestImpl", "version": 3,
                        "snapshots": {f"sceneID:{bid}-default": group}}
            con.execute("INSERT INTO kvs (application_identifier, key, value) VALUES (?, 2, ?)", (i, keyed_archive(manifest)))


def _build_tcc(con, phase):
    con.executescript("""
    CREATE TABLE access (service TEXT NOT NULL, client TEXT NOT NULL, client_type INTEGER NOT NULL, auth_value INTEGER NOT NULL, auth_reason INTEGER NOT NULL, auth_version INTEGER NOT NULL, csreq BLOB, policy_id INTEGER, indirect_object_identifier_type INTEGER, indirect_object_identifier TEXT NOT NULL DEFAULT 'UNUSED', indirect_object_code_identity BLOB, flags INTEGER, last_modified INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER)), pid INTEGER, pid_version INTEGER, boot_uuid TEXT NOT NULL DEFAULT 'UNUSED', last_reminded INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (service, client, client_type, indirect_object_identifier));
    """)
    rows = [("kTCCServiceCamera", "net.whatsapp.WhatsApp", 2, 2, -900), ("kTCCServiceMicrophone", "net.whatsapp.WhatsApp", 2, 2, -900),
            ("kTCCServiceAddressBook", "net.whatsapp.WhatsApp", 2, 2, -899), ("kTCCServiceAddressBook", "ph.telegra.Telegraph", 0, 2, -500),
            ("kTCCServicePhotos", "com.phonepe.PhonePeApp", 3, 2, -300), ("kTCCServiceCamera", "com.burbn.instagram", 0, 2, -700),
            ("kTCCServiceMicrophone", "ph.telegra.Telegraph", 2, 3, 149)]
    for service, client, auth, reason, h in rows:
        con.execute("INSERT INTO access (service, client, client_type, auth_value, auth_reason, auth_version, last_modified) "
                    "VALUES (?, ?, 0, ?, ?, 1, ?)", (service, client, auth, reason, int(T0 + h * 3600)))


def _build_data_usage(con, phase):
    con.executescript("""
    CREATE TABLE ZPROCESS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFIRSTTIMESTAMP TIMESTAMP, ZTIMESTAMP TIMESTAMP, ZBUNDLENAME VARCHAR, ZPROCNAME VARCHAR);
    CREATE TABLE ZLIVEUSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZKIND INTEGER, ZMETADATA INTEGER, ZTAG INTEGER, ZHASPROCESS INTEGER, ZTIMESTAMP TIMESTAMP, ZWIFIIN FLOAT, ZWIFIOUT FLOAT, ZWWANIN FLOAT, ZWWANOUT FLOAT);
    """)
    procs = [("net.whatsapp.WhatsApp", "WhatsApp/net.whatsapp.WhatsApp", -900, 212, 48.2e6, 9.1e6, 120.5e6, 22.4e6),
             ("ph.telegra.Telegraph", "Telegram/ph.telegra.Telegraph", -500, 214, 6.3e6, 1.2e6, 31.0e6, 4.8e6),
             ("org.whispersystems.signal", "Signal/org.whispersystems.signal", -200, 30, 0.4e6, 0.1e6, 2.2e6, 0.6e6),
             ("com.apple.mobilesafari", "MobileSafari/com.apple.mobilesafari", -900, 96, 22.0e6, 2.0e6, 5.5e6, 0.9e6),
             ("com.phonepe.PhonePeApp", "PhonePe/com.phonepe.PhonePeApp", -300, 35, 1.1e6, 0.3e6, 3.0e6, 0.7e6)]
    for i, (bundle, proc, first, last, wi, wo, mi, mo) in enumerate(procs, start=1):
        con.execute("INSERT INTO ZPROCESS VALUES (?, 3, 1, ?, ?, ?, ?)", (i, _mac(T0 + first * 3600), _mac(T0 + last * 3600), bundle, proc))
        con.execute("INSERT INTO ZLIVEUSAGE VALUES (?, 2, 1, 0, NULL, NULL, ?, ?, ?, ?, ?, ?)",
                    (i, i, _mac(T0 + last * 3600), wi, wo, mi, mo))


def bluetooth_devices() -> bytes:
    return plistlib.dumps({
        "A4:C3:F0:11:22:33": {"Name": "Innova Crysta", "DefaultName": "CAR MULTIMEDIA", "LastSeenTime": T0 + 125.5 * 3600,
                              "DeviceIdProduct": 4660, "DeviceIdVendor": 1452},
        "F8:4D:89:AA:BB:01": {"Name": "R. Nair’s AirPods Pro", "DefaultName": "AirPods Pro", "LastSeenTime": T0 + 213 * 3600,
                              "DeviceIdProduct": 8206, "UserNameKey": "AirPods Pro"},
    }, fmt=plistlib.FMT_BINARY)


def _build_ble_paired(con, phase):
    con.executescript("""
    CREATE TABLE PairedDevices (Uuid TEXT PRIMARY KEY, Name TEXT, NameOrigin INTEGER, Address TEXT, ResolvedAddress TEXT, LastSeenTime INTEGER, LastConnectionTime INTEGER);
    """)
    con.execute("INSERT INTO PairedDevices VALUES (?, 'Mi Smart Band 8', 1, 'Random D2:11:5B:7C:40:9A', 'Public C8:0F:10:22:33:44', ?, ?)",
                (str(uuid.UUID(int=0xB1E0001)).upper(), int(T0 + 210 * 3600), int(T0 + 200 * 3600)))


def _build_cellular(con, phase):
    con.executescript("""
    CREATE TABLE subscriber_info (subscriber_id TEXT PRIMARY KEY, subscriber_mdn TEXT, last_update_time REAL);
    """)
    con.execute("INSERT INTO subscriber_info VALUES ('8991000000000000017', '+919845011223', ?)", (_mac(T0 - 400 * 86400),))
    con.execute("INSERT INTO subscriber_info VALUES ('8991101200003204511', '+919731099887', ?)", (_mac(T0 + 3 * 86400),))


def _build_text_replacements(con, phase):
    con.executescript("""
    CREATE TABLE ZTEXTREPLACEMENTENTRY (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNEEDSSAVETOCLOUD INTEGER, ZWASDELETED INTEGER, ZTIMESTAMP TIMESTAMP, ZPHRASE VARCHAR, ZSHORTCUT VARCHAR, ZUNIQUENAME VARCHAR, ZREMOTERECORDINFO BLOB);
    """)
    for i, (short, phrase, h) in enumerate((("omw", "On my way!", -2000), ("upi1", "sanjay.m@okaxis", 33),
                                            ("acct", "A/c XX4412 HDFC Koramangala", 34)), start=1):
        con.execute("INSERT INTO ZTEXTREPLACEMENTENTRY VALUES (?, 1, 1, 0, 0, ?, ?, ?, ?, NULL)",
                    (i, _mac(T0 + h * 3600), phrase, short, str(uuid.UUID(int=0x7E000 + i)).upper()))


def _build_interactions(con, phase):
    con.executescript("""
    CREATE TABLE ZCONTACTS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZINCOMINGRECIPIENTCOUNT INTEGER, ZOUTGOINGRECIPIENTCOUNT INTEGER, ZCREATIONDATE TIMESTAMP, ZDISPLAYNAME VARCHAR, ZIDENTIFIER VARCHAR, ZPERSONID VARCHAR);
    CREATE TABLE ZINTERACTIONS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZDIRECTION INTEGER, ZISRESPONSE INTEGER, ZMECHANISM INTEGER, ZRECIPIENTCOUNT INTEGER, ZSENDER INTEGER, ZCREATIONDATE TIMESTAMP, ZENDDATE TIMESTAMP, ZSTARTDATE TIMESTAMP, ZBUNDLEID VARCHAR, ZCONTENTURL VARCHAR, ZTARGETBUNDLEID VARCHAR, ZUUID VARCHAR);
    INSERT INTO ZCONTACTS VALUES (1, 1, 1, 0, 0, NULL, 'Sanjay Vendor', '+919900155442', NULL), (2, 1, 1, 0, 0, NULL, NULL, 'priya.sharma@example.in', NULL), (3, 1, 1, 0, 0, NULL, 'S M', '+919900155442', NULL);
    """)
    rows = [(1, 1, "net.whatsapp.WhatsApp", 120.5, 0), (2, 0, "com.apple.MobileSMS", 0.1, 1), (1, 0, "net.whatsapp.WhatsApp", 144.3, 1),
            (3, 1, "ph.telegra.Telegraph", 150.2, 0), (3, 0, "ph.telegra.Telegraph", 150.4, 1)]
    for i, (sender, direction, bundle, h, resp) in enumerate(rows, start=1):
        t = _mac(T0 + h * 3600)
        con.execute("INSERT INTO ZINTERACTIONS VALUES (?, 2, 1, ?, ?, 4, 1, ?, ?, ?, ?, ?, NULL, ?, ?)",
                    (i, direction, resp, sender, t, t + 5, t, bundle, "com.apple.UIKit.activity.Message" if i == 2 else None,
                     str(uuid.UUID(int=0x1A7000 + i)).upper()))


def _build_recents(con, phase):
    con.executescript("""
    CREATE TABLE recents (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, sending_address TEXT, original_source TEXT, last_date INTEGER, dates TEXT, weight REAL, record_hash TEXT UNIQUE, count INTEGER, group_kind INTEGER);
    CREATE TABLE contacts (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, recent_id INTEGER, kind TEXT, address TEXT, display_name TEXT);
    CREATE TABLE metadata (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, recent_id INTEGER, key TEXT, value TEXT);
    """)
    for i, (addr, name, src, hs) in enumerate((("sanjay@vendorworks.example", "Sanjay Mehta", "com.apple.mobilemail", (30, 49)),
                                                ("finance.desk@example.in", None, "com.apple.mobilemail", (49,))), start=1):
        ms = [int((T0 + h * 3600) * 1000) for h in hs]
        con.execute("INSERT INTO recents VALUES (?, 'r.nair.demo@icloud.example', ?, ?, ?, 1.0, ?, ?, 0)",
                    (i, src, ms[-1], ",".join(map(str, ms)), f"h{i}", len(ms)))
        con.execute("INSERT INTO contacts (recent_id, kind, address, display_name) VALUES (?, 'email', ?, ?)", (i, addr, name))


VOICE_MEMO_FILE = "20260908 103012-5A1B2C3D.m4a"


def _build_voice_memos(con, phase):
    con.executescript("""
    CREATE TABLE ZCLOUDRECORDING (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFLAGS INTEGER, ZDATE TIMESTAMP, ZDURATION FLOAT, ZEVICTIONDATE TIMESTAMP, ZCUSTOMLABEL VARCHAR, ZCUSTOMLABELFORSORTING VARCHAR, ZENCRYPTEDTITLE VARCHAR, ZPATH VARCHAR, ZUNIQUEID VARCHAR);
    """)
    con.execute("INSERT INTO ZCLOUDRECORDING VALUES (1, 2, 1, 0, ?, 312.4, NULL, 'Meeting S.', 'Meeting S.', NULL, ?, ?)",
                (_mac(T0 + 145.5 * 3600), VOICE_MEMO_FILE, str(uuid.UUID(int=0x0E3001)).upper()))
    con.execute("INSERT INTO ZCLOUDRECORDING VALUES (2, 2, 1, 0, ?, 41.0, NULL, 'Koramangala 2', 'Koramangala 2', NULL, ?, ?)",
                (_mac(T0 + 170 * 3600), "20260909 112200-6B2C3D4E.m4a", str(uuid.UUID(int=0x0E3002)).upper()))


def _build_maps(con, phase):
    con.executescript("""
    CREATE TABLE Z_PRIMARYKEY (Z_ENT INTEGER PRIMARY KEY, Z_NAME VARCHAR, Z_SUPER INTEGER, Z_MAX INTEGER);
    CREATE TABLE ZHISTORYITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCREATETIME TIMESTAMP, ZMODIFICATIONTIME TIMESTAMP, ZQUERY VARCHAR, ZLOCATIONDISPLAY VARCHAR, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZMAPITEMSTORAGE BLOB, ZROUTEREQUESTSTORAGE BLOB);
    INSERT INTO Z_PRIMARYKEY VALUES (14, 'HistoryItem', 0, 3), (15, 'HistoryDirectionsItem', 14, 0), (16, 'HistoryPlaceItem', 14, 0), (17, 'HistorySearchItem', 14, 0);
    """)
    rows = [(17, 124.0, "meghana foods koramangala", None, None, None),
            (16, 124.1, None, "Meghana Foods, 80 Feet Rd, Koramangala", 12.9352, 77.6245),
            (15, 124.2, None, "Directions to Meghana Foods", None, None)]
    for i, (ent, h, q, disp, lat, lon) in enumerate(rows, start=1):
        con.execute("INSERT INTO ZHISTORYITEM VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, ?, NULL)",
                    (i, ent, _mac(T0 + h * 3600), _mac(T0 + h * 3600 + 30), q, disp, lat, lon,
                     bytes(random.Random(i).getrandbits(8) for _ in range(40)) if ent == 16 else None))


def _build_health(con, phase):
    con.executescript("""
    CREATE TABLE data_provenances (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, sync_provenance INTEGER, origin_product_type TEXT, origin_build TEXT, local_product_type TEXT, local_build TEXT, source_id INTEGER, device_id INTEGER, contributor_id INTEGER, source_version TEXT, tz_name TEXT);
    CREATE TABLE objects (data_id INTEGER PRIMARY KEY AUTOINCREMENT, uuid BLOB UNIQUE, provenance INTEGER, type INTEGER, creation_date REAL);
    CREATE TABLE samples (data_id INTEGER PRIMARY KEY, start_date REAL, end_date REAL, data_type INTEGER);
    CREATE TABLE quantity_samples (data_id INTEGER PRIMARY KEY, quantity REAL, original_quantity REAL, original_unit INTEGER);
    CREATE TABLE workouts (data_id INTEGER PRIMARY KEY, total_distance REAL, goal_type INTEGER, goal REAL, condenser_version INTEGER, condenser_date REAL);
    CREATE TABLE workout_activities (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, uuid BLOB UNIQUE, owner_id INTEGER, is_primary_activity INTEGER, activity_type INTEGER, location_type INTEGER, swimming_location_type INTEGER, lap_length BLOB, start_date REAL, end_date REAL, duration REAL, metadata BLOB);
    INSERT INTO data_provenances (sync_provenance, origin_product_type, origin_build, tz_name) VALUES (0, 'iPhone15,2', '22B83', 'Asia/Kolkata');
    """)
    did = 0
    for h, steps in ((124.0, 412), (125.0, 1890), (126.0, 233), (170.0, 3120), (171.0, 980)):
        did += 1
        con.execute("INSERT INTO objects (data_id, provenance, type, creation_date) VALUES (?, 1, 1, ?)", (did, _mac(T0 + (h + 1) * 3600)))
        con.execute("INSERT INTO samples VALUES (?, ?, ?, 7)", (did, _mac(T0 + h * 3600), _mac(T0 + (h + 1) * 3600)))
        con.execute("INSERT INTO quantity_samples VALUES (?, ?, ?, NULL)", (did, steps, steps))
    did += 1
    start = T0 + 170 * 3600 + 600
    con.execute("INSERT INTO objects (data_id, provenance, type, creation_date) VALUES (?, 1, 2, ?)", (did, _mac(start + 2700)))
    con.execute("INSERT INTO samples VALUES (?, ?, ?, 79)", (did, _mac(start), _mac(start + 2400)))
    con.execute("INSERT INTO workouts VALUES (?, 2.84, 0, 0, 1, NULL)", (did,))
    con.execute("INSERT INTO workout_activities (owner_id, is_primary_activity, activity_type, location_type, start_date, end_date, duration) "
                "VALUES (?, 1, 52, 3, ?, ?, 2400)", (did, _mac(start), _mac(start + 2400)))


def add(b, encrypted: bool) -> None:
    b.add_sqlite("HomeDomain", "Library/FrontBoard/applicationState.db", _build_app_state)
    b.add_sqlite("HomeDomain", "Library/TCC/TCC.db", _build_tcc)
    b.add_sqlite("WirelessDomain", "Library/Databases/DataUsage.sqlite", _build_data_usage)
    b.add_file("HomeDomain", "Library/Preferences/com.apple.MobileBluetooth.devices.plist", bluetooth_devices())
    b.add_sqlite("SysSharedContainerDomain-systemgroup.com.apple.bluetooth",
                 "Library/Database/com.apple.MobileBluetooth.ledevices.paired.db", _build_ble_paired)
    b.add_sqlite("WirelessDomain", "Library/Databases/CellularUsage.db", _build_cellular)
    b.add_file("WirelessDomain", "Library/Preferences/com.apple.commcenter.plist", plistlib.dumps(
        {"PhoneNumber": "+919731099887", "LastKnownICCI": "8991101200003204511", "SIMIsPresent": True}, fmt=plistlib.FMT_BINARY))
    b.add_file("HomeDomain", "Library/Preferences/.GlobalPreferences.plist", plistlib.dumps(
        {"AppleLocale": "en_IN", "AppleLanguages": ["en-IN", "hi-IN"], "LDMGlobalEnabled": False}, fmt=plistlib.FMT_BINARY))
    b.add_sqlite("HomeDomain", "Library/KeyboardServices/TextReplacements.db", _build_text_replacements)
    b.add_sqlite("HomeDomain", "Library/CoreDuet/People/interactionC.db", _build_interactions)
    b.add_sqlite("HomeDomain", "Library/Recents/Recents", _build_recents)
    vm = "AppDomainGroup-group.com.apple.VoiceMemos.shared"
    b.add_sqlite(vm, "Recordings/CloudRecordings.db", _build_voice_memos)
    b.add_file(vm, f"Recordings/{VOICE_MEMO_FILE}",
               b"\x00\x00\x00\x1cftypM4A \x00\x00\x00\x00M4A mp42isom" + bytes(random.Random(88).getrandbits(8) for _ in range(3000)),
               T0 + 146 * 3600)
    b.add_sqlite("AppDomainGroup-group.com.apple.Maps", "Maps/MapsSync_0.0.1", _build_maps)
    if encrypted:  # Apple only includes Health data in encrypted backups
        b.add_sqlite("HealthDomain", "Health/healthdb_secure.sqlite", _build_health)
