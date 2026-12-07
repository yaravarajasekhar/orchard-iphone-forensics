"""Sysdiagnose archives acquired with the case: app install history, shutdown log, powerlog summary.

The archive in CASE/acquisition/sysdiagnose/ is evidence and is only read (tarfile, streamed). The few
members Orchard needs are read into memory; a powerlog database is copied to CASE/working/sysdiag/ to be
opened. Results go to case.db (tables sysdiag_events, sysdiag_reboots and meta 'sysdiag.summary').

Line formats follow iLEAPP (github.com/abrignoni/iLEAPP, MIT): scripts/artifacts/mobileInstall.py for
mobile_installation.log and sysShutdown.py for shutdown.log, the latter based on Kaspersky's iShutdown
(securelist.com/shutdown-log-lightweight-ios-malware-detection-method/111734/). Install-log times are
written by the phone without a time zone; they are shown exactly as written.
"""
from __future__ import annotations

import gzip
import json
import re
import shutil
import tarfile
import time
from pathlib import Path

from .util import now_iso, open_sqlite_ro, safe_component

SCHEMA = """
CREATE TABLE IF NOT EXISTS sysdiag_events (id INTEGER PRIMARY KEY, archive TEXT, member TEXT, line_no INTEGER,
    ts_text TEXT, kind TEXT, bundle TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS sysdiag_reboots (id INTEGER PRIMARY KEY, archive TEXT, member TEXT, n INTEGER, ts REAL,
    delays INTEGER, clients TEXT);
"""

_INSTALL_LOG = re.compile(r"(?:^|/)mobile_installation\.log(\.\d+)?$")
_SHUTDOWN_LOG = re.compile(r"(?:^|/)shutdown[^/]*\.log$")
_POWERLOG = re.compile(r"(?:^|/)[^/]*\.PLSQL(\.gz)?$", re.I)
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

_INSTALL_RE = re.compile(r"Install [Ss]uccessful for \(([A-Za-z]+):([^)]*)\)")
_DESTROY_RE = re.compile(r"Destroying container (?:with identifier (?P<id_a>\S+)|(?P<id_b>\S+) with persona \S+) at (?P<path>.+)$")
_UNINSTALL_RE = re.compile(r"Uninstalling identifier (?P<bundle>\S+)")
_LIVE_RE = re.compile(r"Made container live for (?P<bundle>\S+) at (?P<path>.+)$")
_PATCH_RE = re.compile(r"Attempting (?P<kind>[A-Za-z]+) patch update of (?P<bundle>\S+) from (?P<from>.+?) to (?P<to>\S+)")
_INSTALLING_RE = re.compile(r"Installing <MIInstallable(?P<kind>[A-Za-z]*) ID=(?P<bundle>[^;>]*);"
                            r"(?: Persona=[^,>]*,)? Version=(?P<version>[^,>]*), ShortVersion=(?P<short>[^>]*)>")

KIND_LABEL = {"install": "Installed", "uninstall": "Uninstalled", "update": "Update started",
              "installing": "Installing", "container": "Data container made live", "reboot": "Reboot detected",
              "destroy": "Container removed"}


def archives(case) -> list[Path]:
    """Sysdiagnose archives (and unpacked sysdiagnose folders) in the case's acquisition folder."""
    d = case.folder / "acquisition" / "sysdiagnose"
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.rglob("*")):
        if p.is_file() and (p.name.endswith((".tar.gz", ".tgz", ".tar")) and _is_tar(p)):
            out.append(p)
    return out


def _is_tar(p: Path) -> bool:
    try:
        return tarfile.is_tarfile(p)
    except OSError:
        return False


def _ts_text(line: str) -> str | None:
    m = re.match(r"^(\w{3}) (\w{3}) +(\d{1,2}) (\d\d:\d\d:\d\d) (\d{4})", line)
    if not m or m.group(2) not in _MONTHS:
        return None
    return f"{m.group(5)}-{_MONTHS.index(m.group(2)) + 1:02d}-{int(m.group(3)):02d} {m.group(4)}"


def parse_install_log(text: str) -> list[dict]:
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        ev = None
        m = _INSTALL_RE.search(line)
        if m:
            ev = ("install", m.group(2), f"{m.group(1)} install")
        elif (m := _UNINSTALL_RE.search(line)):
            ev = ("uninstall", m.group("bundle"), "Uninstall requested")
        elif (m := _DESTROY_RE.search(line)):
            ev = ("destroy", m.group("id_a") or m.group("id_b"), m.group("path"))
        elif (m := _PATCH_RE.search(line)):
            ev = ("update", m.group("bundle"), f"{m.group('kind')} update from {m.group('from')} to {m.group('to')}")
        elif (m := _INSTALLING_RE.search(line)):
            ev = ("installing", m.group("bundle"), f"Version {m.group('version')} ({m.group('short')})")
        elif (m := _LIVE_RE.search(line)):
            ev = ("container", m.group("bundle"), m.group("path"))
        elif "main: Reboot detected" in line:
            ev = ("reboot", None, "")
        if ev:
            out.append({"line_no": i, "ts_text": _ts_text(line), "kind": ev[0], "bundle": ev[1], "detail": ev[2]})
    return out


def parse_shutdown_log(text: str) -> list[dict]:
    """One entry per reboot block: delay notices, processes still running, and the SIGTERM time (Unix)."""
    out, clients, delays = [], [], 0
    for line in text.splitlines():
        if re.search(r"After ([0-9.]+)\s*s, these clients are still here", line):
            delays += 1
            continue
        m = re.search(r"remaining client pid: (\d+) \((.*?)\)", line)
        if m:
            if (m.group(1), m.group(2)) not in clients:
                clients.append((m.group(1), m.group(2)))
            continue
        m = re.search(r"SIGTERM: \[(\d+)\]", line)
        if m:
            out.append({"n": len(out) + 1, "ts": float(m.group(1)), "delays": delays, "clients": clients})
            clients, delays = [], 0
    if clients or delays:  # a block the log ends inside: no SIGTERM time
        out.append({"n": len(out) + 1, "ts": None, "delays": delays, "clients": clients})
    return out


def _decode(b: bytes) -> str:
    return b.decode("utf-8", errors="replace")


def build(case, progress=None, actor: str = "examiner") -> dict:
    """Read every acquired sysdiagnose archive and store what was found in case.db."""
    t0 = time.time()
    arcs = archives(case)
    con = case.connect()
    con.executescript(SCHEMA)
    summary = {"built_at": now_iso(), "archives": [], "powerlog": []}
    events, reboots = [], []
    for ai, arc in enumerate(arcs):
        rel = arc.relative_to(case.folder).as_posix()
        info = {"file": rel, "size": arc.stat().st_size, "install_logs": 0, "shutdown_logs": 0, "powerlogs": 0,
                "error": None}
        try:
            with tarfile.open(arc, "r:*") as tf:
                for mem in tf:
                    if not mem.isfile():
                        continue
                    name = mem.name
                    if _INSTALL_LOG.search(name):
                        info["install_logs"] += 1
                        for e in parse_install_log(_decode(tf.extractfile(mem).read())):
                            events.append((rel, name, e["line_no"], e["ts_text"], e["kind"], e["bundle"], e["detail"]))
                    elif _SHUTDOWN_LOG.search(name):
                        info["shutdown_logs"] += 1
                        for b in parse_shutdown_log(_decode(tf.extractfile(mem).read())):
                            reboots.append((rel, name, b["n"], b["ts"], b["delays"], json.dumps(b["clients"])))
                    elif _POWERLOG.search(name):
                        info["powerlogs"] += 1
                        summary["powerlog"].append(_powerlog(case, arc, tf, mem))
                    if progress:
                        progress((ai + 0.5) / max(1, len(arcs)), f"Reading {Path(name).name}")
        except (tarfile.TarError, OSError, EOFError) as e:
            info["error"] = f"{type(e).__name__}: {e}"
        summary["archives"].append(info)
    with con:
        con.execute("DELETE FROM sysdiag_events")
        con.execute("DELETE FROM sysdiag_reboots")
        con.executemany("INSERT INTO sysdiag_events (archive, member, line_no, ts_text, kind, bundle, detail) "
                        "VALUES (?,?,?,?,?,?,?)", events)
        con.executemany("INSERT INTO sysdiag_reboots (archive, member, n, ts, delays, clients) VALUES (?,?,?,?,?,?)",
                        reboots)
        con.execute("INSERT OR REPLACE INTO meta VALUES ('sysdiag.summary', ?)", (json.dumps(summary),))
    con.close()
    case.audit.append("sysdiagnose.parsed", {"archives": [a["file"] for a in summary["archives"]],
                                             "install_events": len(events), "reboots": len(reboots),
                                             "powerlogs": len(summary["powerlog"]),
                                             "seconds": round(time.time() - t0, 2)}, actor=actor)
    return {"archives": len(arcs), "install_events": len(events), "reboots": len(reboots),
            "powerlogs": len(summary["powerlog"])}


def _powerlog(case, arc: Path, tf, mem) -> dict:
    """Copy one powerlog database out of the archive into the working folder and count its tables."""
    out_dir = case.working / "sysdiag" / safe_component(arc.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = safe_component(Path(mem.name).name)
    if name.lower().endswith(".gz"):
        name = name[:-3]
    out = out_dir / name
    src = tf.extractfile(mem)
    with open(out, "wb") as f:
        shutil.copyfileobj(gzip.GzipFile(fileobj=src) if mem.name.lower().endswith(".gz") else src, f)
    res = {"member": mem.name, "working_copy": out.relative_to(case.folder).as_posix(), "tables": []}
    try:
        con = open_sqlite_ro(out)
        try:
            names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            for t in names:
                try:
                    n = con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                except Exception:
                    n = None
                res["tables"].append([t, n])
        finally:
            con.close()
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"
    return res


def ensure_built(case) -> None:
    con = case.connect()
    try:
        con.executescript(SCHEMA)
        built = con.execute("SELECT 1 FROM meta WHERE key='sysdiag.summary'").fetchone()
    finally:
        con.close()
    if not built and archives(case):
        build(case, actor="orchard")


def shutdown_reboots(case) -> list[dict]:
    ensure_built(case)
    con = case.connect()
    try:
        return [{"n": r["n"], "ts": r["ts"], "delays": r["delays"], "clients": [tuple(x) for x in json.loads(r["clients"])],
                 "source": f"{r['archive']} » {r['member']}"}
                for r in con.execute("SELECT * FROM sysdiag_reboots ORDER BY archive, member, n")]
    finally:
        con.close()


def overview(con) -> dict:
    con.executescript(SCHEMA)
    row = con.execute("SELECT value FROM meta WHERE key='sysdiag.summary'").fetchone()
    summary = json.loads(row[0]) if row else None
    events = [dict(r) for r in con.execute("SELECT * FROM sysdiag_events ORDER BY archive, member, line_no")]
    reboots = [dict(r) for r in con.execute("SELECT * FROM sysdiag_reboots ORDER BY archive, member, n")]
    for r in reboots:
        r["clients"] = json.loads(r["clients"] or "[]")
    apps = {}
    for e in events:
        if e["bundle"] and e["kind"] in ("install", "uninstall", "update", "installing"):
            a = apps.setdefault(e["bundle"], {"bundle": e["bundle"], "installs": 0, "uninstalls": 0, "updates": 0,
                                              "first": None, "last": None, "last_kind": None})
            a[{"install": "installs", "uninstall": "uninstalls"}.get(e["kind"], "updates")] += e["kind"] != "installing"
            if e["ts_text"]:
                a["first"] = a["first"] or e["ts_text"]
                a["last"] = e["ts_text"]
            if e["kind"] in ("install", "uninstall"):
                a["last_kind"] = e["kind"]
    return {"summary": summary, "events": events, "reboots": reboots,
            "apps": sorted(apps.values(), key=lambda a: (a["last"] or "", a["bundle"]), reverse=True)}
