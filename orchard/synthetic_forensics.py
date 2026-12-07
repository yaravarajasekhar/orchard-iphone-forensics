"""Synthetic fixtures for the spyware checks, keychain, record recovery and sysdiagnose pages.

Everything here is invented test data. The indicator values (orchard-test-ioc.example, orchardtestd, ...)
exist only in DEMO_INDICATORS, so a demo or test case shows matches without using real indicators.
"""
from __future__ import annotations

import hashlib
import io
import json
import plistlib
import sqlite3
import tarfile
import tempfile
import time
from pathlib import Path

T0 = 1788339600  # 2026-09-02 09:00 UTC: synthetic.T0, the start of the synthetic phone's story
MAC = 978307200

TEST_DOMAIN = "orchard-test-ioc.example"
TEST_PROCESS = "orchardtestd"
TEST_EMAIL = "orchard.test.ioc@example.com"
TEST_PROFILE = "6F1C2D3E-0000-4000-8000-0123456789AB"


def demo_indicators() -> bytes:
    """A STIX 2 bundle of invented indicators matching the synthetic backup."""
    mal = "malware--00000000-0000-4000-8000-000000000001"
    objs = [{"type": "malware", "spec_version": "2.1", "id": mal, "name": "Orchard test spyware (synthetic)",
             "is_family": False}]
    for i, pattern in enumerate([f"[domain-name:value='{TEST_DOMAIN}']", f"[process:name='{TEST_PROCESS}']",
                                 f"[email-addr:value='{TEST_EMAIL}']", f"[configuration-profile:id='{TEST_PROFILE}']",
                                 "[file:path='/private/var/db/com.apple.xpc.orchardtest/']",
                                 "[app:id='com.orchard.testspy']"], 1):
        iid = f"indicator--00000000-0000-4000-8000-{i:012d}"
        objs.append({"type": "indicator", "spec_version": "2.1", "id": iid, "pattern": pattern, "pattern_type": "stix",
                     "valid_from": "2026-01-01T00:00:00Z"})
        objs.append({"type": "relationship", "spec_version": "2.1", "id": f"relationship--00000000-0000-4000-9000-{i:012d}",
                     "relationship_type": "indicates", "source_ref": iid, "target_ref": mal})
    return json.dumps({"type": "bundle", "id": "bundle--00000000-0000-4000-8000-00000000000f", "objects": objs},
                      indent=1).encode()


def _has(b, domain, rel) -> bool:
    fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
    return any(r[0] == fid for r in b.rows)


def _datausage(con, phase):
    con.executescript("""
        CREATE TABLE ZPROCESS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFIRSTTIMESTAMP TIMESTAMP,
            ZTIMESTAMP TIMESTAMP, ZBUNDLENAME VARCHAR, ZPROCNAME VARCHAR);
        CREATE TABLE ZLIVEUSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZKIND INTEGER,
            ZHASPROCESS INTEGER, ZTIMESTAMP TIMESTAMP, ZWIFIIN FLOAT, ZWIFIOUT FLOAT, ZWWANIN FLOAT, ZWWANOUT FLOAT);
    """)
    t = T0 - MAC
    procs = [(1, "net.whatsapp.WhatsApp", "WhatsApp/net.whatsapp.WhatsApp"), (2, "com.apple.mobilesafari", "MobileSafari"),
             (3, None, TEST_PROCESS), (5, "com.phonepe.PhonePeApp", "PhonePe/com.phonepe.PhonePeApp")]  # 4 deleted
    for pk, bundle, name in procs:
        con.execute("INSERT INTO ZPROCESS VALUES (?,?,?,?,?,?,?)", (pk, 2, 1, t + pk * 3600, t + 86400 * 5, bundle, name))
    for pk, proc in ((1, 1), (2, 2), (3, 3), (4, 4), (5, 5)):  # row 4 points at the deleted process 4
        con.execute("INSERT INTO ZLIVEUSAGE VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (pk, 1, 1, 0, proc, t + 86400 * 5 + pk, 1024.0 * pk, 512.0, 0.0, 0.0))


def _tcc(con, phase):
    con.executescript("""
        CREATE TABLE access (service TEXT NOT NULL, client TEXT NOT NULL, client_type INTEGER NOT NULL,
            auth_value INTEGER NOT NULL, auth_reason INTEGER NOT NULL, auth_version INTEGER NOT NULL,
            last_modified INTEGER NOT NULL DEFAULT (CAST(strftime('%s','now') AS INTEGER)));
    """)
    for svc, client in (("kTCCServiceCamera", "net.whatsapp.WhatsApp"), ("kTCCServiceMicrophone", "net.whatsapp.WhatsApp"),
                        ("kTCCServiceAddressBook", "com.phonepe.PhonePeApp")):
        con.execute("INSERT INTO access VALUES (?,?,0,2,2,1,?)", (svc, client, T0 + 3600))


def _keychain_plist(b) -> bytes:
    from . import keychain

    def item(attrs, cls, n):
        ik = hashlib.sha256(f"item|{n}".encode()).digest()
        if cls in b.class_keys and cls not in keychain.THIS_DEVICE_ONLY:
            v = keychain.encrypt_item(attrs, cls, b.class_keys[cls], ik)
        else:  # a "this device only" item: wrapped with a key the backup does not hold
            v = keychain.encrypt_item(attrs, 7, hashlib.sha256(b"device-uid").digest(), ik)
            v = v[:4] + (cls).to_bytes(4, "little") + v[8:]
        return {"v_Data": v, "v_PersistentRef": hashlib.sha1(f"ref{n}".encode()).digest()}

    genp = [
        item({"agrp": "apple", "svce": "AirPort", "acct": "Mehta-Office-5G", "v_Data": b"tender@2026",
              "cdat": "20260910081500Z", "mdat": "20260910081500Z"}, 7, 1),
        item({"agrp": "apple", "svce": "AirPort", "acct": "JioFiber-Home", "v_Data": b"ravi9845",
              "cdat": "20250301120000Z", "mdat": "20250301120000Z"}, 7, 2),
        item({"agrp": "group.net.whatsapp.WhatsApp.shared", "svce": "net.whatsapp.WhatsApp", "acct": "auth-token",
              "v_Data": b"\x01\x02\x03synthetic-token", "mdat": "20261101090000Z"}, 6, 3),
        item({"agrp": "com.phonepe.PhonePeApp", "svce": "upi-pin-session", "acct": "ravi@ybl", "v_Data": b"s3ss10n",
              "mdat": "20261110082200Z"}, 7, 4),
        item({"agrp": "com.phonepe.PhonePeApp", "svce": "device-binding", "acct": "binding", "v_Data": b"bound"}, 10, 5),
    ]
    inet = [item({"agrp": "com.apple.cfnetwork", "srvr": "eproc.example.gov.in", "acct": "ravi.mehta",
                  "ptcl": "htps", "atyp": "form", "v_Data": b"Eproc#2026", "mdat": "20261103101000Z"}, 6, 6)]
    return plistlib.dumps({"genp": genp, "inet": inet, "keys": [], "cert": []}, fmt=plistlib.FMT_BINARY)


def add_forensic_fixtures(b, encrypted: bool) -> None:
    """Files the spyware checks and the keychain page read, unless the main builder already added them."""
    if not _has(b, "WirelessDomain", "Library/Databases/DataUsage.sqlite"):
        b.add_sqlite("WirelessDomain", "Library/Databases/DataUsage.sqlite", _datausage)
    if not _has(b, "HomeDomain", "Library/TCC/TCC.db"):
        b.add_sqlite("HomeDomain", "Library/TCC/TCC.db", _tcc)
    b.add_file("HomeDomain", "Library/Preferences/com.apple.identityservices.idstatuscache.plist", plistlib.dumps({
        "com.apple.madrid": {"mailto:sanjay.mehta@example.in": {"IDStatus": 1, "LookupDate": T0 - MAC + 86400},
                             f"mailto:{TEST_EMAIL}": {"IDStatus": 1, "LookupDate": T0 - MAC + 86400 * 3},
                             "tel:+919900155442": {"IDStatus": 1, "LookupDate": T0 - MAC + 86400 * 2}}},
        fmt=plistlib.FMT_BINARY))
    b.add_file("RootDomain", "Library/Caches/locationd/clients.plist", plistlib.dumps({
        "com.apple.Maps": {"Authorization": 2, "BundleId": "com.apple.Maps"},
        "net.whatsapp.WhatsApp": {"Authorization": 4, "BundleId": "net.whatsapp.WhatsApp"},
        f"/private/var/db/com.apple.xpc.orchardtest/{TEST_PROCESS}": {"Executable": f"/private/var/db/com.apple.xpc.orchardtest/{TEST_PROCESS}",
                                                                      "Authorization": 2}}, fmt=plistlib.FMT_BINARY))
    b.add_file("SysSharedContainerDomain-systemgroup.com.apple.configurationprofiles",
               "Library/ConfigurationProfiles/profile-5b3c9a.stub", plistlib.dumps({
                   "PayloadDisplayName": "Corporate Wi-Fi and VPN", "PayloadIdentifier": "com.example.corp.mdm",
                   "PayloadOrganization": "Example Infra Pvt Ltd", "PayloadUUID": "A1B2C3D4-1111-4222-8333-444455556666",
                   "PayloadType": "Configuration"}, fmt=plistlib.FMT_XML))
    if not _has(b, "HomeDomain", "Library/Preferences/.GlobalPreferences.plist"):
        b.add_file("HomeDomain", "Library/Preferences/.GlobalPreferences.plist", plistlib.dumps(
            {"AppleLanguages": ["en-IN", "hi-IN"], "AppleLocale": "en_IN", "LDMGlobalEnabled": False}, fmt=plistlib.FMT_BINARY))
    if encrypted and getattr(b, "class_keys", None):
        b.add_file("KeychainDomain", "keychain-backup.plist", _keychain_plist(b), prot=4)


def _powerlog_bytes() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "powerlog.PLSQL"
        con = sqlite3.connect(p)
        con.executescript("""
            CREATE TABLE PLBatteryAgent_EventBackward_Battery (ID INTEGER PRIMARY KEY, timestamp REAL, Level REAL);
            CREATE TABLE PLApplicationAgent_EventForward_Application (ID INTEGER PRIMARY KEY, timestamp REAL, identifier TEXT);
        """)
        for i in range(24):
            con.execute("INSERT INTO PLBatteryAgent_EventBackward_Battery VALUES (?,?,?)", (i + 1, T0 + 3600 * i, 90 - i))
        for i, app in enumerate(["net.whatsapp.WhatsApp", "com.phonepe.PhonePeApp", "com.apple.mobilesafari"]):
            con.execute("INSERT INTO PLApplicationAgent_EventForward_Application VALUES (?,?,?)", (i + 1, T0 + 600 * i, app))
        con.commit()
        con.close()
        return p.read_bytes()


INSTALL_LOG = """Tue Nov  3 09:12:41 2026 [112] <notice> (0x16f3b7000) -[MIClientConnection installURL:]: Install Successful for (Placeholder:com.phonepe.PhonePeApp); Staging: 0.01s; Waiting: 0.00s; Preflight: 0.00s; Install: 0.21s; OverallTime: 0.23s
Tue Nov  3 09:13:05 2026 [112] <notice> (0x16f3b7000) -[MIInstaller performInstallationWithError:]: Installing <MIInstallableBundle ID=com.phonepe.PhonePeApp; Version=24.10.28, ShortVersion=24.10.28>
Tue Nov  3 09:13:07 2026 [112] <notice> (0x16f3b7000) -[MIContainer makeContainerLiveReplacingContainer:reason:waitForDeletion:withError:]: Made container live for com.phonepe.PhonePeApp at /private/var/containers/Bundle/Application/5E6F7A8B-1C2D-4E3F-9A0B-1C2D3E4F5A6B
Tue Nov  3 09:13:09 2026 [112] <notice> (0x16f3b7000) -[MIClientConnection installURL:]: Install Successful for (Customer:com.phonepe.PhonePeApp); Staging: 0.02s; Waiting: 0.00s; Preflight: 0.01s; Install: 1.90s; OverallTime: 1.93s
Wed Nov 11 22:40:16 2026 [112] <notice> (0x16f443000) -[MIClientConnection uninstallIdentifiers:withOptions:completion:]: Uninstalling identifier org.telegram.messenger.lite
Wed Nov 11 22:40:17 2026 [112] <notice> (0x16f443000) -[MIContainer _destroyContainerWithError:]: Destroying container org.telegram.messenger.lite with persona 1F2E3D4C-5B6A-4789-8A9B-0C1D2E3F4A5B at /private/var/mobile/Containers/Data/Application/7A6B5C4D-3E2F-4A1B-8C9D-0E1F2A3B4C5D
Thu Nov 12 08:02:55 2026 [112] <notice> (0x16f3b7000) main: Reboot detected
Fri Nov 13 19:21:30 2026 [112] <notice> (0x16f4cf000) -[MIInstaller _installWithError:]: Attempting Delta patch update of net.whatsapp.WhatsApp from 25.30.74 (25.30.74) to 25.31.72 (25.31.72)
Fri Nov 13 19:21:44 2026 [112] <notice> (0x16f4cf000) -[MIClientConnection installURL:]: Install Successful for (Customer:net.whatsapp.WhatsApp); Staging: 0.40s; Waiting: 0.00s; Preflight: 0.10s; Install: 6.00s; OverallTime: 6.50s
"""


def shutdown_log() -> str:
    lines = []
    for n, (ts, clients, delays) in enumerate([
            (T0 + 86400 * 2, [(331, "/usr/libexec/mobileassetd")], 1),
            (T0 + 86400 * 6, [(118, "/System/Library/PrivateFrameworks/CoreMediaStream.framework/Support/mstreamd"),
                              (4123, f"/private/var/db/com.apple.xpc.orchardtest/{TEST_PROCESS}")], 6)]):
        for d in range(delays):
            lines.append(f"After {d * 2.5 + 0.5:.1f}s, these clients are still here:")
            for pid, path in clients:
                lines.append(f"\t\tremaining client pid: {pid} ({path})")
        lines.append(f"SIGTERM: [{ts}]")
    return "\n".join(lines) + "\n"


def make_sysdiagnose_tgz(dest: Path) -> Path:
    """A small sysdiagnose archive with an install log, a shutdown log and a power log."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = "sysdiagnose_2026.11.18_10-30-00+0530_iPhone-OS_iPhone_22B91"
    members = {f"{base}/logs/MobileInstallation/mobile_installation.log.0": INSTALL_LOG.encode(),
               f"{base}/system_logs.logarchive/Extra/shutdown.log": shutdown_log().encode(),
               f"{base}/logs/powerlogs/powerlog_2026-11-18_10-30_5A1B2C3D.PLSQL": _powerlog_bytes()}
    with tarfile.open(dest, "w:gz") as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            ti.mtime = T0 + 86400 * 77
            tf.addfile(ti, io.BytesIO(data))
    return dest


def carve_fixture(path: Path) -> dict:
    """A database with rows deleted in free blocks, on freelist pages and only in the WAL (for tests)."""
    path = Path(path)
    con = sqlite3.connect(path)
    con.execute("PRAGMA secure_delete=OFF")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE message (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT, handle_id INTEGER, date INTEGER, is_from_me INTEGER)")
    for i in range(1, 301):
        con.execute("INSERT INTO message (text, handle_id, date, is_from_me) VALUES (?,?,?,?)",
                    (f"message {i}: tender amount Rs {i * 1000}", i % 7, 700000000000000000 + i, i % 2))
    con.commit()
    con.execute("DELETE FROM message WHERE ROWID IN (5, 150)")
    con.execute("DELETE FROM message WHERE ROWID BETWEEN 250 AND 300")
    con.commit()
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.execute("DELETE FROM message WHERE ROWID = 20")
    con.execute("UPDATE message SET text = 'edited' WHERE ROWID = 30")
    con.commit()
    # copy while the connection is open: closing would checkpoint the WAL into the main file
    import shutil
    out = path.with_name("copy-" + path.name)
    shutil.copyfile(path, out)
    shutil.copyfile(str(path) + "-wal", str(out) + "-wal")
    con.close()
    return {"db": out, "wal": Path(str(out) + "-wal"), "deleted": {5, 150, 20, *range(250, 301)}, "changed": {30}}
