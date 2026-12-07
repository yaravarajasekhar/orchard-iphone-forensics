"""Real iPhone access through pymobiledevice3 (pip install pymobiledevice3).

pymobiledevice3 is asyncio-based: a lockdown connection belongs to the event
loop that created it. Orchard therefore runs every library call on ONE
long-lived event loop in a background thread (`_call`), and opens services the
way the library expects (`async with Service(...)`). Calling asyncio.run() per
call — what v0.1.0 did — breaks with "Future attached to a different loop".

Nothing here deletes anything from the device (crash logs are pulled with
erase=False; sysdiagnose with erase=False).
"""
from __future__ import annotations

import asyncio
import contextlib
import csv
import datetime as dt
import hashlib
import inspect
import json
import os
import posixpath
import threading
from pathlib import Path

from ..util import jsonable, long_path, safe_component, DISK_RESERVE, DiskFull, free_space
from .plan import SERVICES


class DeviceError(RuntimeError):
    pass


def is_lock_error(e: BaseException) -> bool:
    """True when the iPhone refused because it is locked (PasswordRequiredError / 'PasswordProtected')."""
    text = f"{type(e).__name__} {e}".lower()
    return "passwordrequired" in text or "passwordprotected" in text or "protected with a passcode" in text


# time limits (seconds) so a phone that stops answering never leaves the UI waiting forever
CONNECT_TIMEOUT = 75
INFO_TIMEOUT = 45
APPS_TIMEOUT = 60
SERVICE_TIMEOUT = 10
RESTORE_WAIT = 300  # how long to wait for an unlock so the temporary backup password can be removed
AFC_CONCURRENCY = 8          # files copied at once over one AFC session (requests are multiplexed)
CHUNK = 4 * 1024 * 1024      # AFC's maximum single read

# Read-only lockdown domains saved by the device profile step
LOCKDOWN_DOMAINS = [
    None, "com.apple.disk_usage", "com.apple.disk_usage.factory", "com.apple.mobile.battery",
    "com.apple.international", "com.apple.mobile.wireless_lockdown", "com.apple.mobile.iTunes",
    "com.apple.mobile.data_sync", "com.apple.mobile.sync_data_class", "com.apple.mobile.tethered_sync",
    "com.apple.mobile.mobile_application_usage", "com.apple.mobile.backup", "com.apple.mobile.nikita",
    "com.apple.mobile.restriction", "com.apple.mobile.user_preferences", "com.apple.mobile.lockdownd",
    "com.apple.mobile.software_behavior", "com.apple.mobile.internal", "com.apple.fairplay",
    "com.apple.iTunes", "com.apple.mobile.ldwatch", "com.apple.xcode.developerdomain",
    "com.apple.Accessibility", "com.apple.PurpleBuddy", "com.apple.mobile.chaperone",
    "com.apple.mobile.third_party_termination", "com.apple.mobile.lockdown_cache", "com.apple.mobile.debug",
    "com.apple.fmip", "com.apple.mobile.iTunes.store",
]


# ------------------------------------------------------------ event loop
class _LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True, name="orchard-device-loop")
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def call(self, fn, *args, **kwargs):
        async def runner():
            return await _aw(fn(*args, **kwargs))
        return asyncio.run_coroutine_threadsafe(runner(), self.loop).result()


_LOOP: _LoopThread | None = None
_LOOP_LOCK = threading.Lock()


def _call(fn, *args, **kwargs):
    """Run `fn(*args)` on the shared device loop and wait for its result."""
    global _LOOP
    with _LOOP_LOCK:
        if _LOOP is None:
            _LOOP = _LoopThread()
    return _LOOP.call(fn, *args, **kwargs)


async def _within(seconds, aw, what):
    """Await `aw` but give up after `seconds` with a message the examiner can act on."""
    try:
        return await asyncio.wait_for(_aw(aw), timeout=seconds)
    except asyncio.TimeoutError:
        raise DeviceError(f"{what} took longer than {seconds} seconds.") from None


async def _aw(x):
    """Await x if it is awaitable (works with async and older sync library versions)."""
    return await x if inspect.isawaitable(x) else x


@contextlib.asynccontextmanager
async def _open(svc):
    """Enter a service as the library expects, and always close it."""
    if hasattr(svc, "__aenter__"):
        async with svc as s:
            yield s
        return
    try:
        yield svc
    finally:
        await _close(svc)


async def _close(svc):
    for name in ("aclose", "close"):
        m = getattr(svc, name, None)
        if m:
            with contextlib.suppress(Exception):
                await _aw(m())
            return


async def _try_kwargs(fn, variants):
    """Call fn with the first keyword set the installed library version accepts."""
    last = None
    for kw in variants:
        try:
            return await _aw(fn(**kw))
        except TypeError as e:
            last = e
            continue
    raise last or TypeError("no compatible signature")


# -------------------------------------------------------------- module api
def library_status() -> dict:
    try:
        import pymobiledevice3  # noqa: F401
        try:
            from importlib.metadata import version
            ver = version("pymobiledevice3")
        except Exception:
            ver = "unknown"
        return {"ok": True, "version": ver}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}",
                "fix": "Install it with: pip install pymobiledevice3  (on Windows, also install iTunes or "
                       "Apple Devices so the Apple USB driver is present)"}


def list_devices() -> list[dict]:
    if not library_status()["ok"]:
        return []
    from pymobiledevice3.usbmux import list_devices as _ld
    out = []
    for d in _call(_ld):
        out.append({"udid": d.serial, "connection": getattr(d, "connection_type", "USB"), "demo": False})
    # one entry per device (a phone can appear over USB and Wi-Fi)
    seen, uniq = set(), []
    for d in sorted(out, key=lambda x: x["connection"] != "USB"):
        if d["udid"] not in seen:
            seen.add(d["udid"])
            uniq.append(d)
    return uniq


class RealDevice:
    demo = False

    def __init__(self, udid: str):
        self.udid = udid
        self.lockdown = None

    # ------------------------------------------------------------ connect
    async def _connect(self):
        if self.lockdown is not None:
            return self.lockdown
        from pymobiledevice3.lockdown import create_using_usbmux
        try:
            self.lockdown = await asyncio.wait_for(_try_kwargs(create_using_usbmux, [
                {"serial": self.udid, "autopair": True, "pair_timeout": max(5, CONNECT_TIMEOUT - 15)},
                {"serial": self.udid, "autopair": True},
            ]), timeout=CONNECT_TIMEOUT)
        except asyncio.TimeoutError:
            raise DeviceError(f"The iPhone did not answer within {CONNECT_TIMEOUT} seconds. Unlock it, keep the screen on, "
                              "tap Trust if it asks, enter the passcode, then choose the device again.") from None
        except Exception as e:
            name = type(e).__name__
            if "Password" in name or "Locked" in name:
                raise DeviceError("Unlock the iPhone and keep the screen on, then try again.") from e
            if "Pair" in name or "Trust" in name:
                raise DeviceError("Tap ‘Trust’ on the iPhone and enter its passcode, then try again.") from e
            raise DeviceError(f"Could not talk to the iPhone ({name}: {e}).") from e
        return self.lockdown

    async def _reset(self):
        if self.lockdown is not None:
            await _close(self.lockdown)
        self.lockdown = None

    def connect(self):
        return _call(self._connect)

    def reset(self):
        """Drop the cached connection (phone re-plugged, relocked, or a new session)."""
        _call(self._reset)

    def ensure_unlocked(self, log=lambda m, l="info": None, wait: float = 180) -> bool:
        """Return once the iPhone accepts service connections; wait (up to `wait` s) while it is locked."""
        return _call(self._ensure_unlocked, log, wait)

    async def _ensure_unlocked(self, log, wait):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + wait
        told = False
        while True:
            try:
                ld = await self._connect()
                conn = await asyncio.wait_for(_aw(ld.start_lockdown_service("com.apple.mobile.installation_proxy")),
                                              timeout=SERVICE_TIMEOUT)
                await _close(conn)
                if told:
                    log("iPhone unlocked. Continuing.")
                return True
            except Exception as e:
                if not (is_lock_error(e) or isinstance(e, (asyncio.TimeoutError, DeviceError))):
                    raise
                if isinstance(e, DeviceError) and not is_lock_error(e):
                    await self._reset()
            if not told:
                log("The iPhone is locked. Unlock it and keep the screen on — Orchard is waiting.", "action")
                told = True
            if loop.time() > deadline:
                raise DeviceError(f"The iPhone stayed locked for {int(wait)} seconds. Unlock it and start again. "
                                  "Tip: set Auto-Lock to Never during acquisition.")
            await asyncio.sleep(2)

    async def _value(self, domain=None, key=None):
        ld = await self._connect()
        try:
            return await _aw(ld.get_value(domain=domain, key=key))
        except Exception:
            return None

    # --------------------------------------------------------------- info
    def info(self) -> dict:
        try:
            return _call(self._info_limited)
        except DeviceError:
            raise
        except Exception:
            # a stale connection (phone re-plugged / relocked): reconnect once
            _call(self._reset)
            return _call(self._info_limited)

    async def _info_limited(self) -> dict:
        await self._connect()  # has its own limit and message
        return await _within(INFO_TIMEOUT, self._info(), "Reading device details")

    async def _info(self) -> dict:
        ld = await self._connect()
        vals = getattr(ld, "all_values", None) or await self._value() or {}
        disk = await self._value("com.apple.disk_usage") or {}
        total = disk.get("TotalDataCapacity") or disk.get("TotalDiskCapacity")
        avail = disk.get("TotalDataAvailable")
        return {
            "udid": vals.get("UniqueDeviceID", self.udid), "device_name": vals.get("DeviceName"),
            "product_type": vals.get("ProductType"), "ios_version": vals.get("ProductVersion"),
            "build": vals.get("BuildVersion"), "serial": vals.get("SerialNumber"),
            "imei": vals.get("InternationalMobileEquipmentIdentity"),
            "imei2": vals.get("InternationalMobileEquipmentIdentity2"),
            "phone_number": vals.get("PhoneNumber"), "wifi_mac": vals.get("WiFiAddress"),
            "bluetooth_mac": vals.get("BluetoothAddress"), "timezone": vals.get("TimeZone"),
            "activation": vals.get("ActivationState"), "paired": True,
            "will_encrypt": bool(await self._value("com.apple.mobile.backup", "WillEncrypt")),
            "data_capacity": total, "data_available": avail,
            "data_used": (total - avail) if total and avail else None,
            "photo_usage": disk.get("PhotoUsage") or disk.get("CameraUsage") or None,
            "device_time": dt.datetime.now(dt.timezone.utc).isoformat(),
            "raw": {k: v for k, v in vals.items() if isinstance(v, (str, int, float, bool))},
        }

    def apps(self, sizes: bool = False) -> dict:
        return _call(self._apps_limited, sizes)

    async def _apps_limited(self, sizes):
        await self._connect()
        # asking iOS for every app's size can take minutes, so it is off by default
        return await _within(APPS_TIMEOUT * (2 if sizes else 1), self._apps(sizes), "Listing installed apps")

    async def _apps(self, sizes: bool = False) -> dict:
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
        ld = await self._connect()
        async with _open(InstallationProxyService(lockdown=ld)) as ip:
            variants = [{"application_type": "User", "calculate_sizes": True}] if sizes else []
            apps = await _try_kwargs(ip.get_apps, variants + [
                {"application_type": "User"},
                {"app_types": ["User"]},
                {},
            ])
        out = {}
        for bid, a in (apps or {}).items():
            if a.get("ApplicationType") not in (None, "User"):
                continue
            out[bid] = {
                "bundle_id": bid, "name": a.get("CFBundleDisplayName") or a.get("CFBundleName") or bid,
                "version": a.get("CFBundleShortVersionString") or a.get("CFBundleVersion"),
                "file_sharing": bool(a.get("UIFileSharingEnabled")),
                "data_bytes": a.get("DynamicDiskUsage"), "app_bytes": a.get("StaticDiskUsage"),
            }
        return out

    def probe(self) -> dict:
        return _call(self._probe)

    async def _probe(self) -> dict:
        ld = await self._connect()
        res = {}
        for item, svc in SERVICES.items():
            try:
                conn = await asyncio.wait_for(_aw(ld.start_lockdown_service(svc)), timeout=SERVICE_TIMEOUT)
                await asyncio.wait_for(_close(conn), timeout=5)
                res[item] = True
            except Exception:
                res[item] = False
        return res

    # -------------------------------------------------------- acquisition
    def backup(self, dest: Path, password, temporary, log, progress, on_file=None) -> Path:
        self.temp_password_left = False
        return _call(self._backup, dest, password, temporary, log, progress, on_file)

    def remove_backup_password(self, password: str, log=lambda m, l="info": None) -> bool:
        """Turn backup encryption off again with the given password (used by `orchard unset-password`)."""
        return _call(self._try_remove, password, log) == "ok"

    async def _backup(self, dest: Path, password, temporary, log, progress, on_file=None) -> Path:
        from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
        ld = await self._connect()
        dest.mkdir(parents=True, exist_ok=True)
        set_temp = False
        if temporary and password:
            log("Setting a temporary backup password. The iPhone may ask for its passcode.", "action")
            async with _open(Mobilebackup2Service(ld)) as mb:
                await _aw(mb.change_password(str(dest), old="", new=password))
            set_temp = True
        try:
            log("Backup started. Keep the iPhone unlocked and connected.")
            kw = {}
            if on_file and self.supports_incremental_update():  # the library can tell us each file as it lands
                def watch(bf):
                    try:
                        on_file(bf.file_name, getattr(bf, "device_name", None))
                    except Exception:  # reporting must never stop the backup
                        pass
                    return True  # keep every file
                kw["filter_callback"] = watch
            async with _open(Mobilebackup2Service(ld)) as mb:
                await self._guarded(_aw(mb.backup(full=True, backup_directory=str(dest),
                                                  progress_callback=lambda p: progress(float(p) / 100), **kw)),
                                    dest, "The backup stopped")
        finally:
            if set_temp:
                self.temp_password_left = not await self._remove_temp_password(dest, password, log)
        root = dest / self.udid
        if not root.exists():
            cands = [c for c in dest.iterdir() if (c / "Manifest.plist").exists()]
            if cands:
                root = cands[0]
        return root

    def supports_incremental_update(self) -> bool:
        """The installed library can filter received files (needed to keep the original evidence safe)."""
        try:
            import inspect
            from pymobiledevice3.services import device_link  # noqa: F401
            from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
            return "filter_callback" in inspect.signature(Mobilebackup2Service.backup).parameters
        except Exception:
            return False

    def backup_update(self, dest_parent: Path, password: str, set_password: bool, log, progress, on_file=None) -> dict:
        """Incremental backup into `dest_parent`, which holds a hard-linked copy of the previous backup."""
        return _call(self._backup_update, dest_parent, password, set_password, log, progress, on_file)

    async def _backup_update(self, dest_parent: Path, password, set_password, log, progress, on_file):
        from pymobiledevice3.services import device_link as dlm
        from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
        from . import linkguard
        linkguard.install(dlm)  # before any DeviceLink exists: it binds its handlers on creation
        guard = linkguard.upload_guard(dest_parent, dlm.resolve_device_path, on_file)
        ld = await self._connect()
        if set_password:
            log("Turning backup encryption on with the previous backup's password, so the iPhone can send only "
                "what changed. The iPhone may ask for its passcode.", "action")
            async with _open(Mobilebackup2Service(ld)) as mb:
                await _aw(mb.change_password(str(dest_parent), old="", new=password))
        log("Incremental backup started. Keep the iPhone unlocked and connected.")
        async with _open(Mobilebackup2Service(ld)) as mb:
            await self._guarded(_aw(mb.backup(full=False, backup_directory=str(dest_parent), filter_callback=guard,
                                              progress_callback=lambda p: progress(float(p) / 100))),
                                dest_parent, "The backup update stopped")
        return {"root": str(dest_parent / self.udid)}

    async def _try_remove(self, password: str, log, attempts: int = 5) -> str:
        """Turn backup encryption off with `password`.

        Returns "ok", "refused" (the iPhone answered and said no: wrong password) or "failed"
        (no usable answer after retries: dropped connection, locked phone, ...).
        """
        from pymobiledevice3.services.mobilebackup2 import Mobilebackup2Service
        import tempfile
        work = Path(tempfile.mkdtemp(prefix="orchard-pw-"))  # needs a folder, not the (maybe full) case drive
        self._last_pw_error = None
        for attempt in range(1, attempts + 1):
            try:
                ld = await self._connect()
                async with _open(Mobilebackup2Service(ld)) as mb:
                    await asyncio.wait_for(_aw(mb.change_password(str(work), old=password, new="")), timeout=90)
                return "ok"
            except Exception as e:
                self._last_pw_error = e
                if "reported an error" in str(e) or "ErrorCode" in str(e):
                    return "refused"
                if is_lock_error(e):
                    log("The iPhone is locked. Unlock it so Orchard can put the backup setting back.", "action")
                    with contextlib.suppress(Exception):
                        await self._ensure_unlocked(log, RESTORE_WAIT)
                elif attempt < attempts:
                    # after a failed backup the old connection is dead; start clean and give the phone a moment
                    log(f"Retrying ({type(e).__name__}: {e}).", "info")
                    await self._reset()
                    await asyncio.sleep(3 * attempt)
        return "failed"

    async def _remove_temp_password(self, dest: Path, password: str, log):
        """Undo the temporary backup password set for this acquisition."""
        r = await self._try_remove(password, log)
        if r == "ok":
            log("Temporary backup password removed from the iPhone.", "action")
            return True
        log(f"Could not remove the temporary backup password ({self._last_pw_error}). With the iPhone connected and "
            f"unlocked run `python -m orchard unset-password`, or turn off Encrypt local backup in Finder / Apple "
            f"Devices with the password recorded in the audit log.", "error")
        return False

    def remove_leftover_password(self, candidates: list, log=lambda m, l="info": None):
        """Try the temporary passwords earlier Orchard runs could not remove. Returns the one that worked."""
        return _call(self._remove_leftover, list(candidates), log)

    async def _remove_leftover(self, candidates, log):
        log("Backup encryption is on with a temporary password from an earlier Orchard run. Removing it first, "
            "so the iPhone is back as it was. The iPhone may ask for its passcode.", "action")
        for pw in candidates:
            r = await self._try_remove(pw, log, attempts=3)
            if r == "ok":
                log("Leftover temporary backup password removed from the iPhone.", "action")
                return pw
            if r == "failed":
                break
        return None

    @staticmethod
    async def _guarded(aw, dest: Path, what: str):
        """Run `aw`, but cancel it if the case drive drops below DISK_RESERVE (the device sees a closed
        connection and abandons the operation, which is far better than a half-written case)."""
        task = asyncio.ensure_future(aw)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=2)
                if done:
                    return task.result()
                free = free_space(dest)
                if free < DISK_RESERVE:
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task
                    raise DiskFull(dest, free, what)
        finally:
            if not task.done():
                task.cancel()

    async def _afc_pull(self, afc, src: str, dest: Path, log, progress, label: str = "", quiet_denied=False) -> dict:
        """Copy every regular file under `src` to `dest`.

        Fast: the directory walk and the copies run concurrently over the one AFC
        session (AFC multiplexes requests), and each file is hashed (MD5 + SHA-256)
        while it is written, so nothing is read twice. Device modification times are
        kept. Names that Windows cannot store are made safe; the original device path
        is recorded in the returned file list.
        """
        sem = asyncio.Semaphore(AFC_CONCURRENCY)
        files: list = []
        dest.mkdir(parents=True, exist_ok=True)
        stop: dict = {}  # set when the case drive is nearly full; remaining copies are skipped

        async def stat(full):
            async with sem:
                try:
                    return full, await _aw(afc.stat(full))
                except Exception:
                    return full, None

        async def walk(p):
            try:
                async with sem:
                    names = await _aw(afc.listdir(p))
            except Exception as e:
                denied = "PERM_DENIED" in str(e) or "status: 10" in str(e)
                if denied and quiet_denied:
                    return
                if denied:
                    log(f"Not readable over USB (iOS protects it): {p}", "info")
                else:
                    log(f"Skipped {p}: {e}", "warning")
                return
            entries = await asyncio.gather(*(stat(posixpath.join(p, n)) for n in names if n not in (".", "..")))
            subdirs = []
            for full, st in entries:
                if not st:
                    continue
                kind = st.get("st_ifmt")
                if kind == "S_IFDIR":
                    subdirs.append(full)
                elif kind == "S_IFREG":
                    files.append((full, int(st.get("st_size") or 0), st.get("st_mtime"), st.get("st_birthtime")))
            if subdirs:
                await asyncio.gather(*(walk(d) for d in subdirs))

        await walk(src)
        total = sum(f[1] for f in files) or 1
        state = {"done": 0, "copied": 0}
        records = []

        def local_for(full):
            rel = full[len(src):] if full.startswith(src) else full
            parts = [safe_component(x) for x in rel.split("/") if x not in ("", ".", "..")]
            return dest.joinpath(*parts)

        async def copy(full, size, mtime, btime):
            if stop:
                return
            out = local_for(full)
            async with sem:
                if stop:
                    return
                free = free_space(dest)
                if free - size < DISK_RESERVE:
                    stop["reason"] = str(DiskFull(dest, free, "Copying stopped"))
                    return
                try:
                    os.makedirs(long_path(out.parent), exist_ok=True)
                    md5, sha = hashlib.md5(), hashlib.sha256()
                    h = await _aw(afc.fopen(full, "r"))
                    written = 0
                    try:
                        with open(long_path(out), "wb") as f:
                            left = size
                            while left > 0:
                                b = await _aw(afc.fread(h, min(left, CHUNK)))
                                if not b:
                                    break
                                f.write(b)
                                md5.update(b)
                                sha.update(b)
                                left -= len(b)
                                written += len(b)
                                state["done"] += len(b)
                                progress(state["done"] / total, state["done"])
                    finally:
                        await _aw(afc.fclose(h))
                except OSError as e:
                    if getattr(e, "errno", None) == 28:  # the drive filled anyway (another program wrote to it)
                        stop["reason"] = str(DiskFull(dest, free_space(dest), "Copying stopped"))
                        with contextlib.suppress(OSError):
                            os.remove(long_path(out))  # a cut-off copy is not evidence
                        return
                    log(f"Could not copy {full}: {e}", "warning")
                    return
                except Exception as e:
                    log(f"Could not copy {full}: {e}", "warning")
                    return
            if isinstance(mtime, dt.datetime):
                ts = mtime.timestamp()
                with contextlib.suppress(OSError):
                    os.utime(long_path(out), (ts, ts))
            state["copied"] += 1
            records.append({"device_path": full, "local_path": out, "size": written,
                            "device_mtime": mtime.isoformat() if isinstance(mtime, dt.datetime) else None,
                            "device_birthtime": btime.isoformat() if isinstance(btime, dt.datetime) else None,
                            "md5": md5.hexdigest(), "sha256": sha.hexdigest(),
                            "complete": written == size})

        await asyncio.gather(*(copy(*f) for f in files))
        if stop:
            log(f"{stop['reason']} Copied {state['copied']} of {len(files)} files; those are hashed and kept.", "error")
            return {"files": state["copied"], "bytes": state["done"], "found": len(files), "records": records,
                    "incomplete": stop["reason"]}
        progress(1.0, state["done"])
        return {"files": state["copied"], "bytes": state["done"], "found": len(files), "records": records}

    def pull_media(self, dest: Path, log, progress):
        return _call(self._pull_media, dest, log, progress)

    async def _pull_media(self, dest, log, progress):
        from pymobiledevice3.services.afc import AfcService
        ld = await self._connect()
        async with _open(AfcService(lockdown=ld)) as afc:
            return await self._afc_pull(afc, "/", dest, log, progress)

    def pull_crash_logs(self, dest: Path, log, progress):
        return _call(self._pull_crash_logs, dest, log, progress)

    async def _pull_crash_logs(self, dest, log, progress):
        from pymobiledevice3.services.crash_reports import CrashReportsManager
        dest.mkdir(parents=True, exist_ok=True)
        ld = await self._connect()
        async with _open(CrashReportsManager(ld)) as crm:
            await self._guarded(_try_kwargs(crm.pull, [
                {"out": str(dest), "entry": "/", "erase": False, "progress_bar": False},
                {"out": str(dest), "entry": "/", "erase": False},
            ]), dest, "Copying crash logs stopped")
        progress(1.0)
        n = sum(1 for p in dest.rglob("*") if p.is_file())
        return {"files": n, "bytes": sum(p.stat().st_size for p in dest.rglob("*") if p.is_file())}

    def collect_unified_logs(self, dest: Path, log, progress):
        return _call(self._collect_unified_logs, dest, log, progress)

    async def _collect_unified_logs(self, dest, log, progress):
        from pymobiledevice3.services.os_trace import OsTraceService
        dest.mkdir(parents=True, exist_ok=True)
        ld = await self._connect()
        log("Collecting the system log archive. This can take several minutes.")
        async with _open(OsTraceService(lockdown=ld)) as ot:
            await self._guarded(_aw(ot.collect(str(dest / "system_logs.logarchive"))), dest, "Collecting system logs stopped")
        progress(1.0)
        files = [p for p in dest.rglob("*") if p.is_file()]
        return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}

    def pull_shared_docs(self, bundle_ids: list, dest: Path, log, progress):
        return _call(self._pull_shared_docs, bundle_ids, dest, log, progress)

    async def _pull_shared_docs(self, bundle_ids, dest, log, progress):
        from pymobiledevice3.services.house_arrest import HouseArrestService
        ld = await self._connect()
        out = {"files": 0, "bytes": 0, "found": 0, "records": []}
        for i, bid in enumerate(bundle_ids):
            try:
                if hasattr(HouseArrestService, "create"):
                    ha = await _aw(HouseArrestService.create(lockdown=ld, bundle_id=bid, documents_only=True))
                else:
                    ha = HouseArrestService(lockdown=ld, bundle_id=bid, documents_only=True)
                async with _open(ha) as svc:
                    r = await self._afc_pull(svc, "/Documents", dest / safe_component(bid), log, lambda p, b=None: None)
                    if r["found"] == 0 and not r.get("incomplete"):
                        r = await self._afc_pull(svc, "/", dest / safe_component(bid), log, lambda p, b=None: None,
                                                 quiet_denied=True)
                for k in ("files", "bytes", "found"):
                    out[k] += r[k]
                for rec in r["records"]:
                    rec["device_path"] = f"{bid}:{rec['device_path']}"
                out["records"] += r["records"]
                log(f"{bid}: {r['files']} file{'' if r['files'] == 1 else 's'}")
                if r.get("incomplete"):
                    out["incomplete"] = r["incomplete"]
                    break
            except Exception as e:
                if is_lock_error(e) or isinstance(e, DiskFull):
                    raise
                log(f"{bid}: not accessible ({type(e).__name__}: {e})", "warning")
            progress((i + 1) / max(1, len(bundle_ids)))
        return out

    def pull_sysdiagnose(self, dest: Path, log, progress, timeout=600):
        return _call(self._pull_sysdiagnose, dest, log, progress, timeout)

    async def _pull_sysdiagnose(self, dest, log, progress, timeout):
        from pymobiledevice3.services.crash_reports import CrashReportsManager
        dest.mkdir(parents=True, exist_ok=True)
        ld = await self._connect()
        log("Waiting for a sysdiagnose. Trigger it on the iPhone now.", "action")
        async with _open(CrashReportsManager(ld)) as crm:
            await self._guarded(_aw(crm.get_new_sysdiagnose(str(dest), erase=False, timeout=timeout)), dest,
                                "Copying the sysdiagnose stopped")
        progress(1.0)
        files = [p for p in dest.rglob("*") if p.is_file()]
        return {"files": len(files), "bytes": sum(p.stat().st_size for p in files)}

    # ------------------------------------------------------ device profile
    def device_profile(self, dest: Path, log, progress) -> dict:
        return _call(self._device_profile, dest, log, progress)

    async def _device_profile(self, dest: Path, log, progress) -> dict:
        """Everything the phone will tell over lockdown without developer mode. Read-only."""
        dest.mkdir(parents=True, exist_ok=True)
        ld = await self._connect()
        saved = []
        parts = 7

        def save(name, obj):
            (dest / name).write_text(json.dumps(jsonable(obj), indent=2, ensure_ascii=False), encoding="utf-8")
            saved.append(name)

        async def part(i, label, coro_fn):
            try:
                await asyncio.wait_for(coro_fn(), timeout=60)
            except Exception as e:
                log(f"{label}: not available ({type(e).__name__}: {e})", "warning")
            progress((i + 1) / parts)

        async def lockdown_values():
            vals = {}
            for d in LOCKDOWN_DOMAINS:
                try:
                    v = await asyncio.wait_for(_aw(ld.get_value(domain=d)), timeout=5)
                    if v:
                        vals[d or "(root)"] = v
                except Exception:
                    continue
            save("lockdown_values.json", vals)

        async def app_inventory():
            from pymobiledevice3.services.installation_proxy import InstallationProxyService
            async with _open(InstallationProxyService(lockdown=ld)) as ip:
                apps = await _try_kwargs(ip.get_apps, [{"application_type": "Any"}, {}])
            save("apps_all.json", apps)

        async def diagnostics():
            from pymobiledevice3.services.diagnostics import DiagnosticsService
            async with _open(DiagnosticsService(lockdown=ld)) as ds:
                out = {}
                for name, fn in (("all", lambda: ds.info("All")), ("battery", ds.get_battery)):
                    with contextlib.suppress(Exception):
                        out[name] = await asyncio.wait_for(_aw(fn()), timeout=20)
            save("diagnostics.json", out)

        async def config_profiles():
            from pymobiledevice3.services.mobile_config import MobileConfigService
            async with _open(MobileConfigService(lockdown=ld)) as mc:
                out = {}
                with contextlib.suppress(Exception):
                    out["installed_profiles"] = await _aw(mc.get_profile_list())
                with contextlib.suppress(Exception):
                    out["cloud_configuration_mdm"] = await _aw(mc.get_cloud_configuration())
            save("configuration_profiles.json", out)

        async def provisioning():
            from pymobiledevice3.services.misagent import MisagentService
            async with _open(MisagentService(lockdown=ld)) as mis:
                profs = await _aw(mis.copy_all())
            pdir = dest / "provisioning_profiles"
            pdir.mkdir(exist_ok=True)
            summary = []
            for i, pr in enumerate(profs or []):
                pl = getattr(pr, "plist", {}) or {}
                name = safe_component(f"{i:02d}_{pl.get('Name') or pl.get('UUID') or 'profile'}.mobileprovision")
                (pdir / name).write_bytes(getattr(pr, "buf", b""))
                summary.append({k: pl.get(k) for k in ("Name", "AppIDName", "TeamName", "TeamIdentifier", "UUID",
                                                        "CreationDate", "ExpirationDate", "ProvisionsAllDevices")}
                               | {"devices": len(pl.get("ProvisionedDevices") or []), "file": name})
            save("provisioning_profiles.json", summary)

        async def springboard():
            from pymobiledevice3.services.springboard import SpringBoardServicesService
            async with _open(SpringBoardServicesService(lockdown=ld)) as sb:
                with contextlib.suppress(Exception):
                    save("home_screen_layout.json", await _aw(sb.get_icon_state()))
                with contextlib.suppress(Exception):
                    png = await _aw(sb.get_wallpaper_pngdata())
                    if png:
                        (dest / "wallpaper.png").write_bytes(png)
                        saved.append("wallpaper.png")

        async def all_info():
            save("device_values_root.json", getattr(ld, "all_values", {}) or {})

        for i, (label, fn) in enumerate([("Device values", all_info), ("Lockdown domains", lockdown_values),
                                         ("All apps", app_inventory), ("Diagnostics", diagnostics),
                                         ("Configuration and MDM profiles", config_profiles),
                                         ("Provisioning profiles", provisioning), ("Home screen", springboard)]):
            await part(i, label, fn)
        return {"files": len(saved), "saved": saved}
