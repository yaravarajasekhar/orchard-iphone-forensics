"""A simulated iPhone so the whole flow can be tried without hardware.

Everything it produces is clearly marked as demo data.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from .. import synthetic

DEMO_UDID = synthetic.DEMO_UDID


def _write(path: Path, data: bytes, device_path: str) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return {"device_path": device_path, "local_path": path, "size": len(data), "device_mtime": None,
            "device_birthtime": None, "md5": hashlib.md5(data).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(), "complete": True}


def list_devices() -> list[dict]:
    return [{"udid": DEMO_UDID, "connection": "Demo", "demo": True}]


DEMO_SEED = 2026  # demo backups are deterministic, so an update sends only what changed


class DemoDevice:
    demo = True

    def __init__(self, udid: str = DEMO_UDID, speed: float = 1.0):
        self.udid = udid
        self.speed = speed

    def _sleep(self, s):
        time.sleep(s * self.speed)

    def connect(self):
        return self

    def info(self) -> dict:
        self._sleep(0.5)
        d = synthetic.DEMO_DEVICE
        return {"udid": self.udid, "device_name": d["DeviceName"] + " (demo)", "product_type": d["ProductType"],
                "ios_version": d["ProductVersion"], "build": d["BuildVersion"], "serial": d["SerialNumber"],
                "imei": d["IMEI"], "imei2": None, "phone_number": d["PhoneNumber"], "wifi_mac": "f0:99:b6:00:00:01",
                "bluetooth_mac": "f0:99:b6:00:00:02", "timezone": "Asia/Kolkata", "activation": "Activated",
                "paired": True, "will_encrypt": False, "data_capacity": 128_000_000_000,
                "data_available": 61_000_000_000, "data_used": 67_000_000_000, "photo_usage": 21_500_000_000, "demo": True,
                "device_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "raw": {}}

    def apps(self, sizes: bool = False) -> dict:
        self._sleep(0.3)
        names = {"net.whatsapp.WhatsApp": "WhatsApp", "ph.telegra.Telegraph": "Telegram",
                 "org.whispersystems.signal": "Signal", "com.burbn.instagram": "Instagram",
                 "com.phonepe.PhonePeApp": "PhonePe", "com.google.chrome.ios": "Chrome",
                 "com.microsoft.Office.Outlook": "Outlook"}
        return {bid: {"bundle_id": bid, "name": names.get(bid, bid), "version": v,
                      "file_sharing": bid == "com.phonepe.PhonePeApp", "data_bytes": 40_000_000, "app_bytes": 120_000_000}
                for bid, v in synthetic.APPS.items()}

    def probe(self) -> dict:
        self._sleep(0.4)
        return {"backup": True, "media": True, "crash_logs": True, "unified_logs": True, "shared_docs": True, "apps": True}

    def backup(self, dest: Path, password, temporary, log, progress, on_file=None) -> Path:
        dest.mkdir(parents=True, exist_ok=True)
        if temporary and password:
            log("Demo: temporary backup password set on the device.", "action")
        for i in range(1, 21):
            self._sleep(0.08)
            progress(i / 22)
        root = synthetic.make_backup(dest, encrypted=bool(password), password=password or "", udid=self.udid,
                                     seed=DEMO_SEED)
        if on_file:  # report each file as a real iPhone's backup would, in the device link's naming
            for p in sorted(root.glob("??/*")):
                on_file(f"{self.udid}/{p.parent.name}/{p.name}", None)
        progress(1.0)
        if temporary and password:
            log("Demo: temporary backup password removed from the device.", "action")
        return root

    def supports_incremental_update(self) -> bool:
        return True

    def backup_update(self, dest_parent: Path, password: str, set_password: bool, log, progress, on_file=None) -> dict:
        from . import linkguard
        if set_password:
            log("Demo: backup encryption turned on with the previous backup's password.", "action")
        log("Incremental backup started.")
        resolve = lambda root, p: Path(root) / p  # noqa: E731
        r = synthetic.simulate_incremental(dest_parent / self.udid, bool(password), password or "", self.udid, DEMO_SEED,
                                           filter_callback=linkguard.upload_guard(dest_parent, resolve, on_file),
                                           progress=lambda p: (self._sleep(0.01), progress(p / 100)))
        return {"root": str(dest_parent / self.udid), "sent": len(r["sent"])}

    def ensure_unlocked(self, log=lambda m, l="info": None, wait: float = 180) -> bool:
        self._sleep(0.05)
        return True

    def reset(self):
        pass

    def pull_media(self, dest: Path, log, progress):
        recs = []
        for i in range(1, 7):
            data = synthetic.make_png(seed=60 + i)
            recs.append(_write(dest / "DCIM" / "100APPLE" / f"IMG_10{i:02d}.PNG", data, f"/DCIM/100APPLE/IMG_10{i:02d}.PNG"))
            self._sleep(0.25)
            progress(i / 7, sum(r["size"] for r in recs))
        recs.append(_write(dest / "PhotoData" / "README-demo.txt", b"Demo device: Photos.sqlite would be here.",
                           "/PhotoData/README-demo.txt"))
        progress(1.0, sum(r["size"] for r in recs))
        return {"files": len(recs), "bytes": sum(r["size"] for r in recs), "found": len(recs), "records": recs}

    def pull_crash_logs(self, dest: Path, log, progress):
        dest.mkdir(parents=True, exist_ok=True)
        for i, name in enumerate(["WhatsApp-2026-11-12-221144.ips", "JetsamEvent-2026-11-14-081502.ips"]):
            (dest / name).write_text(json.dumps({"bug_type": "109", "timestamp": "2026-11-12 22:11:44.00 +0530",
                                                 "demo": True}))
            progress((i + 1) / 2)
            self._sleep(0.2)
        return {"files": 2}

    def collect_unified_logs(self, dest: Path, log, progress):
        out = dest / "system_logs.logarchive"
        out.mkdir(parents=True, exist_ok=True)
        (out / "Info.plist").write_text("demo")
        for i in range(5):
            self._sleep(0.2)
            progress((i + 1) / 5)
        return {"files": 1}

    def pull_shared_docs(self, bundle_ids, dest: Path, log, progress):
        recs = []
        for bid in bundle_ids:
            recs.append(_write(dest / bid / "export_2026-11.csv", b"date,amount,to\n2026-11-12,12000,sanjay.m@okaxis\n",
                               f"{bid}:/Documents/export_2026-11.csv"))
        progress(1.0)
        return {"files": len(recs), "bytes": sum(r["size"] for r in recs), "found": len(recs), "records": recs}

    def device_profile(self, dest: Path, log, progress):
        dest.mkdir(parents=True, exist_ok=True)
        files = {
            "device_values_root.json": self.info(),
            "lockdown_values.json": {"com.apple.mobile.battery": {"BatteryCurrentCapacity": 81, "BatteryIsCharging": True}},
            "apps_all.json": self.apps(),
            "diagnostics.json": {"battery": {"CycleCount": 412, "DesignCapacity": 3200}},
            "configuration_profiles.json": {"installed_profiles": {"OrderedIdentifiers": ["com.example.corp.mdm"]}},
            "provisioning_profiles.json": [],
            "home_screen_layout.json": [["com.apple.mobilephone", "net.whatsapp.WhatsApp"], ["ph.telegra.Telegraph"]],
        }
        for i, (name, obj) in enumerate(files.items()):
            (dest / name).write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
            progress((i + 1) / len(files))
            self._sleep(0.1)
        log("Demo: wallpaper not available on this device", "warning")
        return {"files": len(files), "saved": list(files)}

    def pull_sysdiagnose(self, dest: Path, log, progress, timeout=600):
        dest.mkdir(parents=True, exist_ok=True)
        from ..synthetic_forensics import make_sysdiagnose_tgz  # a small but real sysdiagnose archive
        make_sysdiagnose_tgz(dest / "sysdiagnose_2026.11.18_10-30-00+0530_iPhone-OS_iPhone_22B91.tar.gz")
        progress(1.0)
        return {"files": 1}
