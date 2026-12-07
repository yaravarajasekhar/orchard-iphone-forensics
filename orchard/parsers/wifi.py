"""Known Wi-Fi networks (SystemPreferencesDomain property lists).

Files and keys follow iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/appleWifiPlist.py):
com.apple.wifi.known-networks.plist (iOS 14 and later; one dictionary per network, the SSID as bytes, times
AddedAt, JoinedByUserAt, JoinedBySystemAt, UpdatedAt, LastDiscoveredAt, the BSSID under __OSSpecific__) and
com.apple.wifi.plist ("List of known networks" with SSID_STR, BSSID, lastJoined, lastAutoJoined) for older
versions. iLEAPP notes that what sets JoinedBySystemAt and JoinedByUserAt is not established, so both are
shown as stored; the timeline uses the later of the two (or lastJoined / lastAutoJoined on older iOS).
"""
from __future__ import annotations

import plistlib

from ..util import jsonable, to_unix

DOMAIN = "SystemPreferencesDomain"
NAMES = ("com.apple.wifi.known-networks.plist", "com.apple.wifi.plist")

FIELDS = {
    "wifi_network": [
        ("bssid", "BSSID", "mono"),
        ("added", "Added", "time"),
        ("joined_user", "JoinedByUserAt", "time"),
        ("joined_system", "JoinedBySystemAt", "time"),
        ("last_joined", "lastJoined", "time"),
        ("last_auto_joined", "lastAutoJoined", "time"),
        ("updated", "Updated", "time"),
        ("discovered", "Last discovered", "time"),
        ("security", "Security (as stored)", "raw"),
        ("hidden", "Hidden (as stored)", "raw"),
        ("add_reason", "AddReason (as stored)", "raw"),
        ("bundle", "Added by app", "mono"),
        ("portal", "Captive portal address", "url"),
        ("file", "Read from", "mono"),
    ],
}


def _ssid(v) -> str | None:
    if isinstance(v, (bytes, bytearray)):
        try:
            return bytes(v).decode("utf-8")
        except UnicodeDecodeError:
            return bytes(v).hex()
    return None if v is None else str(v)


def _bssid(v):
    """Each octet as two hex digits (a plist can store one without its leading zero), case as stored."""
    if not isinstance(v, str) or not v:
        return v or None
    return ":".join(o.zfill(2) for o in v.split(":"))


def parse(backup, sink) -> None:
    files = [bf for name in NAMES for bf in backup.search(basename=name, domain_substr=DOMAIN) if bf.domain == DOMAIN]
    if not files:
        if backup.encrypted:
            sink.artifact("wifi", "Known Wi-Fi networks", "missing", 0, "No Wi-Fi settings file is in this backup.")
        else:
            sink.artifact("wifi", "Known Wi-Fi networks", "needs_encrypted", 0,
                          "Apple only includes Wi-Fi settings in encrypted backups.")
        return
    n = 0
    for bf in files:
        path = backup.extract(bf)
        src = sink.source("wifi", bf, path)
        try:
            pl = plistlib.loads(path.read_bytes())
        except Exception as e:
            sink.artifact("wifi", "Known Wi-Fi networks", "error", n, f"{bf.relative_path}: {e}")
            return
        if not isinstance(pl, dict):
            continue
        name = bf.relative_path.rsplit("/", 1)[-1]
        if name == "com.apple.wifi.known-networks.plist":
            entries = [(k, v) for k, v in pl.items() if isinstance(v, dict)]
        else:
            entries = [(None, v) for v in pl.get("List of known networks") or [] if isinstance(v, dict)]
        for key, e in entries:
            os_ = e.get("__OSSpecific__") if isinstance(e.get("__OSSpecific__"), dict) else {}
            cap = e.get("CaptiveProfile") if isinstance(e.get("CaptiveProfile"), dict) else {}
            data = {"bssid": _bssid(os_.get("BSSID") or e.get("BSSID")), "added": to_unix(e.get("AddedAt")),
                    "joined_user": to_unix(e.get("JoinedByUserAt")), "joined_system": to_unix(e.get("JoinedBySystemAt")),
                    "last_joined": to_unix(e.get("lastJoined")), "last_auto_joined": to_unix(e.get("lastAutoJoined")),
                    "updated": to_unix(e.get("UpdatedAt") or e.get("lastUpdated")),
                    "discovered": to_unix(e.get("LastDiscoveredAt")),
                    "security": e.get("SupportedSecurityTypes"),
                    "hidden": e.get("Hidden"), "add_reason": e.get("AddReason"),
                    "bundle": e.get("BundleID"), "portal": cap.get("UserPortalURL"), "file": name,
                    "raw": jsonable(e)}
            joins = [t for t in (data["joined_user"], data["joined_system"], data["last_joined"],
                                 data["last_auto_joined"]) if t]
            ts, label = (max(joins), "Wi-Fi joined") if joins else (data["added"], "Wi-Fi network added")
            ssid = _ssid(e.get("SSID") if "SSID" in e else e.get("SSID_STR"))
            sink.item("wifi_network", ts, label if ts else None, ssid or key or "(no name)", None, None,
                      ("hidden",) if data["hidden"] is True else (), data, None, src, "plist", None)
            n += 1
    sink.artifact("wifi", "Known Wi-Fi networks", "parsed", n, "")
