"""What can be acquired from an iPhone, by iOS version and by live probe.

Everything here is logical / advanced-logical acquisition over Apple's normal
device services. It needs an unlocked phone that trusts this computer (iOS 11+
asks for the passcode to trust). Full file system extraction is not possible
over these services and is listed as unavailable so nobody assumes otherwise.
"""
from __future__ import annotations

SERVICES = {
    "backup": "com.apple.mobilebackup2",
    "media": "com.apple.afc",
    "crash_logs": "com.apple.crashreportcopymobile",
    "unified_logs": "com.apple.os_trace_relay",
    "shared_docs": "com.apple.mobile.house_arrest",
    "apps": "com.apple.mobile.installation_proxy",
}


def _v(version: str | None) -> tuple:
    try:
        return tuple(int(x) for x in str(version).split(".")[:2])
    except (TypeError, ValueError):
        return (0, 0)


def build_plan(ios_version: str | None, *, will_encrypt=None, probe: dict | None = None,
               shared_apps: list | None = None, used_bytes: int | None = None) -> list[dict]:
    """Return the acquisition checklist.

    status: ready | action | unavailable | unknown
    `probe` maps item id -> True/False from a live service check; when absent
    the status is the expected one for this iOS version.
    """
    v = _v(ios_version)
    items = []

    def add(**kw):
        kw.setdefault("default", kw.get("status") == "ready")
        kw.setdefault("options", {})
        if probe is not None and kw["id"] in probe and kw["status"] in ("ready", "action"):
            if not probe[kw["id"]]:
                kw["status"] = "unavailable"
                kw["default"] = False
                kw["note"] = (kw.get("note", "") + " The device refused this service when Orchard tested it.").strip()
        items.append(kw)

    add(id="device_info", label="Device details and app list", status="ready", required=True,
        gives="Model, iOS version, serial, IMEI, phone number, every installed app with its version.",
        note="Always taken. Nothing on the phone is changed.")

    add(id="device_profile", label="Device profile", status="ready",
        gives="Every lockdown value, the full app list including system apps, battery and Wi-Fi diagnostics, "
              "installed configuration and MDM profiles, provisioning profiles (sideloaded or enterprise apps), "
              "home-screen layout and wallpaper.",
        note="Takes seconds. Read-only.")

    if will_encrypt is True:
        bnote = ("This iPhone already encrypts its backups. Enter that backup password. If nobody knows it, "
                 "it can be removed on the phone with Settings › General › Transfer or Reset › Reset › "
                 "Reset All Settings (keeps user data, changes device settings — record it).")
        if v >= (17, 3):
            bnote += " With Stolen Device Protection on, that reset may need Face ID and a one-hour delay."
        bopts = {"password_mode": "known"}
    else:
        bnote = ("Orchard sets a temporary backup password so Apple includes call history, Safari history, "
                 "Health and saved passwords, then removes it when the backup ends. The phone may ask for "
                 "its passcode. Both changes are written to the audit log.")
        bopts = {"password_mode": "temporary"}
    add(id="backup", label="Encrypted backup", status="ready", recommended=True,
        gives="Messages (iMessage, SMS, RCS), WhatsApp, contacts, call history, notes, photos, app data that "
              "apps allow in backups, Safari history, Health, saved passwords.",
        missing="Apps that exclude themselves from backups (for example Telegram and Signal).",
        note=bnote + ("" if v >= (10, 0) or v == (0, 0) else
                      " Orchard reads backups from iOS 10 and later; older formats are not parsed yet."),
        estimate_bytes=used_bytes, options=bopts)

    add(id="media", label="Media folder", status="ready",
        gives="Camera roll photos and videos, the Photos database (PhotoData), downloads, recordings.",
        note="Copied as it is on the phone, with original timestamps. Can be large.")

    add(id="crash_logs", label="Crash and diagnostic logs", status="ready",
        gives="App crash reports, memory (Jetsam) events and analytics logs — useful for app usage and "
              "timeline. Logs are copied, never deleted from the phone.")

    if v >= (10, 0) or v == (0, 0):
        add(id="unified_logs", label="System logs", status="ready", default=False,
            gives="Unified log archive: unlocks, app launches, network and system events (recent days).",
            note="Slow and large. Open the .logarchive with a unified-log parser.")
    else:
        add(id="unified_logs", label="System logs", status="unavailable", gives="", note="Needs iOS 10 or later.")

    sa = shared_apps or []
    add(id="shared_docs", label="Files shared by apps", status="ready" if sa or probe is None else "unavailable",
        default=bool(sa),
        gives="The Documents folder of apps that allow file sharing with a computer"
              + (f" ({len(sa)} on this phone)." if sa else "."),
        note="" if sa or probe is None else "No installed app allows file sharing.",
        options={"apps": sa})

    add(id="sysdiagnose", label="Sysdiagnose", status="action", default=False,
        gives="A full diagnostic bundle with system logs and state.",
        note="Trigger it on the phone: press both volume buttons and the side button for about a second. "
             "Orchard then waits for it and copies it (never deletes it from the phone).")

    add(id="ffs", label="Full file system", status="unavailable", default=False,
        gives="Everything, including data apps keep out of backups (Telegram, Signal, keychain items).",
        note="Not possible over Apple's standard services. It needs a dedicated extraction tool.")
    return items
