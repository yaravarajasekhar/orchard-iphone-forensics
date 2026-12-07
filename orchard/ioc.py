"""Spyware checks: compare a backup with published indicators of compromise (STIX 2).

Written for Orchard from the public descriptions of the methods (Amnesty International's Pegasus
forensic methodology, Citizen Lab's KingSpawn report, Kaspersky's iShutdown article, and MVT's
documentation of which iOS files it looks at). No MVT code is used: MVT's licence permits use only with
the device owner's consent, which a seized phone does not have.

Indicators come from orchard/iocs/ (the pinned snapshot, see iocs/README.md) and from CASE/iocs/
(files the examiner imported). Nothing here goes online. A match is a lead for an expert, not proof.

Severities
  critical  a value in the backup equals a published indicator
  high      the database looks altered (rows pointing at records that are gone)
  medium    a published heuristic fits (not an indicator match): review
  info      context worth recording (Lockdown Mode, installed configuration profiles)
"""
from __future__ import annotations

import hashlib
import json
import plistlib
import re
import time
import uuid
from collections import defaultdict
from pathlib import Path

from .util import has_table, mac_to_unix, now_iso, open_sqlite_working, safe_component, table_columns

BUNDLED = Path(__file__).parent / "iocs"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ioc_findings (id INTEGER PRIMARY KEY, run TEXT, check_id TEXT, severity TEXT,
    title TEXT, detail TEXT, ioc_type TEXT, ioc_value TEXT, ioc_name TEXT, ioc_file TEXT, artifact TEXT,
    domain TEXT, path TEXT, src_table TEXT, src_rowid INTEGER, value TEXT, ts REAL);
"""

SEVERITIES = ("critical", "high", "medium", "info")

# STIX 2 object path -> Orchard indicator type
STIX_TYPES = {
    "domain-name:value": "domain", "ipv4-addr:value": "domain", "ipv6-addr:value": "domain",
    "url:value": "url", "process:name": "process", "email-addr:value": "email",
    "file:name": "file_name", "file:path": "file_path", "file:hashes.sha256": "sha256",
    "file:hashes.'SHA-256'": "sha256", "file:hashes.md5": "md5", "file:hashes.'MD5'": "md5",
    "file:hashes.sha1": "sha1", "file:hashes.'SHA-1'": "sha1", "app:id": "app_id",
    "configuration-profile:id": "profile_id",
}
TYPE_LABEL = {"domain": "Domain", "url": "Web address", "process": "Process name", "email": "E-mail address",
              "file_name": "File name", "file_path": "File path", "sha256": "SHA-256", "md5": "MD5",
              "sha1": "SHA-1", "app_id": "App ID", "profile_id": "Configuration profile ID"}
_CMP = re.compile(r"([a-z0-9\-]+:[A-Za-z0-9_.'\-]+)\s*=\s*'((?:[^'\\]|\\.)*)'")


# --------------------------------------------------------------- indicators
class Indicators:
    def __init__(self):
        self.by_type: dict[str, dict[str, list]] = defaultdict(dict)
        self.files: list[dict] = []
        self.skipped: dict[str, int] = defaultdict(int)

    def __len__(self):
        return sum(len(v) for v in self.by_type.values())

    def add_bundle(self, data: bytes, label: str, origin: str) -> dict:
        """Read one STIX 2 bundle. Returns {indicators, skipped} for that file."""
        doc = json.loads(data.decode("utf-8-sig"))
        objs = doc.get("objects") or [] if isinstance(doc, dict) else []
        malware = {o.get("id"): o.get("name") for o in objs if isinstance(o, dict) and o.get("type") == "malware"}
        names = {}
        for o in objs:
            if isinstance(o, dict) and o.get("type") == "relationship" and o.get("target_ref") in malware:
                names[o.get("source_ref")] = malware[o["target_ref"]]
        n = skipped = 0
        for o in objs:
            if not isinstance(o, dict) or o.get("type") != "indicator":
                continue
            pattern = o.get("pattern") or ""
            if " AND " in pattern.upper():  # a single value cannot satisfy a conjunction: not used
                skipped += 1
                self.skipped["combined pattern"] += 1
                continue
            hits = _CMP.findall(pattern)
            if not hits:
                skipped += 1
                self.skipped["unreadable pattern"] += 1
                continue
            for path, value in hits:
                kind = STIX_TYPES.get(path)
                if not kind:
                    skipped += 1
                    self.skipped[path] += 1
                    continue
                value = value.replace("\\'", "'").replace("\\\\", "\\").strip()
                key = _norm(kind, value)
                if not key:
                    continue
                self.by_type[kind].setdefault(key, []).append(
                    {"name": names.get(o.get("id")) or o.get("name") or label, "file": label, "origin": origin,
                     "value": value})
                n += 1
        return {"indicators": n, "skipped": skipped}

    # ---------------------------------------------------------- matching
    def match(self, kind: str, value) -> list:
        if value is None:
            return []
        key = _norm(kind, str(value))
        if not key:
            return []
        if kind == "domain":
            return self.match_domain(key)
        return self.by_type.get(kind, {}).get(key, [])

    def match_domain(self, host: str) -> list:
        """A domain indicator matches the domain itself and every name below it."""
        d = self.by_type.get("domain")
        if not d:
            return []
        host = (host or "").lower().strip(".")
        parts = host.split(".")
        for i in range(len(parts) - 1):
            hit = d.get(".".join(parts[i:]))
            if hit:
                return hit
        return []

    def match_url(self, url: str) -> tuple[str, list]:
        """(what matched, metas) for a web address: the exact URL, else its host."""
        hit = self.by_type.get("url", {}).get(_norm("url", url))
        if hit:
            return url, hit
        host = url_host(url)
        if host:
            hit = self.match_domain(host)
            if hit:
                return host, hit
        return "", []

    def match_path(self, path: str) -> list:
        """File path indicators: equal, or the indicator is a folder above the path."""
        fp = self.by_type.get("file_path")
        if not fp or not path:
            return []
        p = path.rstrip("/")
        hit = fp.get(p) or fp.get(p + "/")
        if hit:
            return hit
        parts = p.split("/")
        for i in range(len(parts) - 1, 1, -1):
            hit = fp.get("/".join(parts[:i]) + "/")
            if hit:
                return hit
        return []


def _norm(kind: str, value: str) -> str:
    v = (value or "").strip()
    if kind in ("domain", "email", "sha256", "md5", "sha1", "url"):
        v = v.lower()
    if kind == "domain":
        v = v.strip(".")
        if v.startswith("*."):
            v = v[2:]
    if kind == "profile_id":
        v = v.upper()
    return v


_URL_RX = re.compile(r"(?i)\b(?:https?|ftp)://[^\s<>\"'\]\)]+")
_HOST_RX = re.compile(r"(?i)(?<![@\w.-])((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?![\w-])")


def url_host(url: str) -> str:
    m = re.match(r"(?i)^[a-z][a-z0-9+.-]*://(?:[^@/]*@)?([^/:?#]+)", url or "")
    return m.group(1).lower() if m else ""


def urls_in(text: str) -> list[str]:
    """Web addresses and bare domain names in free text (messages, notes)."""
    if not text:
        return []
    out = _URL_RX.findall(text)
    rest = _URL_RX.sub(" ", text)
    out += _HOST_RX.findall(rest)
    return out


def bundled_files() -> list[dict]:
    """The snapshot listed in iocs/sources.json, each marked present / missing / changed."""
    try:
        src = json.loads((BUNDLED / "sources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    lock = {}
    try:
        lock = json.loads((BUNDLED / "sources.lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    out = []
    for f in src.get("files", []):
        if f.get("not_indicators"):
            continue
        p = BUNDLED / f["path"]
        row = {"path": f["path"], "name": f["name"], "publisher": f.get("publisher"), "licence": f.get("licence"),
               "attribution": f.get("attribution"), "url": f.get("url"), "pinned_sha256": f["sha256"],
               "origin": "snapshot", "present": p.is_file()}
        if row["present"]:
            row["sha256"] = _sha256_file(p)
            row["state"] = "verified" if row["sha256"] == f["sha256"] else \
                ("updated" if lock.get(f["path"]) == row["sha256"] else "changed")
        else:
            row["state"] = "missing"
        out.append(row)
    return out


def imported_files(case) -> list[dict]:
    d = case.folder / "iocs"
    out = []
    if d.is_dir():
        for p in sorted(d.iterdir()):
            if p.is_file() and p.suffix.lower() in (".stix2", ".json"):
                out.append({"path": p.name, "name": p.name, "origin": "imported", "present": True,
                            "sha256": _sha256_file(p), "state": "imported"})
    return out


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1024 * 1024), b""):
            h.update(b)
    return h.hexdigest()


_CACHE: dict = {}


def load(case) -> Indicators:
    """All indicator files: the snapshot (present ones) and the case's imported files."""
    ind = Indicators()
    for row in bundled_files() + imported_files(case):
        if not row["present"]:
            continue
        p = (BUNDLED / row["path"]) if row["origin"] == "snapshot" else (case.folder / "iocs" / row["path"])
        key = (str(p), row["sha256"])
        try:
            if key not in _CACHE:
                one = Indicators()
                stats = one.add_bundle(p.read_bytes(), row["path"], row["origin"])
                _CACHE[key] = (one, stats)
            one, stats = _CACHE[key]
        except (OSError, ValueError, UnicodeDecodeError) as e:
            ind.files.append({**row, "error": f"{type(e).__name__}: {e}", "indicators": 0})
            continue
        for kind, vals in one.by_type.items():
            dst = ind.by_type[kind]
            for k, metas in vals.items():
                dst.setdefault(k, []).extend(metas)
        for k, v in one.skipped.items():
            ind.skipped[k] += v
        ind.files.append({**row, **stats})
    return ind


def snapshot_digest(files: list[dict]) -> str | None:
    used = sorted((f["path"], f["origin"], f["sha256"]) for f in files if f.get("sha256") and not f.get("error"))
    if not used:
        return None
    return hashlib.sha256(json.dumps(used).encode()).hexdigest()


def import_file(case, filename: str, data: bytes, actor: str = "examiner") -> dict:
    """Copy an examiner-supplied STIX 2 file into CASE/iocs/ after checking that it reads."""
    probe = Indicators()
    try:
        stats = probe.add_bundle(data, filename, "imported")
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError(f"This is not a STIX 2 JSON file ({type(e).__name__}).") from e
    if not stats["indicators"]:
        raise ValueError("The file holds no indicators Orchard can use (domains, processes, paths, e-mail "
                         "addresses, app IDs, profile IDs or file hashes).")
    d = case.folder / "iocs"
    d.mkdir(exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()
    for p in d.iterdir():
        if p.is_file() and _sha256_file(p) == digest:
            return {"name": p.name, "sha256": digest, "indicators": stats["indicators"], "duplicate": True}
    stem = safe_component(Path(filename or "indicators").stem)[:60] or "indicators"
    name = f"{stem}.stix2"
    i = 2
    while (d / name).exists():
        name = f"{stem}-{i}.stix2"
        i += 1
    (d / name).write_bytes(data)
    case.audit.append("ioc.imported", {"file": name, "original_name": filename, "sha256": digest,
                                       "indicators": stats["indicators"], "skipped": stats["skipped"]}, actor=actor)
    return {"name": name, "sha256": digest, "indicators": stats["indicators"], "duplicate": False}


def remove_imported(case, name: str, actor: str = "examiner") -> None:
    p = (case.folder / "iocs" / name).resolve()
    if (case.folder / "iocs").resolve() not in p.parents or not p.is_file():
        raise ValueError("No such imported file.")
    digest = _sha256_file(p)
    removed = case.folder / "iocs" / "removed"
    removed.mkdir(exist_ok=True)
    p.replace(removed / f"{int(time.time())}-{p.name}")  # kept, not deleted: the audit log names it
    case.audit.append("ioc.import_removed", {"file": name, "sha256": digest}, actor=actor)


# ------------------------------------------------------------------ checks
# Where each system domain lives on the phone (Apple's Domains.plist, documented at
# gist.github.com/bfricka/e184dad186a346534d60da586a23833e). Used to turn backup paths into phone paths.
DOMAIN_ROOTS = {
    "HomeDomain": "/var/mobile", "MediaDomain": "/var/mobile", "CameraRollDomain": "/var/mobile",
    "KeyboardDomain": "/var/mobile", "TonesDomain": "/var/mobile", "HomeKitDomain": "/var/mobile",
    "RootDomain": "/var/root", "WirelessDomain": "/var/wireless", "SystemPreferencesDomain": "/var/preferences",
    "DatabaseDomain": "/var/db", "KeychainDomain": "/var/Keychains", "InstallDomain": "/var/installd",
    "NetworkDomain": "/var/networkd", "ProtectedDomain": "/var/protected", "MobileDeviceDomain": "/var/MobileDevice",
    "HealthDomain": "/var/mobile/Library", "BooksDomain": "/var/mobile/Media/Books",
    "ManagedPreferencesDomain": "/var/Managed Preferences",
}


class _Run:
    def __init__(self, case, con, backup, ind, progress=None):
        self.case, self.con, self.backup, self.ind = case, con, backup, ind
        self.findings: list[dict] = []
        self.progress = progress

    def add(self, check_id, severity, title, detail="", metas=None, ioc_type=None, ioc_value=None, artifact=None,
            domain=None, path=None, src_table=None, src_rowid=None, value=None, ts=None):
        m = (metas or [{}])[0]
        others = sorted({x.get("file") for x in (metas or []) if x.get("file")} - {m.get("file")})
        if others:
            detail = (detail + " " if detail else "") + "Also listed in " + ", ".join(others) + "."
        self.findings.append(dict(check_id=check_id, severity=severity, title=title, detail=detail,
                                  ioc_type=ioc_type, ioc_value=m.get("value") or ioc_value, ioc_name=m.get("name"),
                                  ioc_file=m.get("file"), artifact=artifact, domain=domain, path=path,
                                  src_table=src_table, src_rowid=src_rowid,
                                  value=None if value is None else str(value)[:2000], ts=ts))

    def ioc(self, check_id, kind, candidate, title, **kw):
        metas = self.ind.match(kind, candidate)
        if metas:
            kw.setdefault("value", candidate)
            self.add(check_id, "critical", title, metas=metas, ioc_type=kind, ioc_value=candidate, **kw)
        return bool(metas)

    def url(self, check_id, text, title, **kw) -> int:
        n = 0
        seen = set()
        shown = kw.pop("value", None) or text
        for u in urls_in(text):
            if u.lower() in seen:
                continue
            seen.add(u.lower())
            what, metas = (self.ind.match_url(u) if "://" in u else (u, self.ind.match_domain(u)))
            if metas:
                kind = "url" if what == u and "://" in u else "domain"
                self.add(check_id, "critical", title, metas=metas, ioc_type=kind, ioc_value=what, value=shown, **kw)
                n += 1
        return n

    # ---------------------------------------------------------- helpers
    def bf(self, domain, path):
        return self.backup.find(domain, path) if self.backup else None

    def sqlite(self, bf):
        return open_sqlite_working(self.backup.extract_sqlite(bf))

    def plist(self, bf):
        try:
            return plistlib.loads(self.backup.read_bytes(bf))
        except Exception:
            return None


def _check_manifest(r: _Run):
    """Every backed-up path against file-path and file-name indicators, and domain-like parts of names."""
    n = 0
    names = r.ind.by_type.get("file_name", {})
    for row in r.con.execute("SELECT file_id, domain, path, name FROM files"):
        n += 1
        dom, rel = row["domain"], row["path"] or ""
        root = DOMAIN_ROOTS.get(dom)
        cands = ["/" + rel]
        if root:
            cands += [f"{root}/{rel}", f"/private{root}/{rel}"]
        for c in cands:
            metas = r.ind.match_path(c)
            if metas:
                r.add("manifest", "critical", "A backed-up file sits at a path named by an indicator",
                      metas=metas, ioc_type="file_path", artifact="Backup manifest", domain=dom, path=rel, value=c)
                break
        if row["name"] and row["name"] in names:
            r.add("manifest", "critical", "A backed-up file has a name listed as an indicator",
                  metas=names[row["name"]], ioc_type="file_name", artifact="Backup manifest", domain=dom, path=rel,
                  value=row["name"])
        for part in re.split(r"[/_]", rel):
            if "." in part and not part.startswith("."):
                metas = r.ind.match_domain(part.lower())
                if metas:
                    r.add("manifest", "critical", "A backed-up file name contains a domain listed as an indicator",
                          metas=metas, ioc_type="domain", artifact="Backup manifest", domain=dom, path=rel, value=part)
                    break
    return {"examined": n}


def _check_apps(r: _Run):
    seen = set()
    if r.backup:
        seen |= set(r.backup.installed_apps())
    if has_table(r.con, "apps"):
        seen |= {x[0] for x in r.con.execute("SELECT bundle_id FROM apps")}
    for d, in r.con.execute("SELECT DISTINCT domain FROM files WHERE domain LIKE 'AppDomain%'"):
        seen.add(d.split("-", 1)[1] if "-" in d else d)
    for b in sorted(seen):
        r.ioc("apps", "app_id", b, "An installed app's ID is listed as an indicator", artifact="Installed apps", value=b)
    return {"examined": len(seen)}


def _check_messages(r: _Run):
    """Web addresses and domains in iMessage, SMS and RCS (and other apps in the case index except WhatsApp)."""
    n = 0
    for m in r.con.execute("SELECT id, app, ts, body, attachments, direction, src_table, src_rowid FROM messages "
                           "WHERE app NOT LIKE 'WhatsApp%'"):
        n += 1
        if m["body"]:
            r.url("messages", m["body"], f"A {m['app']} message contains a web address or domain listed as an indicator",
                  artifact=m["app"], src_table=m["src_table"], src_rowid=m["src_rowid"], ts=m["ts"])
        for a in _j(m["attachments"], []):
            p = (a or {}).get("path") or ""
            if p:
                metas = r.ind.match_path(p) or r.ind.match_path("/private" + p if p.startswith("/var/") else p)
                if metas:
                    r.add("messages", "critical", "A message attachment path is listed as an indicator", metas=metas,
                          ioc_type="file_path", artifact=m["app"], src_table=m["src_table"], src_rowid=m["src_rowid"],
                          value=p, ts=m["ts"])
                # Amnesty (2021) and MVT describe received attachments under /var/tmp ending in -1 as a
                # trace of exploit delivery over iMessage
                if p.startswith(("/var/tmp/", "/private/var/tmp/")) and p.endswith("-1") and m["direction"] == "in":
                    r.add("messages", "medium", "A received attachment was stored in a temporary folder with a "
                          "name ending in -1, a pattern described in Pegasus exploit reports",
                          artifact=m["app"], src_table=m["src_table"], src_rowid=m["src_rowid"], value=p, ts=m["ts"])
    return {"examined": n}


def _check_whatsapp(r: _Run):
    from . import wa as wa_mod
    try:
        st = wa_mod.Store(r.case)
        if not st.available:
            raise wa_mod.Unavailable("no chat database")
        con = st.db()
    except Exception:
        n = 0  # fall back to the case index
        for m in r.con.execute("SELECT id, app, ts, body, src_table, src_rowid FROM messages WHERE app LIKE 'WhatsApp%'"):
            n += 1
            r.url("whatsapp", m["body"], "A WhatsApp message contains a web address or domain listed as an indicator",
                  artifact=m["app"], src_table=m["src_table"], src_rowid=m["src_rowid"], ts=m["ts"])
        return {"examined": n, "note": "Read from the case index (the chat database is not available)." if n else None,
                "status": "checked" if n else "not_in_backup"}
    try:
        if not st.has(con, "ZWAMESSAGE"):
            return {"examined": 0, "status": "not_in_backup"}
        n = 0
        for m in con.execute(f"SELECT Z_PK, {st.sel(con, 'ZWAMESSAGE', ['ZTEXT', 'ZMESSAGEDATE'])} FROM ZWAMESSAGE "
                             "WHERE ZTEXT IS NOT NULL"):
            n += 1
            r.url("whatsapp", m["ZTEXT"], "A WhatsApp message contains a web address or domain listed as an indicator",
                  artifact=st.app, path="ChatStorage.sqlite", src_table="ZWAMESSAGE", src_rowid=m["Z_PK"],
                  ts=mac_to_unix(m["ZMESSAGEDATE"]))
        return {"examined": n}
    finally:
        con.close()


def _check_browsing(r: _Run):
    """Safari (and other parsed browser) addresses from the case index; Safari's own files when not parsed."""
    n = 0
    if has_table(r.con, "items"):
        for it in r.con.execute("SELECT id, kind, ts, url, data, src_table, src_rowid FROM items "
                                "WHERE url IS NOT NULL OR kind LIKE 'safari%'"):
            n += 1
            texts = [it["url"] or ""]
            d = _j(it["data"], {})
            for k in ("redirect_source", "redirect_destination", "redirect_source_url", "redirect_destination_url",
                      "user_visible_url", "url"):
                if isinstance(d.get(k), str):
                    texts.append(d[k])
            for t in dict.fromkeys(t for t in texts if t):
                r.url("browsing", t, "A web page visited or saved contains a domain listed as an indicator",
                      artifact=it["kind"].replace("_", " ").capitalize(), src_table=it["src_table"],
                      src_rowid=it["src_rowid"], ts=it["ts"], value=t)
    if n or not r.backup:
        return {"examined": n}
    # not parsed into the case index: read the Safari databases directly
    for bf in r.backup.search(basename="History.db", name_substr="Library/Safari/"):
        con = r.sqlite(bf)
        try:
            if has_table(con, "history_items"):
                for row in con.execute("SELECT id, url FROM history_items"):
                    n += 1
                    r.url("browsing", row["url"], "A Safari history address contains a domain listed as an indicator",
                          artifact="Safari history", domain=bf.domain, path=bf.relative_path,
                          src_table="history_items", src_rowid=row["id"], value=row["url"])
        finally:
            con.close()
    return {"examined": n}


def _check_datausage(r: _Run):
    """DataUsage.sqlite: process names against indicators, and signs of deleted or altered rows."""
    bf = r.bf("WirelessDomain", "Library/Databases/DataUsage.sqlite")
    if not bf:
        return {"status": "not_in_backup"}
    con = r.sqlite(bf)
    try:
        if not has_table(con, "ZPROCESS"):
            return {"status": "not_in_backup", "note": "DataUsage.sqlite has no ZPROCESS table."}
        pc = table_columns(con, "ZPROCESS")
        sel = ", ".join(c if c in pc else f"NULL AS {c}" for c in ("ZPROCNAME", "ZBUNDLENAME", "ZFIRSTTIMESTAMP", "ZTIMESTAMP"))
        procs = {row["Z_PK"]: dict(row) for row in con.execute(f"SELECT Z_PK, {sel} FROM ZPROCESS")}
        for pk, p in procs.items():
            name = p["ZPROCNAME"] or ""
            short = name.split("/", 1)[0]
            ts = mac_to_unix(p["ZFIRSTTIMESTAMP"])
            hit = False
            for cand in dict.fromkeys(x for x in (name, short) if x):
                hit = r.ioc("datausage", "process", cand, "A process that used the network is listed as an indicator",
                            artifact="Network data usage", domain=bf.domain, path=bf.relative_path,
                            src_table="ZPROCESS", src_rowid=pk, ts=ts) or hit
                if hit:
                    break
            if p["ZBUNDLENAME"]:
                r.ioc("datausage", "app_id", p["ZBUNDLENAME"], "An app that used the network is listed as an indicator",
                      artifact="Network data usage", domain=bf.domain, path=bf.relative_path, src_table="ZPROCESS",
                      src_rowid=pk, ts=ts)
        # rows in ZLIVEUSAGE that point at a ZPROCESS row that is no longer there
        if has_table(con, "ZLIVEUSAGE") and "ZHASPROCESS" in table_columns(con, "ZLIVEUSAGE"):
            lc = table_columns(con, "ZLIVEUSAGE")
            tcol = "ZTIMESTAMP" if "ZTIMESTAMP" in lc else "NULL"
            missing = defaultdict(list)
            for row in con.execute(f"SELECT Z_PK, ZHASPROCESS, {tcol} AS t FROM ZLIVEUSAGE WHERE ZHASPROCESS IS NOT NULL"):
                if row["ZHASPROCESS"] not in procs:
                    missing[row["ZHASPROCESS"]].append((row["Z_PK"], row["t"]))
            for proc_pk, rows in sorted(missing.items()):
                r.add("datausage", "high", f"{len(rows)} network-usage row(s) point at process record {proc_pk}, "
                      "which is missing from ZPROCESS",
                      "The process record was deleted while its usage rows stayed. MVT and Amnesty describe this as a "
                      "sign that records were removed from the database.", artifact="Network data usage",
                      domain=bf.domain, path=bf.relative_path, src_table="ZLIVEUSAGE", src_rowid=rows[0][0],
                      value=f"ZLIVEUSAGE.Z_PK {', '.join(str(x[0]) for x in rows[:20])} → ZPROCESS.Z_PK {proc_pk}",
                      ts=mac_to_unix(rows[0][1]))
        # gaps in the ZPROCESS primary keys
        if procs:
            ids = sorted(procs)
            gaps = [i for i in range(ids[0], ids[-1]) if i not in procs]
            if gaps:
                shown = ", ".join(str(g) for g in gaps[:30]) + (" …" if len(gaps) > 30 else "")
                r.add("datausage", "medium", f"{len(gaps)} process record number(s) are missing from the sequence",
                      "ZPROCESS numbers its rows in order; missing numbers mean rows were deleted. iOS itself also "
                      "removes old rows, so this is a lead to compare with other evidence, not a finding.",
                      artifact="Network data usage", domain=bf.domain, path=bf.relative_path, src_table="ZPROCESS",
                      value=f"Z_PK {ids[0]}–{ids[-1]}, missing: {shown}")
        return {"examined": len(procs)}
    finally:
        con.close()


def _check_tcc(r: _Run):
    bf = r.bf("HomeDomain", "Library/TCC/TCC.db")
    if not bf:
        return {"status": "not_in_backup"}
    con = r.sqlite(bf)
    try:
        if not has_table(con, "access"):
            return {"status": "not_in_backup", "note": "TCC.db has no access table."}
        cols = table_columns(con, "access")
        n = 0
        for row in con.execute(f"SELECT rowid AS rid, client, {'service' if 'service' in cols else 'NULL'} AS service FROM access"):
            n += 1
            c = row["client"] or ""
            for kind in ("process", "app_id"):
                if r.ioc("tcc", kind, c, f"An app or process with privacy permission ({row['service']}) is listed as an indicator",
                         artifact="Privacy permissions", domain=bf.domain, path=bf.relative_path, src_table="access",
                         src_rowid=row["rid"]):
                    break
            else:
                if c.startswith("/"):
                    r.ioc("tcc", "process", c.rsplit("/", 1)[-1], "A process with privacy permission is listed as an indicator",
                          artifact="Privacy permissions", domain=bf.domain, path=bf.relative_path, src_table="access",
                          src_rowid=row["rid"])
                    metas = r.ind.match_path(c)
                    if metas:
                        r.add("tcc", "critical", "A program with privacy permission runs from a path named by an indicator",
                              metas=metas, ioc_type="file_path", artifact="Privacy permissions", domain=bf.domain,
                              path=bf.relative_path, src_table="access", src_rowid=row["rid"], value=c)
        return {"examined": n}
    finally:
        con.close()


def _check_locationd(r: _Run):
    bf = r.bf("RootDomain", "Library/Caches/locationd/clients.plist") or \
        r.bf("HomeDomain", "Library/Caches/locationd/clients.plist")
    if not bf:
        return {"status": "not_in_backup"}
    pl = r.plist(bf)
    if not isinstance(pl, dict):
        return {"status": "error", "note": "clients.plist could not be read."}
    n = 0
    for key, entry in pl.items():
        n += 1
        vals = [str(key)]
        if isinstance(entry, dict):
            vals += [str(entry[k]) for k in ("Executable", "BundlePath", "BundleId", "Registered") if entry.get(k)]
        for v in dict.fromkeys(vals):
            for cand in dict.fromkeys(x for x in (v, v.rsplit("/", 1)[-1], v.split(":", 1)[-1]) if x):
                if r.ioc("locationd", "process", cand, "A program that asked for location access is listed as an indicator",
                         artifact="Location clients", domain=bf.domain, path=bf.relative_path, value=v) or \
                        r.ioc("locationd", "app_id", cand, "An app that asked for location access is listed as an indicator",
                              artifact="Location clients", domain=bf.domain, path=bf.relative_path, value=v):
                    break
            if v.startswith("/"):
                metas = r.ind.match_path(v)
                if metas:
                    r.add("locationd", "critical", "A program that asked for location access runs from a path named by an indicator",
                          metas=metas, ioc_type="file_path", artifact="Location clients", domain=bf.domain,
                          path=bf.relative_path, value=v)
    return {"examined": n}


def _check_profiles(r: _Run):
    if not r.backup:
        return {"status": "unavailable"}
    files = [bf for bf in r.backup.search(name_substr="ConfigurationProfiles/") if bf.is_file]
    if not files:
        return {"status": "not_in_backup"}
    n = 0
    for bf in files:
        pl = r.plist(bf)
        if pl is None:
            continue
        n += 1
        name = bf.relative_path.rsplit("/", 1)[-1]
        if name == "MCProfileEvents.plist":
            for ev in pl.get("ProfileEvents", []) if isinstance(pl, dict) else []:
                for ident, d in (ev or {}).items() if isinstance(ev, dict) else []:
                    proc = (d or {}).get("process") if isinstance(d, dict) else None
                    if proc:
                        r.ioc("profiles", "process", str(proc).rsplit("/", 1)[-1],
                              f"The process that changed profile {ident} is listed as an indicator",
                              artifact="Configuration profiles", domain=bf.domain, path=bf.relative_path, value=proc)
            continue
        for d in _profile_dicts(pl):
            puuid, pid = d.get("PayloadUUID"), d.get("PayloadIdentifier")
            hit = False
            for v in (puuid, pid):
                if v:
                    hit = r.ioc("profiles", "profile_id", str(v), "An installed configuration profile is listed as an indicator",
                                artifact="Configuration profiles", domain=bf.domain, path=bf.relative_path) or hit
            if not hit and name.startswith("profile-") and (pid or puuid):
                label = d.get("PayloadDisplayName") or pid or puuid
                org = d.get("PayloadOrganization")
                r.add("profiles", "info", f"Configuration profile installed: {label}",
                      "Profiles can install certificates, VPNs and device management. Check that this one is expected"
                      + (f" (organisation: {org})." if org else "."),
                      artifact="Configuration profiles", domain=bf.domain, path=bf.relative_path,
                      value=f"{pid or ''} {puuid or ''}".strip(), ts=_ts(d.get("InstallDate")))
    return {"examined": n}


def _profile_dicts(pl):
    if isinstance(pl, dict):
        if "PayloadUUID" in pl or "PayloadIdentifier" in pl:
            yield pl
        for k in ("ProfileList", "Profiles"):
            for x in pl.get(k) or []:
                if isinstance(x, dict):
                    yield from _profile_dicts(x)


def _check_idstatus(r: _Run):
    bf = r.bf("HomeDomain", "Library/Preferences/com.apple.identityservices.idstatuscache.plist") or \
        r.bf("HomeDomain", "Library/IdentityServices/idstatuscache.plist")
    if not bf:
        return {"status": "not_in_backup"}
    pl = r.plist(bf)
    if not isinstance(pl, dict):
        return {"status": "error", "note": "The file could not be read."}
    n = 0
    for service, entries in pl.items():
        if not isinstance(entries, dict):
            continue
        for ident, d in entries.items():
            n += 1
            who = str(ident)
            addr = who.split(":", 1)[1] if who.lower().startswith(("mailto:", "tel:")) else who
            ts = mac_to_unix(d.get("LookupDate")) if isinstance(d, dict) and isinstance(d.get("LookupDate"), (int, float)) else None
            if "@" in addr:
                _id_hit(r, addr, service, who, bf, ts)
    return {"examined": n}


def _id_hit(r, addr, service, who, bf, ts):
    metas = r.ind.match("email", addr)
    if metas:
        r.add("idstatus", "critical", "The iPhone looked up an iMessage or FaceTime account listed as an indicator",
              "Pegasus used attacker-controlled Apple accounts to deliver exploits (Amnesty International, 2021). "
              "LookupDate is read as Mac absolute time, as MVT documents.",
              metas=metas, ioc_type="email", artifact="Account lookups (idstatuscache)", domain=bf.domain,
              path=bf.relative_path, value=f"{service}: {who}", ts=ts)


def _check_calendar(r: _Run):
    if not has_table(r.con, "items"):
        return {"status": "unavailable"}
    n = 0
    for it in r.con.execute("SELECT id, ts, title, body, data, src_table, src_rowid FROM items WHERE kind='calendar_event'"):
        n += 1
        d = _j(it["data"], {})
        people = [d.get("organizer") or ""] + list(d.get("invitees") or [])
        for p in people:
            for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", str(p)):
                r.ioc("calendar", "email", e, "A calendar organiser or invitee is listed as an indicator",
                      artifact="Calendar", src_table=it["src_table"], src_rowid=it["src_rowid"], ts=it["ts"], value=p)
        # Citizen Lab (2023) and MVT: QuaDream's exploit arrived as an iCloud calendar invitation, leaving
        # events titled "Meeting" with the notes "Notes"
        if (it["title"] or "").strip() == "Meeting" and (it["body"] or "").strip() == "Notes":
            r.add("calendar", "medium", "A calendar event titled “Meeting” with the notes “Notes”",
                  "This matches the invitations QuaDream's KingSpawn used (Citizen Lab and Microsoft, April 2023). "
                  "Ordinary events can look the same: check who sent it and when.",
                  artifact="Calendar", src_table=it["src_table"], src_rowid=it["src_rowid"], ts=it["ts"],
                  value=f"{it['title']} / {it['body']}")
    return {"examined": n}


def _check_shutdown(r: _Run):
    from . import sysdiag
    archives = sysdiag.archives(r.case)
    if not archives:
        return {"status": "not_acquired", "note": "No sysdiagnose was acquired for this case."}
    n = 0
    for ent in sysdiag.shutdown_reboots(r.case):
        n += 1
        for pid, path in ent["clients"]:
            base = path.rsplit("/", 1)[-1]
            if not r.ioc("shutdown", "process", base, "A process still running at shutdown is listed as an indicator",
                         artifact="Sysdiagnose shutdown log", path=ent["source"], value=f"pid {pid}: {path}", ts=ent["ts"]):
                metas = r.ind.match_path(path)
                if metas:
                    r.add("shutdown", "critical", "A process still running at shutdown runs from a path named by an indicator",
                          metas=metas, ioc_type="file_path", artifact="Sysdiagnose shutdown log", path=ent["source"],
                          value=f"pid {pid}: {path}", ts=ent["ts"])
                elif path.startswith(("/private/var/db/", "/private/var/tmp/")):
                    r.add("shutdown", "medium", "A process that delayed shutdown ran from /private/var/db or /private/var/tmp",
                          "Kaspersky (iShutdown, January 2024) found Pegasus processes in these folders. Apple's own "
                          "processes can run there too: review.", artifact="Sysdiagnose shutdown log", path=ent["source"],
                          value=f"pid {pid}: {path}", ts=ent["ts"])
        if ent["delays"] > 4:
            r.add("shutdown", "medium", f"Shutdown was delayed {ent['delays']} times by processes that would not stop",
                  "Kaspersky reports two or three such notices on ordinary phones and more than four on infected ones.",
                  artifact="Sysdiagnose shutdown log", path=ent["source"], value=f"reboot {ent['n']}", ts=ent["ts"])
    return {"examined": n}


def _check_crashlogs(r: _Run):
    d = r.case.folder / "acquisition" / "crash_logs"
    if not d.is_dir():
        return {"status": "not_acquired", "note": "No crash logs were acquired for this case."}
    n = 0
    for p in sorted(d.rglob("*")):
        if not p.is_file():
            continue
        n += 1
        rel = p.relative_to(r.case.folder).as_posix()
        m = re.match(r"^(.+?)[-_](\d{4}-\d{2}-\d{2})", p.name)
        cands = [m.group(1)] if m else []
        if p.suffix.lower() in (".ips", ".crash", ".synced", ".log"):
            try:
                with open(p, "rb") as f:
                    head = f.readline(65536)
                meta = json.loads(head) if head.strip().startswith(b"{") else {}
                cands += [str(meta[k]) for k in ("app_name", "name", "procName") if meta.get(k)]
                if meta.get("bundleID"):
                    r.ioc("crashlogs", "app_id", meta["bundleID"], "A crashed app is listed as an indicator",
                          artifact="Crash and diagnostic logs", path=rel, value=meta["bundleID"])
            except (OSError, ValueError):
                pass
        for c in dict.fromkeys(cands):
            r.ioc("crashlogs", "process", c, "A process in the crash and diagnostic logs is listed as an indicator",
                  artifact="Crash and diagnostic logs", path=rel, value=c)
    return {"examined": n}


def _check_hashes(r: _Run):
    shas = r.ind.by_type.get("sha256")
    if not has_table(r.con, "file_hashes"):
        return {"status": "unavailable", "note": "Build the file hash index (Files page) to compare file hashes."}
    n = 0
    for row in r.con.execute("SELECT h.file_id, h.sha256, f.domain, f.path FROM file_hashes h "
                             "LEFT JOIN files f ON f.file_id = h.file_id"):
        n += 1
        if shas and row["sha256"] and row["sha256"].lower() in shas:
            r.add("hashes", "critical", "A backed-up file's SHA-256 is listed as an indicator",
                  metas=shas[row["sha256"].lower()], ioc_type="sha256", artifact="File hashes", domain=row["domain"],
                  path=row["path"], value=row["sha256"])
    return {"examined": n}


def _check_lockdown_mode(r: _Run):
    bf = r.bf("HomeDomain", "Library/Preferences/.GlobalPreferences.plist")
    if not bf:
        return {"status": "not_in_backup"}
    pl = r.plist(bf)
    if not isinstance(pl, dict) or "LDMGlobalEnabled" not in pl:
        return {"examined": 1, "note": "The setting is not recorded in this backup."}
    on = bool(pl.get("LDMGlobalEnabled"))
    r.add("lockdown", "info", "Lockdown Mode is " + ("on" if on else "off"),
          "Lockdown Mode is Apple's protection for people at risk of targeted spyware.", artifact="Settings",
          domain=bf.domain, path=bf.relative_path, value=f"LDMGlobalEnabled = {pl.get('LDMGlobalEnabled')}")
    return {"examined": 1}


CHECKS = [
    ("manifest", "Backed-up file paths and names", _check_manifest, False),
    ("apps", "Installed apps", _check_apps, False),
    ("messages", "iMessage, SMS and RCS messages", _check_messages, False),
    ("whatsapp", "WhatsApp messages", _check_whatsapp, False),
    ("browsing", "Safari history, tabs and bookmarks", _check_browsing, False),
    ("datausage", "Network data usage by process (DataUsage.sqlite)", _check_datausage, True),
    ("tcc", "Privacy permissions (TCC.db)", _check_tcc, True),
    ("locationd", "Location clients (locationd clients.plist)", _check_locationd, True),
    ("profiles", "Configuration profiles", _check_profiles, True),
    ("idstatus", "iMessage and FaceTime account lookups (idstatuscache)", _check_idstatus, True),
    ("calendar", "Calendar invitations", _check_calendar, False),
    ("shutdown", "Sysdiagnose shutdown log (iShutdown method)", _check_shutdown, False),
    ("crashlogs", "Crash and diagnostic logs", _check_crashlogs, False),
    ("hashes", "File hashes", _check_hashes, False),
    ("lockdown", "Lockdown Mode", _check_lockdown_mode, True),
]


def run(case, backup, progress=None, actor: str = "examiner", cancel=None) -> dict:
    """Run every check, store the findings in case.db (table ioc_findings) and write the audit entry."""
    t0 = time.time()
    ind = load(case)
    digest = snapshot_digest(ind.files)
    con = case.connect()
    con.executescript(SCHEMA)
    run_id = uuid.uuid4().hex[:12]
    r = _Run(case, con, backup, ind, progress)
    results = []
    try:
        for i, (cid, label, fn, needs_backup) in enumerate(CHECKS):
            if cancel is not None and cancel.is_set():
                break
            if progress:
                progress(i / len(CHECKS), f"Checking {label.lower()}")
            before = len(r.findings)
            if needs_backup and not backup:
                res = {"status": "unavailable", "note": "The backup is not available (moved, or still locked)."}
            elif not len(ind) and cid not in ("lockdown", "datausage", "calendar", "shutdown", "profiles", "messages"):
                res = {"status": "no_indicators"}
            else:
                try:
                    res = fn(r) or {}
                except Exception as e:  # one unreadable artifact must not stop the others
                    res = {"status": "error", "note": f"{type(e).__name__}: {e}"}
            res.setdefault("status", "checked")
            results.append({"id": cid, "label": label, "findings": len(r.findings) - before, **res})
        with con:
            con.execute("DELETE FROM ioc_findings")
            con.executemany(
                "INSERT INTO ioc_findings (run, check_id, severity, title, detail, ioc_type, ioc_value, ioc_name, "
                "ioc_file, artifact, domain, path, src_table, src_rowid, value, ts) VALUES "
                "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [(run_id, f["check_id"], f["severity"], f["title"], f["detail"], f["ioc_type"], f["ioc_value"],
                  f["ioc_name"], f["ioc_file"], f["artifact"], f["domain"], f["path"], f["src_table"], f["src_rowid"],
                  f["value"], f["ts"]) for f in r.findings])
            counts = {s: sum(1 for f in r.findings if f["severity"] == s) for s in SEVERITIES}
            summary = {"run": run_id, "finished": now_iso(), "seconds": round(time.time() - t0, 2),
                       "indicators": len(ind), "snapshot_sha256": digest, "counts": counts, "checks": results,
                       "files": [{k: f.get(k) for k in ("path", "origin", "sha256", "state", "indicators", "error")}
                                 for f in ind.files],
                       "skipped": dict(ind.skipped), "cancelled": bool(cancel is not None and cancel.is_set())}
            con.execute("INSERT OR REPLACE INTO meta VALUES ('ioc.last_run', ?)", (json.dumps(summary),))
    finally:
        con.close()
    case.audit.append("ioc.checked", {"run": run_id, "indicators": len(ind), "indicator_files_sha256": digest,
                                      "files": [[f["path"], f.get("sha256")] for f in ind.files if not f.get("error")],
                                      "findings": counts, "checks": {c["id"]: c["status"] for c in results}},
                      actor=actor)
    if progress:
        progress(1.0, "Checks finished")
    return summary


def last_run(con) -> dict | None:
    try:
        row = con.execute("SELECT value FROM meta WHERE key='ioc.last_run'").fetchone()
    except Exception:
        return None
    return json.loads(row[0]) if row else None


def findings(con, severity: str | None = None) -> list[dict]:
    con.executescript(SCHEMA)
    order = "CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END"
    sql = "SELECT * FROM ioc_findings" + (" WHERE severity=?" if severity else "") + f" ORDER BY {order}, check_id, id"
    return [dict(r) for r in con.execute(sql, (severity,) if severity else ())]


def _j(s, default):
    try:
        return json.loads(s) if s else default
    except (TypeError, ValueError):
        return default


def _ts(v):
    import datetime as _dt
    if isinstance(v, _dt.datetime):
        return v.replace(tzinfo=v.tzinfo or _dt.timezone.utc).timestamp()
    return None
