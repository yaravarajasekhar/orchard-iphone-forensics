"""Local HTTP server: JSON API + the single-page UI. Binds to 127.0.0.1 only."""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import mimetypes
import os
import re
import sys
import threading
import time
import traceback
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, hashindex, queries, report, wa_files
from .acquire import find_backup_root, reindex, run_acquisition, space_plan, update_backup, _remember_password
from .backup.crypto import WrongPassword, CryptoUnavailable
from .backup.reader import Backup, BackupError, PasswordRequired
from .case import Case, SCHEMA, ingest
from .device import demo as demo_dev
from .device import real as real_dev
from .device.plan import build_plan
from .jobs import JobManager
from .knowledge import APPS as KNOWN_APPS, app_info
from . import wa as wa_mod
from . import review, review_api
from .diagnose import leftover_passwords
from .util import DISK_RESERVE, free_space

WEB = Path(__file__).parent / "web"

# Responses worth compressing when the browser accepts gzip. Level 1: on this computer's loopback the time
# spent compressing must stay below the time saved; JSON shrinks 5-10x even at level 1.
COMPRESSIBLE = ("application/json", "text/", "application/javascript", "image/svg+xml")
GZIP_MIN = 2048
GZIP_LEVEL = 1
_STATIC: dict = {}
_STATIC_LOCK = threading.Lock()


def _static_file(p: Path):
    """(bytes, gzipped bytes or None, ETag) of a UI file, read once per change of its size or time."""
    st = p.stat()
    key = (st.st_mtime_ns, st.st_size)
    with _STATIC_LOCK:
        hit = _STATIC.get(p)
    if hit and hit[0] == key:
        return hit[1]
    body = p.read_bytes()
    ctype = mimetypes.guess_type(p.name)[0] or ""
    gz = gzip.compress(body, 9) if len(body) >= GZIP_MIN and ctype.startswith(COMPRESSIBLE) else None
    val = (body, gz, '"%s"' % hashlib.sha256(body).hexdigest()[:20])
    with _STATIC_LOCK:
        _STATIC[p] = (key, val)
    return val


# GET routes whose answer depends only on the case's indexed data. A repeated request is answered from memory.
# Any POST/DELETE, a job finishing or another case being opened starts a new generation (forgets them all);
# while a job runs nothing is cached, so pages show its progress exactly as before.
CACHEABLE = re.compile(
    r"/api/case/(conversations|messages|message/\d+|search|calls|contacts|apps|items|item/\d+|domains|files|"
    r"timeline|bookmarks|people|person|map|keywords(/\d+|/term/\d+)?|recovered/records|sysdiag|ioc|"
    r"wa|wa/(chats|messages|message/\d+|media|contacts|groups|list/\w+|files|chathits|replies/\d+|dashboard|links|"
    r"locations|documents|find|events|search|calendar|day|account|calls|recover))")


class ResponseCache:
    """Encoded JSON answers (and their gzip form, made on first use), least recently used dropped first."""

    def __init__(self, max_bytes=128 * 1024 * 1024):
        import collections
        self.max_bytes = max_bytes
        self.items = collections.OrderedDict()
        self.size = 0
        self.lock = threading.Lock()

    def get(self, key):
        with self.lock:
            v = self.items.get(key)
            if v is not None:
                self.items.move_to_end(key)
            return v

    def put(self, key, body: bytes):
        if len(body) > self.max_bytes // 8:
            return
        with self.lock:
            if key in self.items:
                return
            self.items[key] = [body, None]
            self.size += len(body)
            while self.size > self.max_bytes and self.items:
                _k, (b, g) = self.items.popitem(last=False)
                self.size -= len(b) + len(g or b"")

    def add_gzip(self, key, entry, gz: bytes):
        with self.lock:
            if entry[1] is None and self.items.get(key) is entry:
                entry[1] = gz
                self.size += len(gz)

    def clear(self):
        with self.lock:
            self.items.clear()
            self.size = 0


class ApiError(Exception):
    def __init__(self, status: int, message: str, **extra):
        super().__init__(message)
        self.status = status
        self.extra = extra


class State:
    def __init__(self, cases_root: Path, demo: bool):
        self.cases_root = Path(cases_root)
        self.cases_root.mkdir(parents=True, exist_ok=True)
        self.demo_enabled = demo
        self.jobs = JobManager()
        self.case: Case | None = None
        self.backup: Backup | None = None
        self._wa = None
        self.lock = threading.RLock()
        self.devices: dict[str, object] = {}
        self.gen = 0  # data generation for the response cache
        self.responses = ResponseCache()
        self.memo: dict = {}
        self.jobs.on_finish = self.changed

    def changed(self):
        """The case's data may have changed: forget cached answers."""
        self.gen += 1
        self.responses.clear()
        self.memo = {}

    def cached(self, name: str, fn):
        """fn() computed once per data generation (see changed); not while a job runs."""
        if self.jobs.running():
            return fn()
        key = (name, str(self.case.folder) if self.case else None, self.gen)
        memo = self.memo
        if key not in memo:
            val = fn()
            if key[2] == self.gen:
                memo[key] = val
            return val
        return memo[key]

    def warm_up(self):
        """Fill the slow lookups of a newly opened case in the background, so the first clicks are quick."""
        case = self.case

        def run():
            try:
                from .case import ensure_indexes
                ensure_indexes(case)
            except Exception:
                pass
            try:
                st = self.wa()
                if st.case is not case or not st.available:
                    return
                st.chats()
                con = st.db()
                try:
                    st.owner(con)
                    st.quote_index(con)
                    st._names(con)
                    st._members(con)
                finally:
                    con.close()
                from . import people
                con = self.con()
                try:
                    people.build(con, st)
                finally:
                    con.close()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True, name="warm-up").start()

    # ------------------------------------------------------------- devices
    def device(self, udid: str):
        if udid in self.devices:
            return self.devices[udid]
        if udid == demo_dev.DEMO_UDID and self.demo_enabled:
            d = demo_dev.DemoDevice(udid)
        else:
            d = real_dev.RealDevice(udid)
        self.devices[udid] = d
        return d

    # --------------------------------------------------------------- cases
    def set_case(self, case: Case):
        with self.lock:
            self.changed()
            self.case = case
            self.backup = None
            self._wa = None
            meta = case.load_meta()
            ev = (meta or {}).get("evidence") or {}
            root = ev.get("backup_root")
            if not (root and Path(root).exists()):  # case folder moved or copied: look inside it
                found = find_backup_root(case)
                root = str(found) if found else None
            if root and Path(root).exists():
                try:
                    b = Backup(root, case.working)
                    pw_file = case.folder / ".backup_password"
                    if b.encrypted and pw_file.exists():
                        b.unlock(pw_file.read_text(encoding="utf-8").rstrip("\r\n"))
                    self.backup = b if not b.locked else None
                except Exception:
                    self.backup = None

    def con(self):
        if not self.case or not self.case.db_path.exists():
            raise ApiError(409, "No case is open. Acquire a device or open a backup first.")
        return self.case.connect()

    def wa(self):
        if not self.case:
            raise ApiError(409, "No case is open.")
        with self.lock:
            if getattr(self, "_wa", None) is None or self._wa.case is not self.case:
                self._wa = wa_mod.Store(self.case)
            return self._wa

    def require_backup(self) -> Backup:
        if not self.backup:
            raise ApiError(409, "The backup for this case is not available (moved, or still locked).")
        return self.backup


def _open_backup_job(job, state: State, case: Case, path: str, password: str | None, examiner: str):
    job.step("open", label="Open the backup", status="running")
    b = Backup(path, case.working)
    if b.encrypted:
        job.add_log("Backup is encrypted. Deriving the key from the password (this takes a few seconds by design).")
    b.unlock(password)
    case.audit.append("backup.opened", {"path": str(b.root), "encrypted": b.encrypted,
                                        "password_supplied": bool(password)}, actor=examiner)
    job.step("open", status="done")
    meta = case.load_meta()
    meta["evidence"] = {"type": "existing_backup", "backup_root": str(b.root), "encrypted": b.encrypted,
                        "device": b.device_summary()}
    case.save_meta(meta)
    if b.encrypted and password:
        _remember_password(case, password)
    job.step("index", label="Parse and index", status="running")
    counts = ingest(case, b, progress=lambda p, m: job.set(p * 0.6, m))
    job.step("index", status="done", summary=f"{counts['messages']} messages")
    job.step("hash", label="Hash the evidence", status="running")
    r = case.hash_evidence(b.root, progress=lambda p, m: job.set(0.6 + p * 0.4, m))
    job.step("hash", status="done", summary=f"{r['files']} files")
    state.set_case(case)
    job.set(1.0, "Ready")
    return {"case": str(case.folder), "counts": counts}


def _cases_folder(state: State, raw) -> Path:
    """The folder new cases are saved in: the examiner's choice, or the default."""
    if not raw or not str(raw).strip():
        return state.cases_root
    p = Path(str(raw).strip().strip('"')).expanduser()
    if not p.is_absolute():
        raise ApiError(400, "Enter a full folder path for the case, for example D:\\Evidence or /Volumes/Evidence.")
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".orchard-write-test"
        probe.write_bytes(b"ok")
        probe.unlink()
    except OSError as e:
        raise ApiError(400, f"Orchard cannot write to {p}: {e.strerror or e}")
    _remember_root(state, p)
    return p


def _remember_root(state: State, folder: Path):
    """Remember case folders outside the default one, so their cases still show under Recent cases."""
    f = state.cases_root / ".other_case_folders.json"
    try:
        roots = json.loads(f.read_text(encoding="utf-8")) if f.exists() else []
    except (OSError, ValueError):
        roots = []
    if str(folder) not in roots and folder.resolve() != state.cases_root.resolve():
        roots.append(str(folder))
        with contextlib.suppress(OSError):
            state.cases_root.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(roots, indent=1), encoding="utf-8")


def _case_roots(state: State) -> list:
    roots = [state.cases_root]
    f = state.cases_root / ".other_case_folders.json"
    with contextlib.suppress(OSError, ValueError):
        roots += [Path(r) for r in json.loads(f.read_text(encoding="utf-8")) if Path(r).is_dir()]
    return roots


def _probe_job(job, state: State, udid: str):
    """Read an iPhone step by step so the UI (and the terminal) show where it is."""
    dev = state.device(udid)
    reset = getattr(dev, "reset", None)
    if reset:  # always start from a fresh connection (phone may have been re-plugged or relocked)
        try:
            reset()
        except Exception:
            pass
    unlock = getattr(dev, "ensure_unlocked", None)
    steps = [("connect", "Connect and read device details")] + \
            ([("unlock", "Check the iPhone is unlocked")] if unlock else []) + \
            [("apps", "List installed apps"), ("services", "Test which extraction services answer")]
    for sid, label in steps:
        job.step(sid, label=label, status="pending")
    t_all = time.time()

    def run(i, sid, label, fn):
        t = time.time()
        job.step(sid, status="running", started=t)
        job.set(i / len(steps), label)
        print(f"[device {udid[-6:]}] {label}…", flush=True)
        try:
            r = fn()
        except Exception as e:
            job.step(sid, status="error", error=str(e), seconds=round(time.time() - t, 1))
            print(f"[device {udid[-6:]}] {label}: FAILED — {e}", flush=True)
            raise
        job.step(sid, status="done", seconds=round(time.time() - t, 1))
        print(f"[device {udid[-6:]}] {label}: done in {time.time() - t:.1f}s", flush=True)
        return r

    idx = {sid: i for i, (sid, _) in enumerate(steps)}
    info = run(idx["connect"], "connect", steps[0][1], dev.info)
    if unlock:
        def note(msg, level="info"):
            job.attention = msg if "is locked" in msg.lower() else None
            job.step("unlock", note=msg)
            print(f"[device {udid[-6:]}] {msg}", flush=True)
        # a locked phone makes every service look unavailable, which would give a wrong plan
        run(idx["unlock"], "unlock", "Check the iPhone is unlocked", lambda: unlock(note, 120))
        job.attention = None
    apps = run(idx["apps"], "apps", "List installed apps", dev.apps)
    probe = run(idx["services"], "services", "Test which extraction services answer", dev.probe)
    shared = sorted([a["bundle_id"] for a in apps.values() if a.get("file_sharing")])
    plan = build_plan(info.get("ios_version"), will_encrypt=info.get("will_encrypt"), probe=probe,
                      shared_apps=shared, used_bytes=info.get("data_used"))
    warnings, app_rows = [], []
    for bid, a in sorted(apps.items(), key=lambda kv: (kv[1].get("name") or kv[0]).lower()):
        k = app_info(bid)
        app_rows.append({**a, "category": k["category"], "expected": k["backup"], "note": k["note"],
                         "alt": k["alt"], "known_name": k["name"] if bid in KNOWN_APPS else None})
        if k["backup"] == "excluded":
            warnings.append({"bundle_id": bid, "name": a.get("name") or k["name"], "note": k["note"], "alt": k["alt"]})
    leftover = None
    if info.get("will_encrypt"):
        lo = leftover_passwords(state.cases_root, info.get("udid") or udid)
        if lo:
            leftover = {"count": len(lo), "cases": [d["case"] for d in lo], "set_at": lo[0].get("set_at")}
            print(f"[device {udid[-6:]}] backup encryption is on with Orchard's temporary password from "
                  f"{lo[0]['case']}; it will be removed before the next backup", flush=True)
    job.set(1.0, f"Read in {time.time() - t_all:.1f}s")
    return {"info": info, "apps": app_rows, "probe": probe, "plan": plan, "warnings": warnings, "leftover": leftover,
            "free_space": free_space(state.cases_root), "cases_root": str(state.cases_root.resolve())}


def make_handler(state: State):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"Orchard/{__version__}"
        protocol_version = "HTTP/1.1"
        # headers and body go out in separate writes: with Nagle's algorithm on, the body waits ~40 ms for
        # the client's delayed ACK of the headers on every keep-alive request
        disable_nagle_algorithm = True

        def log_message(self, fmt, *args):  # quiet console
            pass

        # ------------------------------------------------------ plumbing
        def _send(self, status, body: bytes, ctype="application/json; charset=utf-8", extra=None,
                  cache="no-store"):
            extra = dict(extra or {})
            if (len(body) >= GZIP_MIN and ctype.startswith(COMPRESSIBLE) and "Content-Encoding" not in extra
                    and "gzip" in (self.headers.get("Accept-Encoding") or "")):
                body = gzip.compress(body, GZIP_LEVEL)
                extra["Content-Encoding"] = "gzip"
                extra["Vary"] = "Accept-Encoding"
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, status=200):
            body = json.dumps(obj, default=str, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            ck = getattr(self, "_ck", None)
            if ck is not None and status == 200 and ck[1] == state.gen:
                state.responses.put(ck, body)
                entry = state.responses.get(ck)
                if entry is not None:
                    return self._send_cached(ck, entry)
            self._send(status, body)

        def _send_cached(self, key, entry):
            body, gz = entry
            if len(body) >= GZIP_MIN and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                if gz is None:
                    gz = gzip.compress(body, GZIP_LEVEL)
                    state.responses.add_gzip(key, entry, gz)
                return self._send(200, gz, extra={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
            self._send(200, body)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n))
            except ValueError:
                raise ApiError(400, "Request body is not valid JSON.")

        def _guard(self):
            # Custom header + same-origin check stop other web pages from driving the local API.
            host = self.headers.get("Host", "")
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).netloc != host:
                raise ApiError(403, "Cross-origin requests are not allowed.")
            if self.headers.get("X-Orchard") != "1":
                raise ApiError(403, "Missing X-Orchard header.")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_DELETE(self):
            self._dispatch("DELETE")

        def _dispatch(self, method):
            url = urllib.parse.urlparse(self.path)
            qs = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
            path = url.path
            try:
                if not path.startswith("/api/"):
                    if method != "GET":
                        raise ApiError(405, "Method not allowed")
                    return self._static(path)
                raw = path.startswith(("/api/raw/", "/api/report/", "/api/export/"))
                if raw:
                    # media and reports are loaded by <img>/<a>, which cannot send headers;
                    # browsers mark cross-site loads, so refuse those
                    if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                        raise ApiError(403, "Cross-site requests are not allowed.")
                else:
                    self._guard()
                self._ck = None
                if method == "GET":
                    if state.case is not None and CACHEABLE.fullmatch(path) and not state.jobs.running():
                        self._ck = (str(state.case.folder), state.gen, self.path)
                        hit = state.responses.get(self._ck)
                        if hit is not None:
                            return self._send_cached(self._ck, hit)
                else:
                    state.changed()
                try:
                    for m, rx, fn in ROUTES:
                        if m == method:
                            mt = rx.fullmatch(path)
                            if mt:
                                return fn(self, qs, *mt.groups())
                finally:
                    self._ck = None
                    if method != "GET":
                        state.changed()
                raise ApiError(404, "Not found")
            except ApiError as e:
                self._json({"error": str(e), **e.extra}, e.status)
            except (WrongPassword, PasswordRequired) as e:
                self._json({"error": str(e), "code": "password"}, 401)
            except (BackupError, CryptoUnavailable, real_dev.DeviceError, ValueError, FileNotFoundError) as e:
                msg = str(e)
                if isinstance(e, ValueError) and re.search(r"invalid literal for int|could not convert string to float|"
                                                           r"Invalid isoformat", msg):
                    msg = "A value in the page address is not valid (a number or date was expected). Go back and try again."
                self._json({"error": msg}, 400)
            except BrokenPipeError:
                pass
            except Exception as e:
                self._json({"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=4)}, 500)

        def _static(self, path):
            if path in ("", "/"):
                path = "/index.html"
            p = (WEB / path.lstrip("/")).resolve()
            if WEB.resolve() not in p.parents or not p.is_file():
                p = WEB / "index.html"
            ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            body, gz, etag = _static_file(p)
            extra = {"Content-Security-Policy": "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
                                                "style-src 'self' 'unsafe-inline'; frame-src 'self'; object-src 'none'",
                     "ETag": etag}
            # the browser keeps a copy and asks "has it changed?" (304, no body) instead of downloading it again
            if etag in [t.strip() for t in (self.headers.get("If-None-Match") or "").split(",")]:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if gz is not None and "gzip" in (self.headers.get("Accept-Encoding") or ""):
                body = gz
                extra.update({"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
            self._send(200, body, ctype, extra, cache="no-cache")

        # ------------------------------------------------------- routes
        def r_status(self, qs):
            c = state.case
            self._json({
                "version": __version__, "library": real_dev.library_status(), "demo": state.demo_enabled,
                "cases_root": str(state.cases_root),
                "case": ({"folder": str(c.folder), "meta": c.load_meta(), "indexed": c.db_path.exists(),
                          "backup_available": state.backup is not None} if c else None),
            })

        def r_devices(self, qs):
            out = []
            lib = real_dev.library_status()
            if lib["ok"]:
                try:
                    out += real_dev.list_devices()
                except Exception as e:
                    return self._json({"devices": out + (demo_dev.list_devices() if state.demo_enabled else []),
                                       "error": f"USB device service not reachable: {e}"})
            if state.demo_enabled:
                out += demo_dev.list_devices()
            self._json({"devices": out, "library": lib})

        def r_probe(self, qs):
            b = self._body()
            udid = b.get("udid") or ""
            job = state.jobs.start("probe", "Read device", _probe_job, state, udid)
            self._json({"job": job.id})

        def r_plan(self, qs):
            self._json({"plan": build_plan(qs.get("ios"))})

        def r_acquire(self, qs):
            b = self._body()
            dev = state.device(b.get("udid") or "")
            ci = b.get("case") or {}
            if not ci.get("case_number"):
                raise ApiError(400, "Enter a case number.")
            if not ci.get("examiner"):
                raise ApiError(400, "Enter the examiner's name.")
            opts = dict(b.get("options") or {})
            opts["examiner"] = ci.get("examiner")
            opts["cases_root"] = str(state.cases_root)
            if "backup" in (b.get("selection") or []) and opts.get("password_mode") == "known" \
                    and not opts.get("backup_password"):
                # checked before a case is created: nothing should start without a usable password
                lo = leftover_passwords(state.cases_root, b.get("udid"))
                if not lo:
                    raise ApiError(400, "This iPhone already encrypts its backups. Enter its backup password, "
                                        "or untick Encrypted backup.", code="password")
                opts["leftover_passwords"] = lo
            case = Case.create(_cases_folder(state, b.get("cases_root")), ci)
            con = case.connect()
            con.executescript(SCHEMA)
            con.close()

            def work(job):
                res = run_acquisition(job, dev, case, b.get("selection") or [], opts)
                state.set_case(case)
                return res
            job = state.jobs.start("acquire", "Acquisition", work)
            self._json({"job": job.id, "case": str(case.folder)})

        def r_open_backup(self, qs):
            b = self._body()
            ci = b.get("case") or {}
            if not b.get("path"):
                raise ApiError(400, "Enter the path to the backup folder.")
            if not ci.get("case_number") or not ci.get("examiner"):
                raise ApiError(400, "Enter a case number and the examiner's name.")
            # validate early so the examiner gets instant feedback
            test = Backup(b["path"], state.cases_root / ".probe")
            if test.encrypted and not b.get("password"):
                raise ApiError(401, "This backup is encrypted. Enter the backup password.", code="password")
            case = Case.create(state.cases_root, ci)
            job = state.jobs.start("open", "Open backup", _open_backup_job, state, case, b["path"],
                                   b.get("password"), ci.get("examiner"))
            self._json({"job": job.id, "case": str(case.folder)})

        def r_space(self, qs):
            b = self._body()
            raw = (b.get("path") or "").strip().strip('"')
            folder = Path(raw).expanduser() if raw else state.cases_root
            if raw and not folder.is_absolute():
                return self._json({"error": "Enter a full folder path.", "path": raw})
            info = {"data_used": b.get("data_used"), "photo_usage": b.get("photo_usage")}
            plan = space_plan(info, b.get("selection") or [], free_space(folder))
            self._json({**plan, "path": str(folder.resolve() if folder.exists() else folder), "exists": folder.exists(),
                        "reserve": DISK_RESERVE})

        def r_inspect_backup(self, qs):
            b = self._body()
            bk = Backup(b.get("path") or "", state.cases_root / ".probe")
            self._json({"device": bk.device_summary(), "encrypted": bk.encrypted, "root": str(bk.root)})

        def r_job(self, qs, jid):
            j = state.jobs.get(jid)
            if not j:
                raise ApiError(404, "No such job.")
            self._json(j.as_dict(int(qs.get("since") or 0)))

        def r_cases(self, qs):
            out = []
            folders = [p for root in _case_roots(state) if root.is_dir() for p in root.iterdir()]
            for p in sorted(folders, key=lambda x: x.name, reverse=True):
                mj = p / "case.json"
                if p.is_dir() and mj.exists():
                    try:
                        m = json.loads(mj.read_text(encoding="utf-8"))
                    except ValueError:
                        continue
                    out.append({"folder": str(p), "name": p.name, "meta": m, "indexed": (p / "case.db").exists()})
            self._json({"cases": out})

        def r_case_open(self, qs):
            b = self._body()
            folder = Path(b.get("folder") or "")
            if not (folder / "case.json").exists():
                raise ApiError(400, "That folder is not an Orchard case.")
            c = Case(folder)
            state.set_case(c)
            c.audit.append("case.opened", {"folder": str(folder)})
            state.warm_up()
            self._json({"ok": True})

        def r_overview(self, qs):
            def overview():
                con = state.con()
                try:
                    return queries.overview(con)
                finally:
                    con.close()
            ov = dict(state.cached("overview", overview))
            ov["case"] = state.case.load_meta()
            ov["audit"] = state.case.audit.verify()
            ov["backup_available"] = state.backup is not None
            root = find_backup_root(state.case)
            idx = (((ov["case"].get("evidence") or {}).get("outcome") or {}).get("steps") or {}).get("index")
            ov["reindex"] = {"possible": bool(root),
                             "needed": bool(root) and ((idx is not None and not idx.get("ok")) or
                                                       # no record of the index step (a backup opened, not acquired):
                                                       # only when nothing was read, not even the file list
                                                       (idx is None and not ov.get("counts", {}).get("messages")
                                                        and not ov.get("counts", {}).get("files"))),
                             "error": (idx or {}).get("error")}
            self._json(ov)

        def r_update_backup(self, qs):
            """Incremental backup into the open case, then re-index from it. The original backup is never written."""
            if not state.case:
                raise ApiError(409, "No case is open.")
            b = self._body()
            case = state.case
            meta = case.load_meta()
            want = ((meta.get("evidence") or {}).get("device") or {}).get("udid")
            udid = b.get("udid")
            if not udid:
                found = []
                if real_dev.library_status()["ok"]:
                    try:
                        found += real_dev.list_devices()
                    except Exception:
                        pass
                if state.demo_enabled:
                    found += demo_dev.list_devices()
                match = [d for d in found if want and d["udid"].upper() == want.upper()] or \
                        ([d for d in found if not want] if not want else [])
                if not match:
                    raise ApiError(409, "Connect the iPhone this case came from"
                                        + (f" ({want})" if want else "") + ", unlock it, and try again.")
                udid = match[0]["udid"]
            dev = state.device(udid)
            examiner = meta.get("examiner") or "examiner"

            def work(job):
                res = update_backup(job, dev, case, state.cases_root, (b.get("password") or "").strip() or None, examiner)
                state.set_case(case)
                return res
            job = state.jobs.start("update", "Update the backup", work)
            self._json({"job": job.id})

        def r_reindex(self, qs):
            if not state.case:
                raise ApiError(409, "No case is open.")
            b = self._body()
            case = state.case
            examiner = (case.load_meta().get("examiner") or "examiner")

            def work(job):
                res = reindex(job, case, state.cases_root, (b.get("password") or "").strip() or None, examiner)
                state.set_case(case)
                return res
            job = state.jobs.start("reindex", "Parse and index", work)
            self._json({"job": job.id, "case": str(case.folder)})

        def _q(self, fn, *a, **kw):
            con = state.con()
            try:
                return fn(con, *a, **kw)
            finally:
                con.close()

        def r_convs(self, qs):
            self._json({"items": self._q(queries.conversations, qs.get("q"), qs.get("app"))})

        def r_messages(self, qs):
            def pair(v):
                if not v:
                    return None
                ts, mid = v.split(":")
                return (float(ts), int(mid))
            self._json(self._q(queries.messages, int(qs["conv"]), after=pair(qs.get("after")),
                               before=pair(qs.get("before")), around=int(qs["around"]) if qs.get("around") else None,
                               limit=int(qs.get("limit") or queries.PAGE)))

        def r_message(self, qs, mid):
            d = self._q(queries.message_detail, int(mid))
            if not d:
                raise ApiError(404, "No such message.")
            self._json(d)

        def r_search(self, qs):
            self._json(self._q(queries.search, qs.get("q") or ""))

        def r_calls(self, qs):
            self._json({"items": self._q(queries.calls, qs.get("q"), qs.get("direction"))})

        def r_contacts(self, qs):
            self._json({"items": self._q(queries.contacts, qs.get("q"))})

        def r_apps(self, qs):
            self._json({"items": self._q(queries.apps)})

        def r_items(self, qs):
            """Records of the other iOS artifacts (Safari, Notes, Photos, Calendar, ...), one kind per call."""
            self._json(self._q(queries.items, qs.get("kind") or "", qs.get("q") or None, qs.get("flag") or None,
                               int(qs.get("offset") or 0), int(qs.get("limit") or 200)))

        def r_item(self, qs, iid):
            d = self._q(queries.item_detail, int(iid))
            if not d:
                raise ApiError(404, "No such record.")
            self._json(d)

        def r_domains(self, qs):
            self._json({"items": self._q(queries.domains)})

        def r_dir(self, qs):
            if qs.get("find"):
                return self._json({"items": self._q(queries.find_files, qs["find"])})
            self._json(self._q(queries.list_dir, qs.get("domain") or "", qs.get("parent") or ""))

        def _bf(self, fid):
            bk = state.require_backup()
            bf = bk.by_id(fid)
            if not bf or not bf.is_file:
                raise ApiError(404, "File not found in the backup.")
            return bk, bf

        def r_file(self, qs, fid):
            bk, bf = self._bf(fid)
            head = bk.read_bytes(bf, 65536) if bf.size else b""
            kind = queries.sniff(head, bf.relative_path)
            out = {"file_id": fid, "domain": bf.domain, "path": bf.relative_path, "size": bf.size,
                   "mtime": bf.mtime, "btime": bf.btime, "ctime": bf.ctime, "protection_class": bf.protection_class,
                   "kind": kind, "encrypted_backup": bk.encrypted}
            if kind == "sqlite":
                out["tables"] = queries.sqlite_tables(bk.extract_sqlite(bf))
            elif kind == "plist":
                try:
                    out.update(queries.preview_plist(bk.read_bytes(bf, 8 * 1024 * 1024)))
                except Exception as e:
                    out["error"] = f"Could not decode plist: {e}"
            elif kind == "text":
                out["text"] = head[:65536].decode("utf-8", "replace")
                out["truncated"] = bf.size > 65536
            elif kind in ("binary", "heic", "empty"):
                out["hex"] = queries.hexdump(head[:4096])
            out["sha256"] = None
            con = state.con()
            try:
                out["in_messages"] = con.execute(
                    "SELECT COUNT(*) FROM messages WHERE attachments LIKE ?", (f'%"{fid}"%',)).fetchone()[0]
            finally:
                con.close()
            state.case.audit.append("file.viewed", {"domain": bf.domain, "path": bf.relative_path})
            self._json(out)

        def r_file_sqlite(self, qs, fid):
            bk, bf = self._bf(fid)
            self._json(queries.sqlite_rows(bk.extract_sqlite(bf), qs.get("table") or "",
                                           int(qs.get("offset") or 0), int(qs.get("limit") or 100),
                                           int(qs["row"]) if qs.get("row") else None))

        def r_raw(self, qs, fid):
            bk, bf = self._bf(fid)
            p = bk.extract(bf)
            data = p.read_bytes()
            kind = queries.sniff(data[:4096], bf.relative_path)
            ctype = queries.image_mime(data[:16]) if kind == "image" else (
                queries.MIME.get(kind) or "application/octet-stream")
            name = bf.relative_path.rsplit("/", 1)[-1]
            disp = "inline" if kind in ("image", "pdf", "video", "audio") and not qs.get("download") else "attachment"
            if disp == "attachment":
                state.case.audit.append("file.exported", {"domain": bf.domain, "path": bf.relative_path,
                                                          "sha256": hashlib.sha256(data).hexdigest()})
            self._send(200, data, ctype, {"Content-Disposition": f'{disp}; filename="{urllib.parse.quote(name)}"'})

        def r_timeline(self, qs):
            kinds = (qs.get("kinds") or "message,call").split(",")
            self._json({"items": self._q(queries.timeline, qs.get("from"), qs.get("to"), kinds,
                                         int(qs.get("limit") or 500), int(qs.get("offset") or 0))})

        def r_audit(self, qs):
            if not state.case:
                raise ApiError(409, "No case is open.")
            con = state.con()
            try:
                m = queries.meta(con)
                hashes = [dict(r) for r in con.execute(
                    "SELECT * FROM evidence_hashes ORDER BY path LIMIT ? OFFSET ?",
                    (int(qs.get("limit") or 500), int(qs.get("offset") or 0)))]
                sources = [dict(r) for r in con.execute("SELECT * FROM sources")]
            finally:
                con.close()
            self._json({"entries": state.case.audit.entries(), "verify": state.case.audit.verify(),
                        "evidence": {k: m.get(k) for k in ("evidence_digest", "evidence_files", "evidence_bytes",
                                                           "evidence_hashed_at")},
                        "hashes": hashes, "sources": sources, "folder": str(state.case.folder)})

        def r_bookmarks(self, qs):
            self._json({"items": self._q(queries.bookmarks)})

        def r_bookmark_add(self, qs):
            """Add a bookmark, or change its note or tag (review.save_bookmark; `tag` is optional)."""
            b = self._body()
            con = state.con()
            try:
                self._json(review.save_bookmark(state.case, con, b))
            finally:
                con.close()

        def r_bookmark_del(self, qs, kind, ref):
            con = state.con()
            try:
                with con:
                    con.execute("DELETE FROM bookmarks WHERE kind=? AND ref=?", (kind, int(ref)))
            finally:
                con.close()
            state.case.audit.append("bookmark.removed", {"kind": kind, "ref": int(ref)})
            self._json({"ok": True})

        # ---------------------------------------------------------- WhatsApp workspace
        def _wa(self, fn, *a, **kw):
            try:
                return fn(*a, **kw)
            except wa_mod.Unavailable as e:
                raise ApiError(409, str(e))
            except KeyError:
                raise ApiError(404, "Not found in the WhatsApp database.")

        def r_wa(self, qs):
            out = state.wa().summary()
            inv = wa_files.inventory(state.case, limit=0)
            out["files"] = {"total": inv["total"], "bytes": inv["bytes"], "apps": inv["apps"],
                            "chat_db": any(c["id"] == "chat_db" for c in inv["cats"])}
            self._json(out)

        def r_wa_files(self, qs):
            st = state.wa()
            self._json(wa_files.inventory(state.case, st if st.available else None, cat=qs.get("cat") or None,
                                          app=qs.get("app") or None, q=qs.get("q") or None,
                                          unreferenced=qs.get("unreferenced") == "1",
                                          offset=int(qs.get("offset") or 0), limit=min(500, int(qs.get("limit") or 200))))

        def r_wa_account(self, qs):
            self._json({"items": wa_files.account(state.case, state.require_backup())})

        def r_wa_calls(self, qs):
            self._json(wa_files.calls(state.case, state.require_backup(), state.wa().namer()))

        def r_wa_deep(self, qs):
            q = qs.get("q") or ""
            res = wa_files.deep_search(state.case, state.require_backup(), q)
            state.case.audit.append("whatsapp.files_searched", {"query": q, "hits": len(res["items"]),
                                                                "searched": res["searched"]})
            self._json(res)

        def r_wa_chats(self, qs):
            st = state.wa()
            self._json({"items": self._wa(st.chats, qs.get("filter") or "all", qs.get("q"))})

        def r_wa_messages(self, qs):
            st = state.wa()
            filt = {k: qs.get(k) for k in ("since", "until", "sender", "kind", "media") if qs.get(k)}
            self._json(self._wa(st.messages, int(qs["chat"]), before=qs.get("before"), after=qs.get("after"),
                                around=int(qs["around"]) if qs.get("around") else None,
                                limit=min(200, int(qs.get("limit") or 80)), filt=filt or None))

        def r_wa_message(self, qs, pk):
            self._json(self._wa(state.wa().message_raw, int(pk)))

        def r_wa_media(self, qs):
            st = state.wa()
            self._json(self._wa(st.media, kind=qs.get("kind") or None, state=qs.get("state") or None,
                                chat=int(qs["chat"]) if qs.get("chat") else None, offset=int(qs.get("offset") or 0),
                                sort=qs.get("sort") or "new", direction=qs.get("direction") or None,
                                limit=max(1, min(500, int(qs.get("limit") or 120))), sender=qs.get("sender") or None,
                                since=float(qs["since"]) if qs.get("since") else None,
                                until=float(qs["until"]) if qs.get("until") else None,
                                min_size=int(qs["min_size"]) if qs.get("min_size") else None,
                                max_size=int(qs["max_size"]) if qs.get("max_size") else None))

        def r_wa_propagation(self, qs, pk):
            st = state.wa()
            res = self._wa(st.propagation, int(pk), state.backup)
            if res.get("hashed"):
                state.case.audit.append("whatsapp.media_compared", {"media": int(pk), "matches": len(res["matches"]),
                                                                    "sha256": res["source"].get("sha256")})
            self._json(res)

        def r_wa_contacts(self, qs):
            self._json({"items": self._wa(state.wa().contacts)})

        def r_wa_groups(self, qs):
            self._json({"items": self._wa(state.wa().groups)})

        def r_wa_list(self, qs, which):
            self._json({"items": self._wa(state.wa().listing, which)})

        # WAInsight-style analysis (orchard/wa_insight.py)
        def r_wa_chat_hits(self, qs):
            self._json({"hits": {str(k): v for k, v in self._wa(state.wa().chat_hits, qs.get("q") or "").items()}})

        def r_wa_replies(self, qs, pk):
            self._json(self._wa(state.wa().replies, int(pk)))

        def r_wa_dashboard(self, qs):
            from . import wa_insight
            self._json(self._wa(wa_insight.dashboard, state.wa(), int(qs.get("tz") or 0)))

        def r_wa_links(self, qs):
            from . import wa_insight
            chat = qs.get("chat")
            self._json(self._wa(wa_insight.links, state.wa(), qs.get("q") or "", qs.get("domain") or "",
                                int(chat) if chat not in (None, "") else None, qs.get("risky") == "1"))

        def r_wa_locations(self, qs):
            from . import wa_insight
            chat = qs.get("chat")
            self._json(self._wa(wa_insight.locations, state.wa(), int(chat) if chat not in (None, "") else None))

        def r_wa_documents(self, qs):
            from . import wa_insight
            self._json(self._wa(wa_insight.documents, state.wa(), qs.get("ext") or "", qs.get("risky") == "1",
                                qs.get("q") or ""))

        def r_wa_find(self, qs):
            from . import wa_insight
            num = lambda v: None if v in (None, "") else float(v)  # noqa: E731
            self._json(self._wa(wa_insight.chat_find, state.wa(), int(qs["chat"]), qs.get("q") or "",
                                qs.get("sender") or None, num(qs.get("since")), num(qs.get("until")),
                                qs.get("kind") or None, qs.get("case") == "1", int(qs.get("tz") or 0),
                                max(1, min(5000, int(qs.get("limit") or 5000)))))

        def r_wa_events(self, qs):
            from . import wa_insight
            self._json(self._wa(wa_insight.event_codes, state.wa()))

        def r_wa_x(self, qs, name):
            """Read-only WhatsApp analysis added for WAInsight parity (wa_insight.API: chatstats, person, events, …)."""
            from . import wa_insight
            fn = wa_insight.API.get(name)
            if not fn:
                raise ApiError(404, "No such WhatsApp view.")
            self._json(self._wa(fn, state.wa(), qs, {"backup": state.backup}))

        def r_wa_table(self, qs, name):
            """One WhatsApp list as CSV (or KML for locations), saved in the case and logged with its SHA-256."""
            from . import wa_insight as wi
            st = state.wa()
            ts = lambda t: "" if not t else time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(t))  # noqa: E731
            chat = int(qs["chat"]) if qs.get("chat") not in (None, "") else None
            ctype, ext = "text/csv; charset=utf-8", "csv"
            if name == "contacts":
                rows = self._wa(st.contacts)
                body = wi.to_csv(["name", "number", "jid", "address_book", "whatsapp_name", "push_name", "sent", "received",
                                  "in_groups", "groups_in_common", "first_utc", "last_utc", "blocked"],
                                 [[c["name"], c["number"], c["jid"], c["address_book"], c["wa_name"], c["push_name"], c["sent"],
                                   c["received"], c["group_messages"], "; ".join(c["groups"]), ts(c["first"]), ts(c["last"]),
                                   "yes" if c["blocked"] else ""] for c in rows])
            elif name == "calls":
                rows = wa_files.calls(state.case, state.require_backup(), st.namer())["items"]
                body = wi.to_csv(["time_utc", "source", "name", "jid_or_number", "direction", "video", "duration_s", "outcome",
                                  "group", "participants", "call_id", "table", "row"],
                                 [[ts(c["ts"]), c["source"], c.get("name"), c.get("who"), c.get("direction"),
                                   "" if c.get("video") is None else ("yes" if c["video"] else "no"), c.get("duration"),
                                   c.get("outcome"), c.get("group"),
                                   "; ".join(p.get("name") or p.get("jid") or "" for p in c.get("participants") or []),
                                   c.get("call_id"), c.get("table"), c.get("row")] for c in rows])
            elif name == "links":
                rows = self._wa(wi.links, st, qs.get("q") or "", qs.get("domain") or "", chat, qs.get("risky") == "1")["items"]
                body = wi.to_csv(["time_utc", "domain", "url", "title", "summary", "sender", "sender_jid", "chat", "direction",
                                  "risk", "source", "ZWAMESSAGE.Z_PK"],
                                 [[ts(x["ts"]), x["domain"], x["url"], x["title"], x["summary"], x["sender"], x["sender_jid"],
                                   x["chat_name"], "sent" if x["from_me"] else "received", x["risk"], x["source"], x["pk"]]
                                  for x in rows])
            elif name in ("locations", "locations-kml"):
                rows = self._wa(wi.locations, st, chat)["items"]
                if name == "locations-kml":
                    body, ctype, ext = wi.kml(rows, "WhatsApp locations"), "application/vnd.google-earth.kml+xml", "kml"
                else:
                    body = wi.to_csv(["time_utc", "sender", "chat", "direction", "latitude", "longitude", "place", "ZWAMESSAGE.Z_PK"],
                                     [[ts(x["ts"]), x["sender"], x["chat_name"], "sent" if x["from_me"] else "received", x["lat"],
                                       x["lon"], x["title"], x["pk"]] for x in rows])
            elif name == "documents":
                rows = self._wa(wi.documents, st, qs.get("ext") or "", qs.get("risky") == "1", qs.get("q") or "")["items"]
                body = wi.to_csv(["time_utc", "file_name", "type", "size_bytes", "sender", "chat", "direction", "in_backup",
                                  "risky_type", "stored_path", "ZWAMESSAGE.Z_PK"],
                                 [[ts(x["ts"]), x["title"], x["ext"], x.get("size"), x["sender"], x["chat_name"],
                                   "sent" if x["from_me"] else "received", x["state"], "yes" if x["risky"] else "", x.get("path"),
                                   x["msg"]] for x in rows])
            elif name in ("starred", "deleted"):
                rows = self._wa(st.listing, name)
                body = wi.to_csv(["time_utc", "chat", "sender", "direction", "type", "text", "ZWAMESSAGE.Z_PK"],
                                 [[ts(x["ts"]), x.get("chat_name"), x["sender"]["name"], "sent" if x["from_me"] else "received",
                                   x["kind"], x.get("text"), x["pk"]] for x in rows])
            elif name == "media":
                r = self._wa(st.media, kind=qs.get("kind") or None, state=qs.get("state") or None, chat=chat, offset=0,
                             limit=10 ** 7)
                body = wi.to_csv(["time_utc", "chat", "direction", "type", "state", "size_bytes", "file_name", "stored_path",
                                  "ZWAMEDIAITEM.Z_PK", "ZWAMESSAGE.Z_PK"],
                                 [[ts(x["ts"]), x["chat_name"], "sent" if x["from_me"] else "received", x["kind"], x["state"],
                                   x.get("size"), x.get("name"), x.get("path"), x["pk"], x["msg"]] for x in r["items"]])
            elif name == "chats":
                rows = self._wa(st.chats)
                body = wi.to_csv(["name", "kind", "jid", "messages", "media", "documents", "links", "deleted", "starred",
                                  "unread", "archived", "first_utc", "last_utc", "ZWACHATSESSION.Z_PK"],
                                 [[c["name"], c["kind"], c.get("jid"), c["count"], c.get("n_media"), c.get("n_docs"),
                                   c.get("n_links"), c.get("n_deleted"), c.get("n_starred"), c["unread"],
                                   "yes" if c["archived"] else "", ts(c.get("first_ts")), ts(c.get("last_ts")), c["id"]]
                                  for c in rows])
            elif name == "find":
                num = lambda v: None if v in (None, "") else float(v)  # noqa: E731
                r = self._wa(wi.chat_find, st, int(qs["chat"]), qs.get("q") or "", qs.get("sender") or None,
                             num(qs.get("since")), num(qs.get("until")), qs.get("kind") or None, qs.get("case") == "1")
                body = wi.to_csv(["time_utc", "sender", "type", "text", "ZWAMESSAGE.Z_PK"],
                                 [[ts(x["ts"]), x["sender"], x["kind"], (x["snip"] or "").replace("⁣[", "").replace("]⁣", ""), x["pk"]]
                                  for x in r["items"]])
            else:
                raise ApiError(404, "No such list.")
            data = body.encode("utf-8")
            fname = f"WhatsApp_{name}_{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}.{ext}"
            from .export import save_flat
            fname = save_flat(state.case, fname, data)  # never replaces an earlier export
            state.case.audit.append("whatsapp.table_exported", {"list": name, "file": fname, "rows": body.count("\n") - 1,
                                                                "sha256": hashlib.sha256(data).hexdigest(),
                                                                "filters": {k: v for k, v in qs.items() if v}})
            self._send(200, data, ctype, {"Content-Disposition": f'attachment; filename="{fname}"'})

        def r_wa_search(self, qs):
            filt = {k: qs.get(k) for k in ("chat", "sender", "since", "until", "kind", "direction") if qs.get(k)}
            if not filt:
                self._json({"items": self._wa(state.wa().search, qs.get("q") or "")})
                return
            num = lambda v: None if v in (None, "") else float(v)  # noqa: E731
            self._json(self._wa(state.wa().search_filtered, qs.get("q") or "",
                                int(filt["chat"]) if "chat" in filt else None, filt.get("sender"),
                                num(filt.get("since")), num(filt.get("until")), filt.get("kind"), filt.get("direction")))

        def r_wa_calendar(self, qs):
            chat = qs.get("chat")
            self._json(self._wa(state.wa().calendar, int(chat) if chat not in (None, "") else None, int(qs.get("tz") or 0)))

        def r_wa_day(self, qs):
            chat = qs.get("chat")
            self._json(self._wa(state.wa().day, qs.get("date") or "", int(chat) if chat not in (None, "") else None,
                                int(qs.get("tz") or 0)))

        def r_wa_compare(self, qs):
            jids = [j for j in (qs.get("j") or "").split(",") if j]
            bk = state.backup
            st = state.wa()
            try:
                res = st.compare(jids, str(bk.root) if bk else None)
            except ValueError as e:
                raise ApiError(400, str(e))
            if bk is not None:
                try:
                    calls = wa_files.calls(state.case, bk, st.namer())["items"]
                    res["calls"] = [c for c in calls if c.get("who") in jids
                                    or any(p.get("jid") in jids for p in c.get("participants") or [])]
                except Exception:
                    res["calls"] = None
            else:
                res["calls"] = None
            state.case.audit.append("whatsapp.contacts_compared", {"jids": jids})
            self._json(res)

        def r_wa_report(self, qs):
            from . import wa_report
            st = state.wa()
            if not st.available:
                raise ApiError(409, "This case has no WhatsApp chat database.")
            b = self._body()
            m = state.case.load_meta()
            meta = {"case_number": m.get("case_number"), "exhibit": m.get("exhibit"), "examiner": m.get("examiner")}
            sections = b.get("sections")
            if isinstance(sections, list) and not sections:
                raise ApiError(400, "Choose at least one section for the report.")
            sections = sections or None
            if b.get("jid"):
                calls = None
                if state.backup is not None:
                    try:
                        calls = wa_files.calls(state.case, state.backup, st.namer())["items"]
                    except Exception:
                        calls = None
                name, page = wa_report.person(st, b["jid"], sections, meta, __version__, calls)
            elif b.get("chat") is not None:
                try:
                    name, page = wa_report.group(st, int(b["chat"]), sections, meta, __version__)
                except KeyError:
                    raise ApiError(404, "No such group.")
            else:
                raise ApiError(400, "Choose a person or a group.")
            out = state.case.folder / "reports"
            out.mkdir(exist_ok=True)
            p = out / name
            stem, n = p.stem, 1
            while p.exists():  # never overwrite an earlier report
                n += 1
                p = out / f"{stem}_{n}.html"
            name = p.name
            with open(p, "x", encoding="utf-8") as fh:
                fh.write(page)
            state.case.audit.append("whatsapp.report_built", {"file": name, "sha256": hashlib.sha256(page.encode("utf-8")).hexdigest(),
                                                              "sections": sections or "all"})
            self._json({"ok": True, "name": name, "url": f"/api/report/{urllib.parse.quote(name)}"})

        def r_wa_export_many(self, qs):
            st = state.wa()
            if not st.available:
                raise ApiError(409, "This case has no WhatsApp chat database to export.")
            b = self._body()
            sel = b.get("chats")
            ids = None if sel == "all" else [int(x) for x in (sel or [])]
            if ids is not None and not ids:
                raise ApiError(400, "Choose at least one chat to export.")
            case, backup = state.case, state.backup
            media = bool(b.get("media", True)) and backup is not None
            m = case.load_meta()
            meta = {"case_number": m.get("case_number"), "exhibit": m.get("exhibit"), "examiner": m.get("examiner"),
                    "version": __version__}
            span = {"pages": (0.0, 0.3), "media": (0.3, 0.96), "seal": (0.96, 1.0)}

            def work(job):
                def prog(phase, frac, msg):
                    if job.cancel.is_set():
                        raise RuntimeError("Export cancelled.")
                    a, z = span[phase]
                    job.set(a + (z - a) * frac, msg)
                from .wa_export import Cancelled, export_chats
                try:
                    res = export_chats(st, backup, ids, media, meta, prog, job.cancel,
                                       only="bookmarked" if b.get("only") == "bookmarked" else None,
                                       around_days=max(0, min(3650, int(b.get("days") or 0))))
                except Cancelled:
                    raise RuntimeError("Export cancelled.")
                case.audit.append("whatsapp.chats_exported", {
                    "chats": "all" if ids is None else ids, "only": b.get("only") or "all messages",
                    "around_days": int(b.get("days") or 0), "count": res["chats"], "messages": res["messages"],
                    "media_files": res["media"], "file": res["name"], "sha256": res["sha256"], "bytes": res["bytes"]})
                res["url"] = f"/api/export/f/{urllib.parse.quote(res['name'])}"
                res["media_included"] = media
                job.set(1.0, f"Exported {res['chats']:,} chat{'s' if res['chats'] != 1 else ''} in {res['seconds']} s")
                return res
            job = state.jobs.start("wa-export", "Export WhatsApp chats", work)
            self._json({"job": job.id})

        def r_job_cancel(self, qs, jid):
            job = state.jobs.get(jid)
            if not job:
                raise ApiError(404, "No such job.")
            job.cancel.set()
            self._json({"ok": True})

        def r_open_folder(self, qs):
            """Show a case folder in the computer's file manager (Orchard runs on this computer)."""
            if not state.case:
                raise ApiError(409, "No case is open.")
            which = (self._body().get("which") or "exports")
            folder = {"exports": state.case.folder / "exports", "case": state.case.folder}.get(which)
            if folder is None:
                raise ApiError(400, "Unknown folder.")
            folder.mkdir(exist_ok=True)
            import subprocess
            try:
                if sys.platform.startswith("win"):
                    os.startfile(str(folder))  # noqa: S606 - a local folder of this case
                elif sys.platform == "darwin":
                    subprocess.Popen(["open", str(folder)])
                else:
                    subprocess.Popen(["xdg-open", str(folder)])
            except Exception as e:
                raise ApiError(500, f"Could not open the folder: {e}")
            self._json({"ok": True, "path": str(folder)})

        def r_hash_status(self, qs):
            bk = state.backup
            self._json({"status": hashindex.status(state.case, str(bk.root) if bk else None),
                        "workers": hashindex.workers()})

        def r_hash_build(self, qs):
            bk = state.require_backup()
            scope = "all" if (self._body().get("scope") == "all") else "whatsapp"
            case = state.case

            def work(job):
                def prog(done, total, frac):
                    if job.cancel.is_set():
                        return
                    job.set(frac, f"Hashed {done:,} of {total:,} files")
                res = hashindex.build(case, bk, scope, prog, job.cancel)
                case.audit.append("hash_index.built", {"scope": scope, **res})
                job.set(1.0, f"Hashed {res['hashed']:,} files in {res['seconds']} s"
                        + (f" ({res['errors']} could not be read)" if res["errors"] else ""))
                return res
            job = state.jobs.start("hash-index", "Hash the backup's files", work)
            self._json({"job": job.id})

        def r_hash_search(self, qs):
            bk = state.backup
            st = state.wa()
            res = hashindex.search(state.case, str(bk.root) if bk else None, qs.get("q") or "",
                                   st if st.available else None)
            if res.get("is_hash"):
                state.case.audit.append("hash.searched", {"algo": res["algo"], "hash": res["hex"],
                                                          "files": len(res["files"]), "messages": len(res["messages"])})
            self._json(res)

        def r_wa_recover_list(self, qs):
            from . import wa_recover
            st = state.wa()
            if not st.available:
                raise ApiError(409, "This case has no WhatsApp chat database.")
            f = {"chat": int(qs["chat"]) if qs.get("chat") else None, "kind": qs.get("kind") or None,
                 "scope": qs.get("scope") or None, "mine": qs.get("mine") or None}
            if qs.get("view") == "overview":
                self._json({**wa_recover.overview(st, **f), "demo": wa_recover.is_demo(state.case)})
                return
            items = [wa_recover.public(c) for c in wa_recover.candidates(st, **f)]
            by_kind = {}
            for c in items:
                by_kind[c["kind"]] = by_kind.get(c["kind"], 0) + 1
            limit = int(qs.get("limit") or 500)
            self._json({"total": len(items), "by_kind": by_kind, "recovered": sum(1 for c in items if c["recovered"]),
                        "demo": wa_recover.is_demo(state.case), "items": items[:limit]})

        def r_wa_recover_start(self, qs):
            from . import wa_recover
            st = state.wa()
            if not st.available:
                raise ApiError(409, "This case has no WhatsApp chat database.")
            b = self._body()
            if b.get("confirm") is not True:
                raise ApiError(400, "Confirm that your legal authority covers retrieving data from WhatsApp's servers.")
            sel = b.get("media")
            pks = None if sel in (None, "all") else [int(x) for x in sel]
            authority = str(b.get("authority") or "")[:300]
            examiner = state.case.load_meta().get("examiner") or "examiner"
            f = {"chat": int(b["chat"]) if b.get("chat") else None, "kind": b.get("kind") or None,
                 "scope": b.get("scope") or None, "mine": b.get("mine") or None,
                 "include_expired": b.get("include_expired") is True, "failed_only": b.get("failed_only") is True}

            def work(job):
                def prog(done, total, ok=0, rec=None):
                    job.set(done / (total or 1), f"[{done:,}/{total:,}] {ok:,} retrieved")
                    if rec:  # one line per item, read by the page as it goes (job log, polled with ?since=)
                        job.add_log(json.dumps({k: rec.get(k) for k in ("media_pk", "msg", "chat", "kind", "result",
                                                                         "status", "sha256", "file", "key_match")}), "item")
                res = wa_recover.recover(st, pks, authority, examiner, prog, job.cancel, **f)
                job.set(1.0, f"Recovered {res['recovered']:,} of {res['tried']:,}")
                return res
            job = state.jobs.start("wa-recover", "Retrieve media from WhatsApp's servers", work)
            self._json({"job": job.id})

        def r_wa_recovered_file(self, qs, media_pk):
            from . import wa_recover
            rec = wa_recover.recovered_index(state.case).get(int(media_pk))
            if not rec:
                raise ApiError(404, "Nothing was recovered for this media item.")
            p = (state.case.folder / "recovered" / "whatsapp" / rec["file"]).resolve()
            if (state.case.folder / "recovered").resolve() not in p.parents or not p.exists():
                raise ApiError(404, "The recovered file is missing.")
            data = p.read_bytes()
            kind = queries.sniff(data[:4096], rec["file"])
            ctype = queries.image_mime(data[:16]) if kind == "image" else (queries.MIME.get(kind) or "application/octet-stream")
            disp = "inline" if kind in ("image", "pdf", "video", "audio") and not qs.get("download") else "attachment"
            self._send(200, data, ctype, {"Content-Disposition": f'{disp}; filename="{urllib.parse.quote(rec["file"])}"'})

        def r_visual_status(self, qs):
            from . import visual
            bk = state.backup
            self._json(visual.status(state.case, str(bk.root) if bk else None))

        def r_visual_build(self, qs):
            from . import visual
            bk = state.require_backup()
            scope = "all" if self._body().get("scope") == "all" else "whatsapp"
            case = state.case

            def work(job):
                def prog(done, total):
                    job.set(done / (total or 1), f"Looked at {done:,} of {total:,} pictures")
                res = visual.build(case, bk, scope, prog, job.cancel)
                case.audit.append("visual_index.built", {"scope": scope, **res})
                job.set(1.0, f"Indexed {res['hashed']:,} pictures in {res['seconds']} s")
                return res
            job = state.jobs.start("visual-index", "Index pictures for visual search", work)
            self._json({"job": job.id})

        def r_visual_similar(self, qs):
            from . import visual
            bk = state.require_backup()
            st = state.wa()
            try:
                res = visual.similar(state.case, bk, st if st.available else None, file_id=qs.get("f"),
                                     max_distance=min(20, int(qs.get("max") or 12)))
            except KeyError:
                raise ApiError(404, "No such file in the backup.")
            except RuntimeError as e:
                raise ApiError(409, str(e))
            except Exception as e:
                raise ApiError(422, f"That file could not be read as a picture ({type(e).__name__}).")
            state.case.audit.append("visual.searched", {"file_id": qs.get("f"), "matches": len(res["items"])})
            self._json(res)

        def r_visual_upload(self, qs):
            from . import visual
            bk = state.require_backup()
            n = int(self.headers.get("Content-Length") or 0)
            if not n or n > visual.MAX_BYTES:
                raise ApiError(400, "Send one picture of up to 60 MB.")
            data = self.rfile.read(n)
            st = state.wa()
            try:
                res = visual.similar(state.case, bk, st if st.available else None, data=data,
                                     max_distance=min(20, int(qs.get("max") or 12)))
            except RuntimeError as e:
                raise ApiError(409, str(e))
            except Exception as e:
                raise ApiError(422, f"That file could not be read as a picture ({type(e).__name__}).")
            state.case.audit.append("visual.searched", {"uploaded_sha256": hashlib.sha256(data).hexdigest(),
                                                        "uploaded_bytes": len(data), "matches": len(res["items"])})
            self._json(res)

        def r_wa_export(self, qs, chat):
            st = state.wa()
            meta = state.case.load_meta()
            path = self._wa(st.export_chat, int(chat), state.backup,
                            {"case_number": meta.get("case_number"), "exhibit": meta.get("exhibit"),
                             "examiner": meta.get("examiner"), "version": __version__})
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
                    h.update(chunk)
            digest = h.hexdigest()
            rel = path.relative_to(state.case.folder / "exports").as_posix()
            state.case.audit.append("whatsapp.chat_exported", {"chat": int(chat), "file": rel, "sha256": digest,
                                                               "media_included": state.backup is not None})
            self._json({"ok": True, "name": rel, "sha256": digest,
                        "media_included": state.backup is not None,
                        "url": f"/api/export/f/{urllib.parse.quote(rel)}"})

        def r_export_file(self, qs, name):
            if not state.case:
                raise ApiError(409, "No case is open.")
            base = (state.case.folder / "exports").resolve()
            p = (base / urllib.parse.unquote(name)).resolve()
            if base not in p.parents or not p.exists():
                raise ApiError(404, "No such export.")
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % p.name.replace('"', ""))
            self.send_header("Content-Length", str(p.stat().st_size))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            with open(p, "rb") as f:  # streamed: exports can be many gigabytes
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    self.wfile.write(chunk)

        def r_report(self, qs):
            b = self._body()
            con = state.con()
            try:
                path = report.build(state.case, con, include_all=bool(b.get("include_all")))
            finally:
                con.close()
            self._json({"ok": True, "name": path.name, "url": f"/api/report/{urllib.parse.quote(path.name)}"})

        def r_report_file(self, qs, name):
            if not state.case:
                raise ApiError(409, "No case is open.")
            p = (state.case.folder / "reports" / urllib.parse.unquote(name)).resolve()
            if (state.case.folder / "reports").resolve() not in p.parents or not p.exists():
                raise ApiError(404, "No such report.")
            self._send(200, p.read_bytes(), "text/html; charset=utf-8")

    R = Handler
    global ROUTES
    ROUTES = [
        ("GET", re.compile(r"/api/status"), R.r_status),
        ("GET", re.compile(r"/api/devices"), R.r_devices),
        ("POST", re.compile(r"/api/devices/probe"), R.r_probe),
        ("GET", re.compile(r"/api/plan"), R.r_plan),
        ("POST", re.compile(r"/api/acquire"), R.r_acquire),
        ("POST", re.compile(r"/api/backups/open"), R.r_open_backup),
        ("POST", re.compile(r"/api/backups/inspect"), R.r_inspect_backup),
        ("POST", re.compile(r"/api/space"), R.r_space),
        ("GET", re.compile(r"/api/jobs/([0-9a-f]+)"), R.r_job),
        ("GET", re.compile(r"/api/cases"), R.r_cases),
        ("POST", re.compile(r"/api/cases/open"), R.r_case_open),
        ("GET", re.compile(r"/api/case"), R.r_overview),
        ("GET", re.compile(r"/api/case/conversations"), R.r_convs),
        ("GET", re.compile(r"/api/case/messages"), R.r_messages),
        ("GET", re.compile(r"/api/case/message/(\d+)"), R.r_message),
        ("GET", re.compile(r"/api/case/search"), R.r_search),
        ("GET", re.compile(r"/api/case/calls"), R.r_calls),
        ("GET", re.compile(r"/api/case/contacts"), R.r_contacts),
        ("GET", re.compile(r"/api/case/apps"), R.r_apps),
        ("GET", re.compile(r"/api/case/items"), R.r_items),
        ("GET", re.compile(r"/api/case/item/(\d+)"), R.r_item),
        ("GET", re.compile(r"/api/case/domains"), R.r_domains),
        ("GET", re.compile(r"/api/case/files"), R.r_dir),
        ("GET", re.compile(r"/api/case/file/([0-9a-f]{40})"), R.r_file),
        ("GET", re.compile(r"/api/case/file/([0-9a-f]{40})/sqlite"), R.r_file_sqlite),
        ("GET", re.compile(r"/api/raw/([0-9a-f]{40})"), R.r_raw),
        ("GET", re.compile(r"/api/raw/wa-recovered/(\d+)"), R.r_wa_recovered_file),
        ("GET", re.compile(r"/api/case/wa/recover"), R.r_wa_recover_list),
        ("POST", re.compile(r"/api/case/wa/recover"), R.r_wa_recover_start),
        ("GET", re.compile(r"/api/case/timeline"), R.r_timeline),
        ("GET", re.compile(r"/api/case/audit"), R.r_audit),
        ("POST", re.compile(r"/api/case/reindex"), R.r_reindex),
        ("POST", re.compile(r"/api/case/update-backup"), R.r_update_backup),
        ("GET", re.compile(r"/api/case/bookmarks"), R.r_bookmarks),
        ("POST", re.compile(r"/api/case/bookmarks"), R.r_bookmark_add),
        ("DELETE", re.compile(r"/api/case/bookmarks/(\w+)/(\d+)"), R.r_bookmark_del),
        ("POST", re.compile(r"/api/case/report"), R.r_report),
        ("GET", re.compile(r"/api/case/wa"), R.r_wa),
        ("GET", re.compile(r"/api/case/wa/chats"), R.r_wa_chats),
        ("GET", re.compile(r"/api/case/wa/messages"), R.r_wa_messages),
        ("GET", re.compile(r"/api/case/wa/message/(\d+)"), R.r_wa_message),
        ("GET", re.compile(r"/api/case/wa/media"), R.r_wa_media),
        ("GET", re.compile(r"/api/case/wa/propagation/(\d+)"), R.r_wa_propagation),
        ("GET", re.compile(r"/api/case/wa/contacts"), R.r_wa_contacts),
        ("GET", re.compile(r"/api/case/wa/groups"), R.r_wa_groups),
        ("GET", re.compile(r"/api/case/wa/list/(deleted|starred)"), R.r_wa_list),
        ("GET", re.compile(r"/api/case/wa/files"), R.r_wa_files),
        ("GET", re.compile(r"/api/case/wa/account"), R.r_wa_account),
        ("GET", re.compile(r"/api/case/wa/calls"), R.r_wa_calls),
        ("GET", re.compile(r"/api/case/wa/deepsearch"), R.r_wa_deep),
        ("GET", re.compile(r"/api/case/wa/calendar"), R.r_wa_calendar),
        ("GET", re.compile(r"/api/case/wa/x/(\w+)"), R.r_wa_x),
        ("GET", re.compile(r"/api/case/wa/day"), R.r_wa_day),
        ("GET", re.compile(r"/api/case/wa/compare"), R.r_wa_compare),
        ("POST", re.compile(r"/api/case/wa/report"), R.r_wa_report),
        ("POST", re.compile(r"/api/case/wa/export"), R.r_wa_export_many),
        ("POST", re.compile(r"/api/jobs/([0-9a-f]+)/cancel"), R.r_job_cancel),
        ("POST", re.compile(r"/api/case/open-folder"), R.r_open_folder),
        ("GET", re.compile(r"/api/case/hashes"), R.r_hash_status),
        ("POST", re.compile(r"/api/case/hashes"), R.r_hash_build),
        ("GET", re.compile(r"/api/case/hashsearch"), R.r_hash_search),
        ("GET", re.compile(r"/api/case/visual"), R.r_visual_status),
        ("POST", re.compile(r"/api/case/visual"), R.r_visual_build),
        ("GET", re.compile(r"/api/case/visual/similar"), R.r_visual_similar),
        ("POST", re.compile(r"/api/case/visual/upload"), R.r_visual_upload),
        ("GET", re.compile(r"/api/case/wa/search"), R.r_wa_search),
        ("GET", re.compile(r"/api/case/wa/chathits"), R.r_wa_chat_hits),
        ("GET", re.compile(r"/api/case/wa/replies/(\d+)"), R.r_wa_replies),
        ("GET", re.compile(r"/api/case/wa/dashboard"), R.r_wa_dashboard),
        ("GET", re.compile(r"/api/case/wa/links"), R.r_wa_links),
        ("GET", re.compile(r"/api/case/wa/locations"), R.r_wa_locations),
        ("GET", re.compile(r"/api/case/wa/documents"), R.r_wa_documents),
        ("GET", re.compile(r"/api/case/wa/find"), R.r_wa_find),
        ("GET", re.compile(r"/api/case/wa/events"), R.r_wa_events),
        ("GET", re.compile(r"/api/case/wa/table/([a-z-]+)"), R.r_wa_table),
        ("POST", re.compile(r"/api/case/wa/export/(-?\d+)"), R.r_wa_export),
        ("GET", re.compile(r"/api/export/([^/]+)"), R.r_export_file),
        ("GET", re.compile(r"/api/report/([^/]+)"), R.r_report_file),
    ]
    ROUTES += review_api.routes(state, ApiError)  # keyword lists, people, map (review_api.py)
    from . import export_api  # Export centre (export_api.py)
    ROUTES += export_api.routes(state, ApiError)
    from . import forensics_api  # spyware checks, keychain, recovered records, compare, sysdiagnose
    ROUTES += forensics_api.routes(state, ApiError, _case_roots)
    return Handler


ROUTES: list = []


def _bind(host, port, handler):
    """Bind to `port`, falling back to other ports.

    On Windows, Hyper-V, WSL and Docker reserve blocks of ports, and binding to
    one fails with WinError 10013 (access forbidden) rather than 'in use'.
    """
    tried = []
    for p in [port, 8765, 8780, 5050, 47321, 0]:
        if p in tried:
            continue
        tried.append(p)
        try:
            httpd = ThreadingHTTPServer((host, p), handler)
        except OSError as e:
            print(f"Port {p} is not available ({e.strerror or e}). Trying another…")
            continue
        if p != port:
            print(f"Using port {httpd.server_address[1]} instead of {port}.")
        return httpd
    raise OSError("Could not open any local port. Check firewall or endpoint-security rules for Python.")


def serve(host="127.0.0.1", port=8765, cases_root="OrchardCases", demo=False, open_browser=True, case=None):
    state = State(Path(cases_root), demo)
    if case:
        state.set_case(Case(case))
        state.warm_up()
    handler = make_handler(state)
    httpd = _bind(host, port, handler)
    httpd.daemon_threads = True
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"Orchard {__version__} is running at {url}")
    print(f"Cases are saved in {state.cases_root.resolve()}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        import webbrowser
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
    return state
