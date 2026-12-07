"""WhatsApp for iOS: a read-only forensic workspace over ChatStorage.sqlite.

Every query runs against the decrypted working copy that ingest made of the database found in the
backup (opened with mode=ro), never against the evidence itself. Each value shown can be traced to a
table and row: `message_raw()` returns every column of every row behind a message.

Schema notes. Column names follow iOS WhatsApp's Core Data store (ZWAMESSAGE, ZWACHATSESSION,
ZWAMEDIAITEM, ZWAGROUPINFO, ZWAGROUPMEMBER, ZWAPROFILEPUSHNAME, ZWAPROFILEPICTUREITEM,
ZWAMESSAGEDATAITEM, ZWABLACKLISTITEM). Columns differ between WhatsApp builds, so every query asks
SQLite which columns exist and reads NULL for the rest. Meanings given for status and type codes are
the commonly published ones; the raw code is always shown next to them.
"""
from __future__ import annotations

import csv
import hashlib
import html
import io
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from .parsers.common import norm_identifier
from .hashindex import media_key_fields
from .util import iso, mac_to_unix, now_iso, open_sqlite_working, safe_component

TYPES = {0: "text", 1: "image", 2: "video", 3: "audio", 4: "contact", 5: "location", 6: "event", 7: "link",
         8: "document", 10: "system", 11: "gif", 14: "deleted", 15: "sticker",
         # Codes below are published by F. Arenaz Benito, "Análisis forense de la aplicación WhatsApp en sistemas
         # Android e iOS" (USAL), as tabulated in B16f00t/whapa libs/whacodes.py. Shown with the raw code.
         28: "disappearing", 38: "image", 39: "video", 46: "poll", 53: "audio", 54: "video", 55: "channel_event",
         58: "ai_feedback", 59: "call", 62: "channel_event", 63: "scheduled_event", 66: "album", 68: "status_mention",
         73: "privacy_event"}
# Message codes whose media can be opened only once on the phone (same source as above).
VIEW_ONCE = {38, 39, 53}
VIDEO_NOTE = {54}
# Kinds rendered as a line in the timeline rather than as a bubble.
SYSTEM_KINDS = {"event", "system", "disappearing", "channel_event", "privacy_event", "ai_feedback"}
TYPE_LABEL = {"image": "Photo", "video": "Video", "audio": "Audio", "contact": "Contact card", "location": "Location",
              "event": "Group event", "document": "Document", "call": "Call", "gif": "GIF", "deleted": "Deleted message",
              "sticker": "Sticker", "link": "Link", "text": "Text", "system": "System message",
              "disappearing": "Disappearing messages setting", "poll": "Poll", "channel_event": "Channel event",
              "ai_feedback": "Meta AI feedback", "scheduled_event": "Event", "album": "Album",
              "status_mention": "Status mention", "privacy_event": "Chat privacy setting"}
TYPE_SOURCE = "published by F. Arenaz Benito (via whapa whacodes.py)"
# ZWACDCALLEVENT.ZOUTCOME: iLEAPP whatsApp.py reads 0 ended, 1 missed, 4 rejected; WhatsApp-Chat-Exporter
# reads 0 completed, 1 and 4 not answered, 2 failed. Both are shown beside the raw code.
CALL_OUTCOME = {0: "ended / completed", 1: "missed", 2: "failed", 4: "rejected / not answered"}
# Commonly published meanings of ZMESSAGESTATUS. Shown beside the raw code, never instead of it.
STATUS = {0: "received", 1: "waiting to send", 2: "sent to server", 3: "sent", 4: "delivered", 5: "read",
          6: "system message", 8: "played"}
MEDIA_TYPES = (1, 2, 3, 8, 11, 15, 38, 39, 53, 54)
MAC_EPOCH = 978307200  # 2001-01-01, Apple's reference date
ORPHAN = -1  # the chat list entry for messages whose chat row is gone
ORPHAN_WHERE = "(ZCHATSESSION IS NULL OR ZCHATSESSION NOT IN (SELECT Z_PK FROM ZWACHATSESSION))"
SENDER_COLORS = ["#53bdeb", "#f7a5c2", "#a5b337", "#e0a85a", "#7ec2b7", "#c3a6ff", "#ff8a7a", "#6bcbef",
                 "#f5c26b", "#9ad97a", "#e58cc9", "#8fb2ff"]

MSG_COLS = ["Z_PK", "ZCHATSESSION", "ZISFROMME", "ZMESSAGETYPE", "ZMESSAGESTATUS", "ZMESSAGEDATE", "ZSENTDATE",
            "ZFROMJID", "ZTOJID", "ZTEXT", "ZGROUPMEMBER", "ZMEDIAITEM", "ZSTARRED", "ZPUSHNAME", "ZSTANZAID",
            "ZGROUPEVENTTYPE", "ZFLAGS", "ZCHILDMESSAGESDELIVEREDCOUNT", "ZCHILDMESSAGESREADCOUNT",
            "ZCHILDMESSAGESPLAYEDCOUNT", "ZMESSAGEERRORSTATUS", "ZSORT", "ZMESSAGEINFO"]
MEDIA_COLS = ["Z_PK", "ZMESSAGE", "ZFILESIZE", "ZMOVIEDURATION", "ZLATITUDE", "ZLONGITUDE", "ZMEDIALOCALPATH",
              "ZMEDIAURL", "ZTHUMBNAILLOCALPATH", "ZXMPPTHUMBPATH", "ZTITLE", "ZVCARDNAME", "ZVCARDSTRING", "ZMETADATA",
              "ZMEDIAKEY"]
DATE_COLS = {"ZMESSAGEDATE", "ZSENTDATE", "ZLASTMESSAGEDATE", "ZCREATIONDATE", "ZSUBJECTTIMESTAMP", "ZREQUESTDATE",
             "ZMEDIAURLDATE", "ZLOCATIONSHARINGENDDATE"}


def chat_kind(jid: str | None) -> str:
    j = (jid or "").lower()
    if j == "status@broadcast":
        return "status"
    if j.endswith("@g.us"):
        return "group"
    if j.endswith("@broadcast"):
        return "broadcast"
    if j.endswith("@newsletter"):
        return "channel"
    return "individual"


def fmt_number(jid: str | None) -> str:
    if not jid:
        return ""
    user = jid.split("@", 1)[0]
    if jid.endswith("@lid"):
        return f"LID {user}"
    if jid.endswith(("@g.us", "@broadcast", "@newsletter")):
        return jid
    d = re.sub(r"\D", "", user)
    if len(d) == 12 and d.startswith("91"):
        return f"+91 {d[2:7]} {d[7:]}"
    return "+" + d if d else jid


def color_for(jid: str | None) -> str:
    h = int(hashlib.sha1((jid or "").encode()).hexdigest()[:6], 16)
    return SENDER_COLORS[h % len(SENDER_COLORS)]


def initials(name: str | None) -> str:
    parts = [p for p in re.split(r"[\s._-]+", (name or "").strip("~+ ")) if p and not p[0].isdigit()]
    if not parts:
        return "#"
    return (parts[0][0] + (parts[1][0] if len(parts) > 1 else "")).upper()


# Which kind of WhatsApp client wrote a message, read from the shape of its message ID (ZSTANZAID, WhatsApp's key_id):
# the rules of WAInsight (akhil-dara) backend/app/ingestion/keyid_classifier.py, built by its author from collected
# samples, not from a WhatsApp document. The iOS database has no device number, so its "no device info" branch applies.
# Shown as a likelihood with its confidence and source, never as a fact.
_KEYID_IPHONE20 = frozenset({"3A", "5E", "4A"})
_KEYID_COMPANION20 = frozenset({"3F", "3E", "3B"})
PLATFORM_SOURCE = "message-ID pattern rules of WAInsight (akhil-dara, keyid_classifier.py); empirical, not documented by WhatsApp"


def platform_of(key_id) -> dict | None:
    if not key_id or not isinstance(key_id, str):
        return None
    n, p2, p4 = len(key_id), key_id[:2].upper(), key_id[:4].upper()
    if n == 16:
        return {"label": "Channel", "confidence": 0.99 if p4 in ("BAE5", "NXR5") else 0.70}
    if n == 22 and key_id.startswith("FTG-"):
        return {"label": "Channel bot", "confidence": 0.98}
    if n == 20:
        if p2 in _KEYID_IPHONE20:
            return {"label": "iPhone", "confidence": 0.85}
        if p2 in _KEYID_COMPANION20:
            return {"label": "Web / desktop", "confidence": 0.80}
        if p2 == "2A":
            return {"label": "iPhone", "confidence": 0.75}
        return None
    if n == 22:
        return {"label": "Web / desktop", "confidence": 0.95 if p4 == "3EB0" else 0.92 if p2 == "3E" else 0.70}
    if n == 32:
        return {"label": "Android", "confidence": 0.97 if p2 == "AC" else 0.90}
    if n == 40:
        return {"label": "Web / desktop", "confidence": 0.75}
    if n <= 10 and key_id.isdigit():
        return {"label": "Android", "confidence": 0.70}
    return None


def pb_decode(blob, depth: int = 0) -> list[dict]:
    """A protobuf message decoded without a schema: [{field, wire, value, sub?}]. Length-delimited values are
    also tried as nested messages (`sub`) and as UTF-8 text (`text`); nothing is assumed about their meaning."""
    from .hashindex import _protobuf_fields
    if blob is None:
        return []
    out = []
    for num, wt, v in _protobuf_fields(bytes(blob)):
        f = {"field": num, "wire": wt}
        if isinstance(v, (bytes, bytearray)):
            v = bytes(v)
            f["hex"] = v.hex()
            f["len"] = len(v)
            try:
                t = v.decode("utf-8")
                if t and all(c.isprintable() or c in "\n\t" for c in t):
                    f["text"] = t
            except UnicodeDecodeError:
                pass
            if depth < 4 and v and wt == 2:
                sub = pb_decode(v, depth + 1)
                # accept as a nested message only when it consumes the bytes cleanly
                if sub and _pb_len(sub) == len(v):
                    f["sub"] = sub
        else:
            f["value"] = v
        out.append(f)
    return out


def _pb_len(fields) -> int:
    """Bytes a decoded field list occupies on the wire (to check a nested decode used every byte)."""
    def vlen(n):
        n, c = int(n), 1
        while n >= 0x80:
            n >>= 7
            c += 1
        return c
    total = 0
    for f in fields:
        total += vlen((f["field"] << 3) | f["wire"])
        if "len" in f:
            total += (vlen(f["len"]) + f["len"]) if f["wire"] == 2 else f["len"]
        else:
            total += vlen(f["value"])
    return total


def _pb_get(fields, num):
    return [f for f in fields or [] if f["field"] == num]


def _pb_text(f):
    return f.get("text") if f else None


def message_metadata(blob) -> dict:
    """What ZWAMEDIAITEM.ZMETADATA says about a message. Field 5 is the quoted message's stanza ID
    (WhatsApp-Chat-Exporter ios_handler.py); fields 17 and 21 were observed by iLEAPP (whatsApp.py) as a forward
    count and a forwarder ID, with no vendor source. Anything else is left in `fields` as stored."""
    fields = pb_decode(blob)
    out: dict = {"fields": fields}
    q = _pb_get(fields, 5)
    if q and _pb_text(q[0]):
        out["quoted_id"] = _pb_text(q[0])
    f17 = _pb_get(fields, 17)
    if f17 and "value" in f17[0]:
        out["forward_score"] = f17[0]["value"]
    f21 = _pb_get(fields, 21)
    if f21 and _pb_text(f21[0]):
        out["forwarder"] = _pb_text(f21[0])
    return out


def reactions(blob) -> list[dict]:
    """Reactions in ZWAMESSAGEINFO.ZRECEIPTINFO, as decoded by iLEAPP whatsAppExtended.py: under field 7, shape
    7.1 {1 key id, 2 JID, 3 emoji, 4 time in ms}, shape 7.2 {1 key id, 2 emoji, 3 time in ms} (who reacted is not
    recorded), and 7.3 {1 emoji, 2 count} (channel totals). Whose JID shape 7.1 carries is not established."""
    out = []
    for f7 in _pb_get(pb_decode(blob), 7):
        for e in _pb_get(f7.get("sub"), 1):
            s = e.get("sub") or []
            t = _pb_get(s, 4)
            out.append({"shape": "7.1", "emoji": _pb_text((_pb_get(s, 3) or [None])[0]),
                        "jid": _pb_text((_pb_get(s, 2) or [None])[0]), "key_id": _pb_text((_pb_get(s, 1) or [None])[0]),
                        "ts": t[0]["value"] / 1000 if t and "value" in t[0] else None})
        for e in _pb_get(f7.get("sub"), 2):
            s = e.get("sub") or []
            t = _pb_get(s, 3)
            out.append({"shape": "7.2", "emoji": _pb_text((_pb_get(s, 2) or [None])[0]), "jid": None,
                        "key_id": _pb_text((_pb_get(s, 1) or [None])[0]),
                        "ts": t[0]["value"] / 1000 if t and "value" in t[0] else None})
        for e in _pb_get(f7.get("sub"), 3):
            s = e.get("sub") or []
            n = _pb_get(s, 2)
            out.append({"shape": "7.3", "emoji": _pb_text((_pb_get(s, 1) or [None])[0]),
                        "count": n[0]["value"] if n and "value" in n[0] else None})
    return [r for r in out if r.get("emoji")]


def _plain(v):
    """A JSON-safe form of a SQLite value, keeping blobs inspectable."""
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return {"$blob": True, "length": len(b), "hex": b[:96].hex(), "truncated": len(b) > 96}
    return v


class Unavailable(Exception):
    pass


class Store:
    """The WhatsApp database of one case, opened read-only on demand."""

    def __init__(self, case, variant: str | None = None):
        self.case = case
        con = case.connect()
        try:
            try:  # cases indexed by older versions lack this index; it makes message lookups instant
                con.execute("CREATE INDEX IF NOT EXISTS messages_src ON messages(src_table, src_rowid)")
                con.commit()
            except Exception:
                pass
            self.sources = [dict(r) for r in con.execute(
                "SELECT * FROM sources WHERE artifact IN ('whatsapp','whatsapp_business') ORDER BY artifact DESC, id")]
            self.idents = {r["norm"]: r["name"] for r in con.execute("SELECT norm, name FROM identities")}
            pick = [s for s in self.sources if s["artifact"] == (variant or "whatsapp")] or self.sources
            self.src = pick[0] if pick else None
            self.files = {}
            if self.src:
                for r in con.execute("SELECT path, file_id, size FROM files WHERE domain=? AND flags=1",
                                     (self.src["domain"],)):
                    self.files[r["path"]] = (r["file_id"], r["size"])
        finally:
            con.close()
        self.app = "WhatsApp Business" if self.src and self.src["artifact"] == "whatsapp_business" else "WhatsApp"
        self.path = None
        if self.src:
            name = safe_component(self.src["path"].rsplit("/", 1)[-1] or "file")
            self.path = case.working / "files" / self.src["file_id"][:2] / self.src["file_id"] / name
        self._cols: dict[str, set] = {}
        self._owner = None

    # ------------------------------------------------------------ basics
    @property
    def available(self) -> bool:
        return bool(self.path and self.path.exists())

    def db(self):
        if not self.src:
            raise Unavailable("No WhatsApp chat database was parsed in this case.")
        if not self.path.exists():
            raise Unavailable("The working copy of ChatStorage.sqlite is missing from the case folder. Re-index the case.")
        from .case import WA_QUERY_INDEXES, open_query_db  # same rows plus indexes for paging (case.py)
        return open_query_db(self.case, self.path, WA_QUERY_INDEXES) or open_sqlite_working(self.path)

    def cols(self, con, table: str) -> set:
        if table not in self._cols:
            self._cols[table] = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        return self._cols[table]

    def has(self, con, table: str) -> bool:
        return bool(self.cols(con, table))

    def sel(self, con, table: str, cols: list, alias: str = "") -> str:
        have = self.cols(con, table)
        pre = f"{alias}." if alias else ""
        return ", ".join(f"{pre}{c} AS {c}" if c in have else f"NULL AS {c}" for c in cols)

    def _memo(self, name: str, fn):
        """A lookup that only changes when the chat database is copied again (re-index), computed once."""
        try:
            st = self.path.stat()
            key = (st.st_size, st.st_mtime_ns)
        except OSError:
            return fn()
        memo = self.__dict__.setdefault("_memos", {})
        hit = memo.get(name)
        if hit is not None and hit[0] == key:
            return hit[1]
        val = fn()
        memo[name] = (key, val)
        return val

    def resolve_file(self, path: str | None, extra=()):
        """Map a path stored by WhatsApp to the backup file holding it: (file_id, size) or None."""
        if not path:
            return None
        p = path.lstrip("/")
        cands = [p, "Message/" + p] + [p + e for e in extra] + ["Message/" + p + e for e in extra]
        if p.startswith("Message/"):
            cands.append(p[len("Message/"):])
        for c in cands:
            hit = self.files.get(c)
            if hit:
                return {"file_id": hit[0], "size": hit[1], "path": c}
        return None

    def owner(self, con) -> str | None:
        if self._owner is None:
            r = con.execute("SELECT ZTOJID, COUNT(*) n FROM ZWAMESSAGE WHERE ZISFROMME=0 AND ZTOJID LIKE '%@s.whatsapp.net' "
                            "GROUP BY ZTOJID ORDER BY n DESC LIMIT 1").fetchone() if "ZTOJID" in self.cols(con, "ZWAMESSAGE") else None
            self._owner = r[0] if r else ""
        return self._owner or None

    # ------------------------------------------------------------ names
    def _names(self, con) -> dict:
        """Everything the database knows about who a JID is."""
        return self._memo("names", lambda: self._read_names(con))

    def _read_names(self, con) -> dict:
        out: dict[str, dict] = {}

        def put(jid, key, val):
            if jid and val:
                out.setdefault(jid, {}).setdefault(key, val)
        if self.has(con, "ZWAPROFILEPUSHNAME"):
            for r in con.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME"):
                put(r[0], "push", r[1])
        if self.has(con, "ZWAGROUPMEMBER"):
            c = self.cols(con, "ZWAGROUPMEMBER")
            name = "ZCONTACTNAME" if "ZCONTACTNAME" in c else "NULL"
            for r in con.execute(f"SELECT ZMEMBERJID, {name} FROM ZWAGROUPMEMBER"):
                put(r[0], "member", r[1])
        c = self.cols(con, "ZWACHATSESSION")
        if "ZPARTNERNAME" in c:
            for r in con.execute("SELECT ZCONTACTJID, ZPARTNERNAME FROM ZWACHATSESSION"):
                put(r[0], "partner", r[1])
        return out

    def namer(self):
        """A jid -> display name function for other modules (None when there is no chat database)."""
        if not self.available:
            return None
        con = self.db()
        try:
            names = self._names(con)
        finally:
            con.close()
        return lambda jid: self.name_for(jid, names)["name"] if jid else None

    def name_for(self, jid: str | None, names: dict) -> dict:
        """Display name with where it came from: address book > WhatsApp contact name > push name > number."""
        if not jid:
            return {"name": "Unknown", "source": None}
        book = self.idents.get(norm_identifier(jid) or "")
        n = names.get(jid, {})
        if chat_kind(jid) == "group":
            return {"name": n.get("partner") or jid, "source": "group subject" if n.get("partner") else None}
        if book:
            return {"name": book, "source": "address book"}
        if n.get("partner"):
            return {"name": n["partner"], "source": "WhatsApp chat name"}
        if n.get("member"):
            return {"name": n["member"], "source": "WhatsApp group member name"}
        if n.get("push"):
            return {"name": "~" + n["push"], "source": "push name (set by the account owner)"}
        return {"name": fmt_number(jid), "source": "number"}

    def avatars(self, con) -> dict:
        return self._memo("avatars", lambda: self._read_avatars(con))

    def _read_avatars(self, con) -> dict:
        out = {}
        if self.has(con, "ZWAPROFILEPICTUREITEM"):
            for r in con.execute("SELECT ZJID, ZPATH FROM ZWAPROFILEPICTUREITEM"):
                hit = self.resolve_file(r[1], (".thumb", ".jpg", ".jpeg"))
                if hit:
                    out[r[0]] = hit["file_id"]
        if "ZPICTUREPATH" in self.cols(con, "ZWAGROUPINFO"):
            for r in con.execute("SELECT s.ZCONTACTJID, g.ZPICTUREPATH FROM ZWAGROUPINFO g "
                                 "JOIN ZWACHATSESSION s ON s.Z_PK = g.ZCHATSESSION"):
                hit = self.resolve_file(r[1], (".thumb", ".jpg", ".jpeg"))
                if hit and r[0] not in out:
                    out[r[0]] = hit["file_id"]
        return out

    # ------------------------------------------------------------ overview
    def summary(self) -> dict:
        if not self.src:
            return {"available": False, "reason": "No WhatsApp chat database was parsed in this case."}
        if not self.available:
            return {"available": False, "reason": "The working copy of ChatStorage.sqlite is missing. Re-index the case."}
        con = self.db()
        try:
            q = lambda sql: con.execute(sql).fetchone()[0]  # noqa: E731
            m = self.cols(con, "ZWAMESSAGE")
            s = self.cols(con, "ZWACHATSESSION")
            out = {
                "available": True, "app": self.app,
                "variants": [x["artifact"] for x in self.sources],
                "source": {"path": self.src["path"], "domain": self.src["domain"], "file_id": self.src["file_id"],
                           "size": self.src["size"], "working_sha256": self.src["working_sha256"]},
                "owner": self.owner(con), "owner_display": fmt_number(self.owner(con)),
                "messages": q("SELECT COUNT(*) FROM ZWAMESSAGE"),
                "orphans": q(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {ORPHAN_WHERE}"),
                "chats": q("SELECT COUNT(*) FROM ZWACHATSESSION"),
                "groups": q("SELECT COUNT(*) FROM ZWACHATSESSION WHERE ZCONTACTJID LIKE '%@g.us'"),
                "archived": q("SELECT COUNT(*) FROM ZWACHATSESSION WHERE ZARCHIVED=1") if "ZARCHIVED" in s else 0,
                "media": q(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZMESSAGETYPE IN {MEDIA_TYPES}"),
                "deleted": q("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZMESSAGETYPE=14"),
                "starred": q("SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZSTARRED=1") if "ZSTARRED" in m else 0,
                "blocked": q("SELECT COUNT(*) FROM ZWABLACKLISTITEM") if self.has(con, "ZWABLACKLISTITEM") else 0,
                "first_ts": mac_to_unix(q("SELECT MIN(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE ZMESSAGEDATE > 0")),
                "last_ts": mac_to_unix(q("SELECT MAX(ZMESSAGEDATE) FROM ZWAMESSAGE")),
            }
            return out
        finally:
            con.close()

    # ------------------------------------------------------------ chat list
    def chats(self, filt: str = "all", q: str | None = None) -> list[dict]:
        out = [dict(c) for c in self._memo("chats", self._all_chats)]  # built once per database copy
        if q:
            ql = q.lower()
            out = [c for c in out if ql in (c["name"] or "").lower() or ql in (c["jid"] or "").lower()
                   or ql in (c["number"] or "").replace(" ", "")]
        if filt == "unread":
            out = [c for c in out if c["unread"]]
        elif filt == "groups":
            out = [c for c in out if c["kind"] == "group"]
        elif filt == "archived":
            out = [c for c in out if c["archived"]]
        elif filt == "all":
            pass
        return out

    def _all_chats(self) -> list[dict]:
        con = self.db()
        try:
            names = self._names(con)
            av = self.avatars(con)
            S = self.cols(con, "ZWACHATSESSION")
            scols = [c for c in ("Z_PK", "ZCONTACTJID", "ZPARTNERNAME", "ZARCHIVED", "ZUNREADCOUNT", "ZREMOVED",
                                 "ZHIDDEN", "ZLASTMESSAGEDATE", "ZSESSIONTYPE") if c in S]
            sessions = [dict(r) for r in con.execute(f"SELECT {', '.join(scols)} FROM ZWACHATSESSION")]
            mcols = self.cols(con, "ZWAMESSAGE")
            star = "SUM(ZSTARRED = 1)" if "ZSTARRED" in mcols else "0"
            stats = {r[0]: r[1:] for r in con.execute(
                f"SELECT ZCHATSESSION, COUNT(*), SUM(ZMESSAGETYPE IN {MEDIA_TYPES} AND ZMESSAGETYPE != 8), "
                f"SUM(ZMESSAGETYPE = 8), SUM(ZMESSAGETYPE = 7 OR ZTEXT LIKE '%http%'), SUM(ZMESSAGETYPE = 14), {star}, "
                f"MIN(ZMESSAGEDATE) FROM ZWAMESSAGE GROUP BY ZCHATSESSION")}
            counts = {k: v[0] for k, v in stats.items()}
            last = {}
            for r in con.execute(
                    f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS, 'm')} FROM ZWAMESSAGE m JOIN "
                    "(SELECT ZCHATSESSION cs, MAX(ZMESSAGEDATE) md FROM ZWAMESSAGE GROUP BY ZCHATSESSION) x "
                    "ON m.ZCHATSESSION = x.cs AND m.ZMESSAGEDATE = x.md"):
                r = dict(r)
                if r["ZCHATSESSION"] not in last or r["Z_PK"] > last[r["ZCHATSESSION"]]["Z_PK"]:
                    last[r["ZCHATSESSION"]] = r
            members = self._members(con)
            mcount = {}
            for m in members.values():
                if m["active"] is not False:
                    mcount[m["session"]] = mcount.get(m["session"], 0) + 1
            media_kind = self._media_kinds(con, [r["ZMEDIAITEM"] for r in last.values() if r.get("ZMEDIAITEM")])
            blocked = {r[0] for r in con.execute("SELECT ZJID FROM ZWABLACKLISTITEM")} \
                if self.has(con, "ZWABLACKLISTITEM") and "ZJID" in self.cols(con, "ZWABLACKLISTITEM") else set()
            out = []
            for s in sessions:
                jid = s.get("ZCONTACTJID")
                kind = chat_kind(jid)
                nm = self.name_for(jid, names) if kind != "group" else {
                    "name": s.get("ZPARTNERNAME") or jid, "source": "group subject"}
                lm = last.get(s["Z_PK"])
                item = {
                    "id": s["Z_PK"], "jid": jid, "kind": kind, "name": nm["name"], "name_source": nm["source"],
                    "number": fmt_number(jid) if kind == "individual" else None,
                    "archived": bool(s.get("ZARCHIVED")), "unread": s.get("ZUNREADCOUNT") or 0,
                    "removed": bool(s.get("ZREMOVED")), "hidden": bool(s.get("ZHIDDEN")), "blocked": jid in blocked,
                    "count": counts.get(s["Z_PK"], 0), "members": mcount.get(s["Z_PK"]),
                    "avatar": av.get(jid), "initials": initials(nm["name"]), "color": color_for(jid),
                    "last_ts": mac_to_unix(lm["ZMESSAGEDATE"]) if lm else mac_to_unix(s.get("ZLASTMESSAGEDATE")),
                }
                st = stats.get(s["Z_PK"])
                if st:
                    item.update({"n_media": st[1] or 0, "n_docs": st[2] or 0, "n_links": st[3] or 0,
                                 "n_deleted": st[4] or 0, "n_starred": st[5] or 0, "first_ts": mac_to_unix(st[6])})
                if lm:
                    item["last"] = self._preview(lm, names, members, media_kind.get(lm.get("ZMEDIAITEM")))
                out.append(item)
            orphan = self._orphan_chat(con, names, members)
            if orphan:
                out.append(orphan)
            out.sort(key=lambda c: c["last_ts"] or 0, reverse=True)
            return out
        finally:
            con.close()

    def chat_hits(self, q: str) -> dict:
        """Chats whose messages match these words: chat id -> {n, pk, snip} (newest hit first)."""
        out: dict = {}
        for h in self.search(q, limit=20000):
            c = out.setdefault(h["chat"], {"n": 0, "pk": h["pk"], "snip": h["snip"], "ts": h["ts"]})
            c["n"] += 1
        return out

    def _orphan_chat(self, con, names, members) -> dict | None:
        n = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {ORPHAN_WHERE}").fetchone()[0]
        if not n:
            return None
        lm = con.execute(f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS)} FROM ZWAMESSAGE WHERE {ORPHAN_WHERE} "
                         "ORDER BY ZMESSAGEDATE DESC, Z_PK DESC LIMIT 1").fetchone()
        lm = dict(lm)
        item = {"id": ORPHAN, "jid": None, "kind": "orphan", "name": "Messages without a chat",
                "name_source": "messages whose chat row is no longer in ZWACHATSESSION", "number": None,
                "archived": False, "unread": 0, "removed": True, "hidden": False, "count": n, "members": None,
                "avatar": None, "initials": "?", "color": "#8a8f98", "last_ts": mac_to_unix(lm["ZMESSAGEDATE"])}
        item["last"] = self._preview(lm, names, members, self._media_kinds(con, [lm["ZMEDIAITEM"]] if lm.get("ZMEDIAITEM") else []).get(lm.get("ZMEDIAITEM")))
        return item

    @staticmethod
    def _chat_where(chat_id: int):
        return (ORPHAN_WHERE, ()) if chat_id == ORPHAN else ("ZCHATSESSION = ?", (chat_id,))

    def _members(self, con) -> dict:
        return self._memo("members", lambda: self._read_members(con))

    def _read_members(self, con) -> dict:
        if not self.has(con, "ZWAGROUPMEMBER"):
            return {}
        c = self.cols(con, "ZWAGROUPMEMBER")
        get = lambda col: col if col in c else f"NULL AS {col}"  # noqa: E731
        out = {}
        for r in con.execute(f"SELECT Z_PK, {get('ZMEMBERJID')}, {get('ZCONTACTNAME')}, {get('ZCHATSESSION')}, "
                             f"{get('ZISADMIN')}, {get('ZISACTIVE')} FROM ZWAGROUPMEMBER"):
            out[r[0]] = {"jid": r[1], "contact_name": r[2], "session": r[3],
                         "admin": None if r[4] is None else bool(r[4]), "active": None if r[5] is None else bool(r[5])}
        return out

    def _media_kinds(self, con, pks: list) -> dict:
        pks = [p for p in pks if p]
        if not pks or not self.has(con, "ZWAMEDIAITEM"):
            return {}
        out = {}
        for r in con.execute(f"SELECT {self.sel(con, 'ZWAMEDIAITEM', MEDIA_COLS)} FROM ZWAMEDIAITEM "
                             f"WHERE Z_PK IN ({','.join('?' * len(pks))})", pks):
            out[r["Z_PK"]] = dict(r)
        return out

    def _sender(self, m: dict, names: dict, members: dict) -> dict:
        """Who sent a message: me, the chat partner, or a group member."""
        if m.get("ZISFROMME"):
            return {"jid": self._owner, "name": "You", "color": None}
        mem = members.get(m.get("ZGROUPMEMBER")) if m.get("ZGROUPMEMBER") else None
        jid = (mem or {}).get("jid") or m.get("ZFROMJID")
        nm = self.name_for(jid, names)
        if (not nm["source"] or nm["source"] == "number") and m.get("ZPUSHNAME"):
            nm = {"name": "~" + m["ZPUSHNAME"], "source": "push name (set by the account owner)"}
        return {"jid": jid, "name": nm["name"], "name_source": nm["source"], "number": fmt_number(jid),
                "color": color_for(jid)}

    def _preview(self, m: dict, names: dict, members: dict, media: dict | None) -> dict:
        kind = TYPES.get(m.get("ZMESSAGETYPE"), "other")
        text = m.get("ZTEXT")
        if kind == "deleted":
            text = "You deleted this message" if m.get("ZISFROMME") else "This message was deleted"
        elif kind == "document":
            text = (media or {}).get("ZTITLE") or text or "Document"
        elif kind == "audio":
            text = _audio_label(media, m)
        elif kind == "contact":
            text = (media or {}).get("ZVCARDNAME") or "Contact card"
        elif kind == "location":
            text = (media or {}).get("ZTITLE") or "Location"
        elif kind in ("image", "video", "gif", "sticker"):
            text = (media or {}).get("ZTITLE") or text or TYPE_LABEL[kind]
        elif kind == "event":
            text = text or "Group event"
        elif kind in TYPE_LABEL and kind not in ("text", "link"):
            text = text or TYPE_LABEL[kind]
        elif kind == "other":
            text = text or f"Message type {m.get('ZMESSAGETYPE')}"
        snd = self._sender(m, names, members)
        return {"kind": kind, "text": text, "from_me": bool(m.get("ZISFROMME")),
                "tick": tick_level(m), "sender": snd["name"] if chat_kind(m.get("ZFROMJID")) == "group" or m.get("ZGROUPMEMBER") else None}

    # ------------------------------------------------------------ messages
    def _timeline_filter(self, con, chat_id: int, filt: dict | None) -> tuple[str, list]:
        """Extra WHERE terms for a filtered chat timeline (WAInsight's date / sender / missing-media filters):
        since, until (Unix seconds), sender (JID), kind (a TYPES kind, 'media' or 'view_once'),
        media ('missing': media not in the backup; 'server': not in the backup but with a link and key)."""
        if not filt:
            return "", []
        conds, args = [], []
        if filt.get("since") not in (None, ""):
            conds.append("ZMESSAGEDATE >= ?"); args.append(float(filt["since"]) - MAC_EPOCH)
        if filt.get("until") not in (None, ""):
            conds.append("ZMESSAGEDATE < ?"); args.append(float(filt["until"]) - MAC_EPOCH)
        if filt.get("sender"):
            c, w = self._sender_cond(con, filt["sender"])
            conds.append(c); args += list(w)
        k = filt.get("kind")
        if k:
            codes = sorted(MEDIA_TYPES) if k == "media" else sorted(VIEW_ONCE) if k == "view_once" else \
                [c for c, v in TYPES.items() if v == k]
            conds.append(f"ZMESSAGETYPE IN ({','.join(str(int(c)) for c in codes) or 'NULL'})")
        if filt.get("media") in ("missing", "server"):
            from .wa_recover import _media_rows
            want = ("downloadable", "expired") if filt["media"] == "server" else ("downloadable", "expired", "no_key", "no_url")
            pks = sorted({x["msg"] for x in _media_rows(self, chat_id) if x["msg"] and x["state"] in want})
            conds.append(f"Z_PK IN ({','.join(str(int(p)) for p in pks) or 'NULL'})")
        return "".join(" AND " + c for c in conds), args

    def messages(self, chat_id: int, before: str | None = None, after: str | None = None,
                 around: int | None = None, limit: int = 80, filt: dict | None = None) -> dict:
        con = self.db()
        try:
            cols = self.sel(con, "ZWAMESSAGE", MSG_COLS)
            cond, w = self._chat_where(chat_id)
            fc, fa = self._timeline_filter(con, chat_id, filt)
            cond, w = cond + fc, tuple(w) + tuple(fa)
            base = f"SELECT {cols} FROM ZWAMESSAGE WHERE {cond}"
            rows: list = []

            def older(d, pk, n):
                return [dict(r) for r in con.execute(
                    base + " AND (ZMESSAGEDATE, Z_PK) < (?, ?) "  # one index range, no sort
                           "ORDER BY ZMESSAGEDATE DESC, Z_PK DESC LIMIT ?", (*w, d, pk, n))][::-1]

            def newer(d, pk, n):
                return [dict(r) for r in con.execute(
                    base + " AND (ZMESSAGEDATE, Z_PK) > (?, ?) "
                           "ORDER BY ZMESSAGEDATE ASC, Z_PK ASC LIMIT ?", (*w, d, pk, n))]
            if around:
                anchor = con.execute(base + " AND Z_PK = ?", (*w, around)).fetchone()
                if anchor:
                    a = dict(anchor)
                    rows = older(a["ZMESSAGEDATE"], a["Z_PK"], limit // 2) + [a] + newer(a["ZMESSAGEDATE"], a["Z_PK"], limit // 2)
            elif before:
                d, pk = _cursor(before)
                rows = older(d, pk, limit)
            elif after:
                d, pk = _cursor(after)
                rows = newer(d, pk, limit)
            if not rows and not (before or after):
                rows = [dict(r) for r in con.execute(base + " ORDER BY ZMESSAGEDATE DESC, Z_PK DESC LIMIT ?",
                                                     (*w, limit))][::-1]
            items = self._decorate(con, rows)
            more_before = more_after = False
            if rows:
                f, l = rows[0], rows[-1]
                more_before = bool(older(f["ZMESSAGEDATE"], f["Z_PK"], 1))
                more_after = bool(newer(l["ZMESSAGEDATE"], l["Z_PK"], 1))
            # where this page sits in the (filtered) chat, for the "date · n / N" pill
            total = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {cond}", w).fetchone()[0]
            index = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {cond} AND (ZMESSAGEDATE < ? OR "
                                f"(ZMESSAGEDATE = ? AND Z_PK < ?))", (*w, rows[0]["ZMESSAGEDATE"], rows[0]["ZMESSAGEDATE"],
                                                                     rows[0]["Z_PK"])).fetchone()[0] if rows else 0
            return {"items": items, "more_before": more_before, "more_after": more_after, "index": index, "total": total,
                    "before": _mk_cursor(rows[0]) if rows else None, "after": _mk_cursor(rows[-1]) if rows else None}
        finally:
            con.close()

    def bulk_context(self) -> dict:
        """Lookups shared by every chat in a bulk job (export), computed once instead of per chat."""
        con = self.db()
        try:
            self.owner(con)
            return {"names": self._names(con), "members": self._members(con), "marks": self._marks()}
        finally:
            con.close()

    def _marks(self) -> set:
        con = self.case.connect()
        try:
            return {r[0] for r in con.execute("SELECT ref FROM bookmarks WHERE kind='message'")}
        finally:
            con.close()

    def _decorate(self, con, rows: list, ctx: dict | None = None) -> list[dict]:
        if not rows:
            return []
        names = ctx["names"] if ctx else self._names(con)
        members = ctx["members"] if ctx else self._members(con)
        self.owner(con)
        pks = [r["Z_PK"] for r in rows]
        media = {}
        if self.has(con, "ZWAMEDIAITEM"):
            mi = self.cols(con, "ZWAMEDIAITEM")
            ids = [r["ZMEDIAITEM"] for r in rows if r.get("ZMEDIAITEM")]
            q = f"SELECT {self.sel(con, 'ZWAMEDIAITEM', MEDIA_COLS)} FROM ZWAMEDIAITEM WHERE "
            found = []
            if ids:  # by primary key: instant
                found += con.execute(q + f"Z_PK IN ({','.join('?' * len(ids))})", ids).fetchall()
            rest = [r["Z_PK"] for r in rows if not r.get("ZMEDIAITEM") and r.get("ZMESSAGETYPE") not in (6, 14)]
            if "ZMESSAGE" in mi and rest:  # older layouts link media to the message from the other side
                found += con.execute(q + f"ZMESSAGE IN ({','.join('?' * len(rest))})", rest).fetchall()
            for r in found:
                r = dict(r)
                media[r["Z_PK"]] = r
                if r.get("ZMESSAGE"):
                    media.setdefault(("msg", r["ZMESSAGE"]), r)
        links = {}
        if self.has(con, "ZWAMESSAGEDATAITEM"):
            dc = self.cols(con, "ZWAMESSAGEDATAITEM")
            get = lambda c: c if c in dc else f"NULL AS {c}"  # noqa: E731
            for r in con.execute(f"SELECT ZMESSAGE, {get('ZTITLE')}, {get('ZSUMMARY')}, {get('ZCONTENT1')}, "
                                 f"{get('ZMATCHEDTEXT')} FROM ZWAMESSAGEDATAITEM WHERE ZMESSAGE IN "
                                 f"({','.join('?' * len(pks))})", pks):
                links.setdefault(r[0], {"title": r[1], "summary": r[2], "url": r[3] or r[4]})
        case_ids, marks = self._case_refs(pks, ctx["marks"] if ctx else None)
        metas = {}
        for r in rows:
            md = media.get(r.get("ZMEDIAITEM")) or media.get(("msg", r["Z_PK"]))
            if md and md.get("ZMETADATA"):
                metas[r["Z_PK"]] = message_metadata(md["ZMETADATA"])
        quoted = self._quoted(con, [m["quoted_id"] for m in metas.values() if m.get("quoted_id")], names, members)
        reacts = self._reactions(con, rows)
        replies = self._reply_counts(con, rows) if not ctx else {}
        out = []
        for r in rows:
            md = media.get(r.get("ZMEDIAITEM")) or media.get(("msg", r["Z_PK"]))
            it = self._item(r, md, links.get(r["Z_PK"]), names, members, case_ids, marks)
            meta = metas.get(r["Z_PK"])
            if meta:
                if meta.get("quoted_id"):
                    q = quoted.get(meta["quoted_id"]) or quoted.get(meta["quoted_id"][:17])
                    it["quote"] = q or {"id": meta["quoted_id"], "missing": True}
                if meta.get("forward_score") is not None:
                    it["forward_score"] = meta["forward_score"]
                if meta.get("forwarder"):
                    it["forwarder"] = meta["forwarder"]
            if reacts.get(r["Z_PK"]):
                it["reactions"] = reacts[r["Z_PK"]]
            if replies.get(r.get("ZSTANZAID")):
                it["replies"] = replies[r["ZSTANZAID"]]
            out.append(it)
        return out

    def _quoted(self, con, ids: list, names: dict, members: dict) -> dict:
        """Messages named by quote IDs, keyed by the ID (and by its first 17 characters, which is how
        WhatsApp-Chat-Exporter matches them)."""
        ids = list(dict.fromkeys(i for i in ids if i))
        if not ids:
            return {}
        out = {}
        cols = self.sel(con, "ZWAMESSAGE", ["Z_PK", "ZCHATSESSION", "ZSTANZAID", "ZTEXT", "ZMESSAGETYPE", "ZISFROMME",
                                            "ZFROMJID", "ZGROUPMEMBER", "ZPUSHNAME", "ZMEDIAITEM", "ZMESSAGEDATE"])
        found = []
        for i in range(0, len(ids), 900):
            part = ids[i:i + 900]
            found += con.execute(f"SELECT {cols} FROM ZWAMESSAGE WHERE ZSTANZAID IN ({','.join('?' * len(part))})",
                                 part).fetchall()
        missing = [i[:17] for i in ids if len(i) >= 17 and i not in {r["ZSTANZAID"] for r in found}]
        for i in range(0, len(missing), 900):
            part = missing[i:i + 900]
            found += con.execute(f"SELECT {cols} FROM ZWAMESSAGE WHERE substr(ZSTANZAID, 1, 17) IN "
                                 f"({','.join('?' * len(part))})", part).fetchall()
        mk = self._media_kinds(con, [r["ZMEDIAITEM"] for r in found if r["ZMEDIAITEM"]])
        for r in found:
            r = dict(r)
            snd = self._sender(r, names, members)
            pv = self._preview(r, names, members, mk.get(r.get("ZMEDIAITEM")))
            q = {"id": r["ZSTANZAID"], "pk": r["Z_PK"], "chat": r["ZCHATSESSION"], "kind": pv["kind"], "text": pv["text"],
                 "from_me": bool(r["ZISFROMME"]), "sender": snd["name"], "color": snd.get("color"),
                 "ts": mac_to_unix(r["ZMESSAGEDATE"])}
            out.setdefault(r["ZSTANZAID"], q)
            out.setdefault((r["ZSTANZAID"] or "")[:17], q)
        return out

    def _reactions(self, con, rows: list) -> dict:
        info = [r.get("ZMESSAGEINFO") for r in rows if r.get("ZMESSAGEINFO")]
        if not info or "ZRECEIPTINFO" not in self.cols(con, "ZWAMESSAGEINFO"):
            return {}
        blobs = {}
        for i in range(0, len(info), 900):
            part = info[i:i + 900]
            for pk, blob in con.execute(f"SELECT Z_PK, ZRECEIPTINFO FROM ZWAMESSAGEINFO WHERE Z_PK IN "
                                        f"({','.join('?' * len(part))}) AND ZRECEIPTINFO IS NOT NULL", part):
                blobs[pk] = blob
        out = {}
        for r in rows:
            b = blobs.get(r.get("ZMESSAGEINFO"))
            if b:
                rx = reactions(b)
                if rx:
                    out[r["Z_PK"]] = rx
        return out

    def _reply_counts(self, con, rows: list) -> dict:
        """How many messages quote each of these messages (by stanza ID, ZWAMEDIAITEM.ZMETADATA field 5)."""
        ids = {r.get("ZSTANZAID") for r in rows if r.get("ZSTANZAID")}
        if not ids:
            return {}
        idx = self.quote_index(con)
        return {i: len(idx[i]) for i in ids if idx.get(i)}

    def quote_index(self, con) -> dict:
        """stanza ID -> Z_PKs of the messages quoting it. Built once per database copy."""
        key = (str(self.path), self.path.stat().st_mtime_ns if self.path else 0)
        if getattr(self, "_qidx", None) and self._qidx[0] == key:
            return self._qidx[1]
        idx: dict = {}
        mc = self.cols(con, "ZWAMEDIAITEM")
        if "ZMETADATA" in mc:
            on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
            stanzas = {}
            for pk, blob in con.execute(f"SELECT m.Z_PK, mi.ZMETADATA FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on} "
                                        "WHERE mi.ZMETADATA IS NOT NULL"):
                qid = message_metadata(blob).get("quoted_id")
                if qid:
                    stanzas.setdefault(qid, []).append(pk)
            if stanzas:
                full = {r[0] for r in con.execute("SELECT ZSTANZAID FROM ZWAMESSAGE WHERE ZSTANZAID IS NOT NULL")}
                by17 = {}
                if any(q not in full for q in stanzas):  # only needed for quotes that do not name a stanza ID exactly
                    for s in full:
                        by17.setdefault(s[:17], s)
                for qid, pks in stanzas.items():
                    target = qid if qid in full else by17.get(qid[:17])
                    if target:
                        idx.setdefault(target, []).extend(pks)
        self._qidx = (key, idx)
        return idx

    def replies(self, pk: int) -> dict:
        """The message a reply quotes and every message that quotes this one."""
        con = self.db()
        try:
            row = con.execute(f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS)} FROM ZWAMESSAGE "
                              "WHERE Z_PK = ?", (pk,)).fetchone()
            if not row:
                raise KeyError(pk)
            row = dict(row)
            pks = self.quote_index(con).get(row.get("ZSTANZAID")) or []
            rows = []
            for i in range(0, len(pks), 900):
                part = pks[i:i + 900]
                rows += [dict(r) for r in con.execute(
                    f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS)} FROM ZWAMESSAGE WHERE Z_PK IN "
                    f"({','.join('?' * len(part))})", part)]
            rows.sort(key=lambda r: (r["ZMESSAGEDATE"] or 0, r["Z_PK"]))
            chats = {c["id"]: c for c in self._chat_names(con)}
            items = self._decorate(con, rows)
            for it, r in zip(items, rows):
                c = chats.get(r["ZCHATSESSION"]) or {"id": ORPHAN, "name": "Messages without a chat"}
                it["chat"], it["chat_name"] = c["id"], c["name"]
            this = self._decorate(con, [row])[0]
            return {"message": this, "replies": items}
        finally:
            con.close()

    def _case_refs(self, pks, marks=None):
        """case.db message ids for bookmarks and global search, keyed by ZWAMESSAGE.Z_PK."""
        con = self.case.connect()
        try:
            ids = {r[0]: r[1] for r in con.execute(
                f"SELECT src_rowid, id FROM messages WHERE src_table='ZWAMESSAGE' AND src_rowid IN "
                f"({','.join('?' * len(pks))}) AND app=?", list(pks) + [self.app])}
            if marks is None:
                marks = {r[0] for r in con.execute("SELECT ref FROM bookmarks WHERE kind='message'")}
        finally:
            con.close()
        return ids, marks

    def _item(self, r, md, link, names, members, case_ids, marks) -> dict:
        kind = TYPES.get(r.get("ZMESSAGETYPE"), "other")
        snd = self._sender(r, names, members)
        item = {
            "pk": r["Z_PK"], "ts": mac_to_unix(r.get("ZMESSAGEDATE")), "sent_ts": mac_to_unix(r.get("ZSENTDATE")),
            "from_me": bool(r.get("ZISFROMME")), "type": r.get("ZMESSAGETYPE"), "kind": kind, "text": r.get("ZTEXT"),
            "status": r.get("ZMESSAGESTATUS"), "status_label": STATUS.get(r.get("ZMESSAGESTATUS")),
            "tick": tick_level(r), "starred": bool(r.get("ZSTARRED")), "stanza": r.get("ZSTANZAID"),
            "sender": snd, "event": r.get("ZGROUPEVENTTYPE"),
            "delivered": r.get("ZCHILDMESSAGESDELIVEREDCOUNT"), "read": r.get("ZCHILDMESSAGESREADCOUNT"),
            "played": r.get("ZCHILDMESSAGESPLAYEDCOUNT"),
            "msg_id": case_ids.get(r["Z_PK"]), "cursor": _mk_cursor(r),
        }
        if kind not in SYSTEM_KINDS:
            pf = platform_of(r.get("ZSTANZAID"))
            if pf:
                item["platform"] = pf
        item["bookmarked"] = item["msg_id"] in marks if item["msg_id"] else False
        code = r.get("ZMESSAGETYPE")
        if code in VIEW_ONCE:
            item["view_once"] = True
        if code in VIDEO_NOTE:
            item["video_note"] = True
        if kind in SYSTEM_KINDS or kind in ("call", "poll", "album", "scheduled_event", "status_mention"):
            item["type_label"] = TYPE_LABEL.get(kind)
            if code not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 14, 15):
                item["type_source"] = TYPE_SOURCE
        if kind == "event" and chat_kind(r.get("ZFROMJID")) == "group" or (kind == "event" and r.get("ZGROUPMEMBER")):
            t = r.get("ZTEXT")
            # WhatsApp-Chat-Exporter (ios_handler.py): a type 6 row in a group whose ZTEXT is not a number is a
            # subject change, ZTEXT being the new subject.
            if t and not str(t).strip().lstrip("-").isdigit():
                item["event_text"] = f"Group subject changed to “{t}”"
        if md:
            item["media"] = self._media_info(md, kind, r)
        if link:
            item["link"] = link
        return item

    def recovered(self) -> dict:
        """Media retrieved from WhatsApp's servers for this case (media Z_PK -> record), cached by file time."""
        p = self.case.folder / "recovered" / "whatsapp" / "index.json"
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            return {}
        if getattr(self, "_rec", None) is None or self._rec[0] != mt:
            from .wa_recover import recovered_index
            self._rec = (mt, recovered_index(self.case))
        return self._rec[1]

    def attempts(self) -> dict:
        """Last attempt to retrieve each media item from WhatsApp's server (media Z_PK -> record), cached by file time."""
        p = self.case.folder / "recovered" / "whatsapp" / "attempts.json"
        try:
            mt = p.stat().st_mtime_ns
        except OSError:
            return {}
        if getattr(self, "_tries", None) is None or self._tries[0] != mt:
            from .wa_recover import attempts_index
            self._tries = (mt, attempts_index(self.case))
        return self._tries[1]

    def _media_info(self, md: dict, kind: str, msg: dict | None = None, recovered=None, attempts=None) -> dict:
        # recovered / attempts: the two indexes, when the caller already read them (media() does, once for every row)
        full = self.resolve_file(md.get("ZMEDIALOCALPATH"))
        thumb = self.resolve_file(md.get("ZXMPPTHUMBPATH")) or self.resolve_file(md.get("ZTHUMBNAILLOCALPATH"))
        state = "in_backup" if full else ("thumb_only" if thumb else ("none" if not md.get("ZMEDIALOCALPATH") else "missing"))
        rec = None if full else (self.recovered() if recovered is None else recovered).get(md["Z_PK"])
        server = expires = last = None
        if rec:
            state = "recovered"
            rec = {"url": f"/api/raw/wa-recovered/{md['Z_PK']}", "sha256": rec.get("sha256"), "bytes": rec.get("bytes"),
                   "time": rec.get("time"), "source_url": rec.get("url"), "key_match": rec.get("key_match"),
                   "simulated": rec.get("simulated")}
        elif not full:
            # what WhatsApp's server could still give (wa_recover.server_state: link + key + oe= expiry)
            from .wa_recover import media_key, server_state
            server, expires = server_state(md.get("ZMEDIAURL"), media_key(md.get("ZMEDIAKEY")))
            last = (self.attempts() if attempts is None else attempts).get(md["Z_PK"])
        return {"rec": rec, "server": server, "expires": expires, "last_try": last,
            "pk": md["Z_PK"], "file_id": full and full["file_id"], "thumb_id": thumb and thumb["file_id"],
            "state": state, "size": md.get("ZFILESIZE") or (full and full["size"]),
            "duration": md.get("ZMOVIEDURATION"), "title": md.get("ZTITLE"),
            "name": (md.get("ZMEDIALOCALPATH") or "").rsplit("/", 1)[-1] or None,
            "path": md.get("ZMEDIALOCALPATH"), "url": md.get("ZMEDIAURL"),
            "lat": md.get("ZLATITUDE"), "lon": md.get("ZLONGITUDE"),
            "vcard_name": md.get("ZVCARDNAME"), "vcard": md.get("ZVCARDSTRING"),
            "voice": kind == "audio" and (md.get("ZMEDIALOCALPATH") or "").lower().endswith(".opus"),
        }

    # ------------------------------------------------------------ forensic info
    def message_raw(self, pk: int) -> dict:
        con = self.db()
        try:
            row = con.execute("SELECT * FROM ZWAMESSAGE WHERE Z_PK=?", (pk,)).fetchone()
            if not row:
                raise KeyError(pk)
            names = self._names(con)
            members = self._members(con)
            msg = dict(row)
            tables = [{"table": "ZWAMESSAGE", "pk": pk, "fields": self._fields(msg, names)}]

            def add(table, where, args):
                if not self.has(con, table):
                    return []
                rows = [dict(r) for r in con.execute(f"SELECT * FROM {table} WHERE {where}", args)]
                for r in rows:
                    tables.append({"table": table, "pk": r.get("Z_PK"), "fields": self._fields(r, names)})
                return rows
            media = []
            mc = self.cols(con, "ZWAMEDIAITEM")
            if msg.get("ZMEDIAITEM"):
                media = add("ZWAMEDIAITEM", "Z_PK = ?", (msg["ZMEDIAITEM"],))
            elif "ZMESSAGE" in mc:
                media = add("ZWAMEDIAITEM", "ZMESSAGE = ?", (pk,))
            add("ZWAMESSAGEDATAITEM", "ZMESSAGE = ?", (pk,))
            if msg.get("ZMESSAGEINFO"):
                add("ZWAMESSAGEINFO", "Z_PK = ?", (msg["ZMESSAGEINFO"],))
            if msg.get("ZGROUPMEMBER"):
                add("ZWAGROUPMEMBER", "Z_PK = ?", (msg["ZGROUPMEMBER"],))
            add("ZWACHATSESSION", "Z_PK = ?", (msg.get("ZCHATSESSION"),))
            files = []
            for md in media:
                for role, col in (("media", "ZMEDIALOCALPATH"), ("thumbnail", "ZXMPPTHUMBPATH"),
                                  ("thumbnail", "ZTHUMBNAILLOCALPATH")):
                    if md.get(col):
                        hit = self.resolve_file(md[col])
                        files.append({"role": role, "column": col, "stored_path": md[col],
                                      "backup_path": hit and hit["path"], "file_id": hit and hit["file_id"],
                                      "size": hit and hit["size"], "in_backup": bool(hit)})
            kind = TYPES.get(msg.get("ZMESSAGETYPE"), "other")
            self.owner(con)
            snd = self._sender(msg, names, members)
            case_ids, _ = self._case_refs([pk])
            decoded = []
            for md in media:
                if md.get("ZMETADATA"):
                    meta = message_metadata(md["ZMETADATA"])
                    decoded.append({"table": "ZWAMEDIAITEM", "column": "ZMETADATA", "pk": md.get("Z_PK"),
                                    "fields": meta["fields"],
                                    "notes": [x for x in (
                                        meta.get("quoted_id") and f"Field 5 = {meta['quoted_id']}: the stanza ID of the quoted message (WhatsApp-Chat-Exporter ios_handler.py)",
                                        meta.get("forward_score") is not None and f"Field 17 = {meta['forward_score']}: observed by iLEAPP as a forward count; no vendor source",
                                        meta.get("forwarder") and f"Field 21 = {meta['forwarder']}: observed by iLEAPP as a forwarder ID; no vendor source") if x]})
            for t in tables:
                if t["table"] == "ZWAMESSAGEINFO":
                    raw = con.execute("SELECT ZRECEIPTINFO FROM ZWAMESSAGEINFO WHERE Z_PK = ?", (t["pk"],)).fetchone() \
                        if "ZRECEIPTINFO" in self.cols(con, "ZWAMESSAGEINFO") else None
                    if raw and raw[0]:
                        rx = reactions(raw[0])
                        decoded.append({"table": "ZWAMESSAGEINFO", "column": "ZRECEIPTINFO", "pk": t["pk"],
                                        "fields": pb_decode(raw[0]),
                                        "notes": [f"Reaction {x['emoji']} (field {x['shape']})" + (f" by {x['jid']}" if x.get('jid') else "")
                                                  + (f" at {iso(x['ts'])}" if x.get('ts') else "") + (f" × {x['count']}" if x.get('count') else "")
                                                  for x in rx] + ["Field 7 read as reactions per iLEAPP whatsAppExtended.py; whose JID shape 7.1 holds is not established."]})
            quote = None
            qid = next((message_metadata(md["ZMETADATA"]).get("quoted_id") for md in media if md.get("ZMETADATA")), None)
            if qid:
                found = self._quoted(con, [qid], names, members)
                quote = found.get(qid) or found.get(qid[:17]) or {"id": qid, "missing": True}
            flags = msg.get("ZFLAGS")
            return {
                "decoded": decoded, "quote": quote,
                "flags_bits": [b for b in range(32) if isinstance(flags, int) and flags >> b & 1],
                "type_label": TYPE_LABEL.get(kind), "type_source": TYPE_SOURCE if msg.get("ZMESSAGETYPE") not in (0, 1, 2, 3, 4, 5, 6, 7, 8, 11, 14, 15) else None,
                "pk": pk, "kind": kind, "type_code": msg.get("ZMESSAGETYPE"),
                "status_code": msg.get("ZMESSAGESTATUS"), "status_label": STATUS.get(msg.get("ZMESSAGESTATUS")),
                "sender": snd, "tables": tables, "files": files, "msg_id": case_ids.get(pk),
                "media_key": [f for md in media for f in media_key_fields(md.get("ZMEDIAKEY"))],
                "source": {"database": self.src["path"], "domain": self.src["domain"], "file_id": self.src["file_id"],
                           "working_sha256": self.src["working_sha256"], "table": "ZWAMESSAGE", "row": pk},
            }
        finally:
            con.close()

    def _fields(self, row: dict, names: dict) -> list[dict]:
        out = []
        for k, v in row.items():
            f = {"column": k, "value": _plain(v)}
            if k in DATE_COLS and isinstance(v, (int, float)) and v:
                f["decoded"] = iso(mac_to_unix(v))
            elif isinstance(v, str) and v.endswith(("@s.whatsapp.net", "@g.us", "@lid")):
                f["decoded"] = self.name_for(v, names)["name"]
            elif k == "ZMESSAGETYPE":
                f["decoded"] = TYPES.get(v, "unknown type")
            elif k == "ZMESSAGESTATUS" and v in STATUS:
                f["decoded"] = STATUS[v] + " (commonly published meaning)"
            out.append(f)
        return out

    # ------------------------------------------------------------ media dashboard
    def media(self, kind: str | None = None, state: str | None = None, chat: int | None = None,
              offset: int = 0, limit: int = 120, sort: str = "new", direction: str | None = None,
              sender: str | None = None, since: float | None = None, until: float | None = None,
              min_size: int | None = None, max_size: int | None = None) -> dict:
        """Media of every chat (or one), filtered like WAInsight's gallery: kind, where the file is (state: in_backup,
        recovered, thumb_only, missing, none; or what the server can give: downloadable, expired, no_key, no_url),
        sender JID, time range (Unix seconds), size range (bytes), direction. Chip counts follow the other filters."""
        con = self.db()
        try:
            if not self.has(con, "ZWAMEDIAITEM"):
                return {"items": [], "total": 0, "by_kind": {}, "by_state": {}, "by_server": {}, "senders": []}
            lo = float(since) - MAC_EPOCH if since not in (None, "") else None
            hi = float(until) - MAC_EPOCH if until not in (None, "") else None
            out = 1 if direction == "out" else 0 if direction == "in" else None
            items, by_kind, by_state, by_server, senders = [], {}, {}, {}, {}
            for b in self._media_base(con):
                if chat and b["chat"] != chat or out is not None and b["from_me"] != out:
                    continue
                d = b["date"]
                if lo is not None and (d is None or d < lo) or hi is not None and (d is None or d >= hi):
                    continue
                sz, k, info, jid = b["size"], b["kind"], b["info"], b["jid"]
                if min_size is not None and (sz or 0) < min_size or max_size is not None and (sz is None or sz > max_size):
                    continue
                st_ok = not (state and state not in (info["state"], info["server"]))
                # sender counts follow every filter but the sender; the other chips follow every filter but their own
                if not (kind and k != kind) and st_ok:
                    sn = senders.setdefault(jid or "", {"jid": jid, "n": 0})
                    sn["n"] += 1
                if sender and jid != sender:
                    continue
                if st_ok:
                    by_kind[k] = by_kind.get(k, 0) + 1
                if not (kind and k != kind):
                    by_state[info["state"]] = by_state.get(info["state"], 0) + 1
                    if info["server"]:
                        by_server[info["server"]] = by_server.get(info["server"], 0) + 1
                if kind and k != kind or not st_ok:
                    continue
                items.append(b)
            if sort == "old":
                items.reverse()
            elif sort in ("large", "small"):
                items.sort(key=lambda x: x["info"].get("size") or 0, reverse=sort == "large")
            names, owner = self._names(con), self.owner(con)
            page = []
            for b in items[offset:offset + limit]:
                page.append({**b["info"], "kind": b["kind"], "msg": b["msg"], "chat": b["chat"], "chat_name": b["chat_name"],
                             "ts": mac_to_unix(b["date"]), "from_me": bool(b["from_me"]), "sender_jid": b["jid"],
                             "view_once": b["type"] in VIEW_ONCE,
                             "sender": "You" if b["from_me"] else self.name_for(b["jid"], names)["name"]})
            sl = []
            for sn in senders.values():
                sl.append({"jid": sn["jid"], "n": sn["n"], "name": "You (this phone)" if sn["jid"] == owner and owner
                           else self.name_for(sn["jid"], names)["name"] if sn["jid"] else "Unknown sender"})
            sl.sort(key=lambda x: -x["n"])
            return {"items": page, "total": len(items), "offset": offset,
                    "by_kind": by_kind, "by_state": by_state, "by_server": by_server, "senders": sl}
        finally:
            con.close()

    def _media_base(self, con) -> list:
        """Every media row joined with its message, sender and file state, newest first. Built once per copy of the
        chat database and again when the retrieval indexes change, or after a minute (server links expire); the
        gallery then filters and sorts these rows in memory instead of re-joining every media row per request."""
        folder = self.case.folder / "recovered" / "whatsapp"
        key = []
        for n in ("index.json", "attempts.json"):
            try:
                key.append((folder / n).stat().st_mtime_ns)
            except OSError:
                key.append(None)
        key.append(int(time.time() // 60))
        slot = self._memo("media_base", dict)
        if slot.get("key") == key:
            return slot["rows"]
        mc = self.cols(con, "ZWAMEDIAITEM")
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        chats = {c["id"]: c for c in self._chat_names(con)}
        members, owner = self._members(con), self.owner(con)
        recs, tries = self.recovered(), self.attempts()
        rows = []
        for r in con.execute(
                f"SELECT {self.sel(con, 'ZWAMEDIAITEM', MEDIA_COLS, 'mi')}, m.Z_PK AS msg, m.ZCHATSESSION AS chat, "
                f"m.ZMESSAGEDATE AS date, m.ZISFROMME AS from_me, m.ZMESSAGETYPE AS type, m.ZFROMJID AS from_jid, "
                f"m.ZGROUPMEMBER AS member FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on} "
                f"WHERE m.ZMESSAGETYPE IN {MEDIA_TYPES} ORDER BY m.ZMESSAGEDATE DESC"):
            r = dict(r)
            k = TYPES.get(r["type"], "other")
            rows.append({"info": self._media_info(r, k, recovered=recs, attempts=tries), "kind": k, "msg": r["msg"],
                         "chat": r["chat"], "chat_name": (chats.get(r["chat"]) or {}).get("name"), "date": r["date"],
                         "from_me": r["from_me"], "type": r["type"], "size": r.get("ZFILESIZE"),
                         "jid": owner if r["from_me"] else ((members.get(r["member"]) or {}).get("jid") or r["from_jid"])})
        slot["key"], slot["rows"] = key, rows
        return rows

    def _chat_names(self, con) -> list[dict]:
        return [dict(c) for c in self._memo("chat_names", lambda: self._read_chat_names(con))]

    def _read_chat_names(self, con) -> list[dict]:
        names = self._names(con)
        out = []
        for r in con.execute("SELECT Z_PK, ZCONTACTJID, " + ("ZPARTNERNAME" if "ZPARTNERNAME" in self.cols(con, "ZWACHATSESSION") else "NULL")
                             + " FROM ZWACHATSESSION"):
            jid = r[1]
            name = r[2] if chat_kind(jid) == "group" and r[2] else self.name_for(jid, names)["name"]
            out.append({"id": r[0], "jid": jid, "name": name, "kind": chat_kind(jid)})
        return out

    def propagation(self, media_pk: int, backup=None) -> dict:
        """Where else the same file appears: equal size and type first, then SHA-256 when the files are in the backup."""
        con = self.db()
        try:
            mc = self.cols(con, "ZWAMEDIAITEM")
            on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
            q = (f"SELECT {self.sel(con, 'ZWAMEDIAITEM', MEDIA_COLS, 'mi')}, m.Z_PK AS msg, m.ZCHATSESSION AS chat, "
                 f"m.ZMESSAGEDATE AS date, m.ZISFROMME AS from_me, m.ZMESSAGETYPE AS type, m.ZGROUPMEMBER, m.ZFROMJID, "
                 f"m.ZPUSHNAME FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on}")
            src = con.execute(q + " WHERE mi.Z_PK = ?", (media_pk,)).fetchone()
            if not src:
                raise KeyError(media_pk)
            src = dict(src)
            size = src.get("ZFILESIZE")
            if not size:
                hit = self.resolve_file(src.get("ZMEDIALOCALPATH"))
                size = hit and hit["size"]
            chats = {c["id"]: c for c in self._chat_names(con)}
            names, members = self._names(con), self._members(con)
            self.owner(con)
            cands = [dict(r) for r in con.execute(q + " WHERE mi.ZFILESIZE = ? AND mi.Z_PK != ? AND m.ZMESSAGETYPE = ? "
                                                      "ORDER BY m.ZMESSAGEDATE", (size, media_pk, src["type"]))] if size else []
            hashes = {}

            def sha(path):
                hit = self.resolve_file(path)
                if not hit or backup is None:
                    return None
                if hit["file_id"] not in hashes:
                    bf = backup.by_id(hit["file_id"])
                    p = backup.extract(bf)
                    h = hashlib.sha256()
                    with open(p, "rb") as f:
                        for chunk in iter(lambda: f.read(1 << 20), b""):
                            h.update(chunk)
                    hashes[hit["file_id"]] = h.hexdigest()
                return hashes[hit["file_id"]]
            src_hash = sha(src.get("ZMEDIALOCALPATH"))
            found = []
            for r in cands:
                h = sha(r.get("ZMEDIALOCALPATH"))
                if src_hash and h:
                    verdict = "identical" if h == src_hash else "different"
                else:
                    verdict = "same size"
                if verdict == "different":
                    continue
                snd = self._sender(r, names, members)
                found.append({"msg": r["msg"], "chat": r["chat"], "chat_name": chats.get(r["chat"], {}).get("name"),
                              "ts": mac_to_unix(r["date"]), "from_me": bool(r["from_me"]), "sender": snd["name"],
                              "verdict": verdict, "sha256": h})
            return {"source": {"msg": src["msg"], "chat": src["chat"], "chat_name": chats.get(src["chat"], {}).get("name"),
                               "ts": mac_to_unix(src["date"]), "size": size, "sha256": src_hash},
                    "matches": found, "hashed": backup is not None,
                    "note": None if backup is not None else "The backup is not open, so matches are by size only."}
        finally:
            con.close()

    # ------------------------------------------------------------ calendar
    def calendar(self, chat_id: int | None = None, tz_minutes: int = 0) -> dict:
        """Messages per day (in the viewer's time zone), for one chat or all of them."""
        con = self.db()
        try:
            cond, w = self._chat_where(chat_id) if chat_id is not None else ("1=1", ())
            off = MAC_EPOCH + int(tz_minutes) * 60
            rows = con.execute(f"SELECT date(ZMESSAGEDATE + ?, 'unixepoch') d, COUNT(*), SUM(ZISFROMME = 1) "
                               f"FROM ZWAMESSAGE WHERE ZMESSAGEDATE IS NOT NULL AND {cond} GROUP BY d ORDER BY d",
                               (off, *w)).fetchall()
            return {"days": [{"d": r[0], "n": r[1], "out": r[2] or 0} for r in rows if r[0]],
                    "chat": chat_id, "tz": int(tz_minutes)}
        finally:
            con.close()

    def day(self, date: str, chat_id: int | None = None, tz_minutes: int = 0) -> dict:
        """The chats active on one day, with the first message of the day in each."""
        import datetime as _dt
        d = _dt.date.fromisoformat(date)
        start = _dt.datetime(d.year, d.month, d.day, tzinfo=_dt.timezone.utc).timestamp() - int(tz_minutes) * 60 - MAC_EPOCH
        con = self.db()
        try:
            chats = {c["id"]: c for c in self._chat_names(con)}
            extra, w = ("", ()) if chat_id is None else (" AND " + self._chat_where(chat_id)[0], self._chat_where(chat_id)[1])
            rows = con.execute(f"SELECT ZCHATSESSION, COUNT(*), MIN(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE ZMESSAGEDATE >= ? "
                               f"AND ZMESSAGEDATE < ?{extra} GROUP BY ZCHATSESSION ORDER BY COUNT(*) DESC",
                               (start, start + 86400, *w)).fetchall()
            out = []
            for sid, n, first in rows:
                pk = con.execute("SELECT Z_PK FROM ZWAMESSAGE WHERE ZCHATSESSION IS ? AND ZMESSAGEDATE = ? ORDER BY Z_PK LIMIT 1",
                                 (sid, first)).fetchone()
                c = chats.get(sid) or {"id": ORPHAN, "name": "Messages without a chat", "kind": "orphan"}
                out.append({"chat": c["id"], "name": c["name"], "kind": c["kind"], "n": n, "first_pk": pk and pk[0],
                            "first_ts": mac_to_unix(first)})
            return {"date": date, "items": out}
        finally:
            con.close()

    # ------------------------------------------------------------ filtered search
    def _sender_cond(self, con, jid: str) -> tuple[str, tuple]:
        if jid == self.owner(con):
            return "ZISFROMME = 1", ()
        if self.has(con, "ZWAGROUPMEMBER"):
            return ("(ZISFROMME = 0 AND (ZFROMJID = ? OR ZGROUPMEMBER IN "
                    "(SELECT Z_PK FROM ZWAGROUPMEMBER WHERE ZMEMBERJID = ?)))"), (jid, jid)
        return "(ZISFROMME = 0 AND ZFROMJID = ?)", (jid,)

    def search_filtered(self, q: str = "", chat: int | None = None, sender: str | None = None,
                        since: float | None = None, until: float | None = None, kind: str | None = None,
                        direction: str | None = None, limit: int = 300) -> dict:
        """Words and/or filters: chat, sender JID, time range (Unix seconds), message kind, sent/received."""
        conds, args = [], []
        con = self.db()
        try:
            if chat is not None:
                c, w = self._chat_where(chat)
                conds.append(c); args += list(w)
            if sender:
                c, w = self._sender_cond(con, sender)
                conds.append(c); args += list(w)
            if since is not None:
                conds.append("ZMESSAGEDATE >= ?"); args.append(float(since) - MAC_EPOCH)
            if until is not None:
                conds.append("ZMESSAGEDATE < ?"); args.append(float(until) - MAC_EPOCH)
            if kind:
                codes = [k for k, v in TYPES.items() if v == kind]
                conds.append(f"ZMESSAGETYPE IN ({','.join('?' * len(codes)) or 'NULL'})"); args += codes
            if direction in ("in", "out"):
                conds.append("ZISFROMME = ?"); args.append(1 if direction == "out" else 0)
            pks, snips, total_hits = None, {}, None
            if (q or "").strip():
                hits = self.search(q, limit=20000)
                total_hits = len(hits)
                snips = {h["pk"]: h["snip"] for h in hits}
                pks = list(snips)
                if not pks:
                    return {"items": [], "matched": 0, "words": total_hits}
            where = " AND ".join(conds) or "1=1"
            rows = []
            if pks is None:
                rows = con.execute(f"SELECT Z_PK, ZCHATSESSION, ZMESSAGEDATE, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZTEXT, "
                                   f"ZMESSAGETYPE, ZPUSHNAME FROM ZWAMESSAGE WHERE {where} ORDER BY ZMESSAGEDATE DESC, Z_PK DESC "
                                   f"LIMIT ?", (*args, limit + 1)).fetchall()
            else:
                for i in range(0, len(pks), 900):
                    part = pks[i:i + 900]
                    rows += con.execute(f"SELECT Z_PK, ZCHATSESSION, ZMESSAGEDATE, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZTEXT, "
                                        f"ZMESSAGETYPE, ZPUSHNAME FROM ZWAMESSAGE WHERE Z_PK IN ({','.join('?' * len(part))}) "
                                        f"AND {where}", (*part, *args)).fetchall()
                rows.sort(key=lambda r: (r[2] or 0, r[0]), reverse=True)
            more = len(rows) > limit
            rows = rows[:limit]
            chats = {c["id"]: c for c in self._chat_names(con)}
            names, members = self._names(con), self._members(con)
            items = []
            for r in rows:
                m = dict(r)
                snd = self._sender(m, names, members)
                c = chats.get(m["ZCHATSESSION"]) or {"id": ORPHAN, "name": "Messages without a chat"}
                text = m["ZTEXT"] or ""
                items.append({"pk": m["Z_PK"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(m["ZMESSAGEDATE"]),
                              "direction": "out" if m["ZISFROMME"] else "in", "sender": snd["name"],
                              "kind": TYPES.get(m["ZMESSAGETYPE"], "other"),
                              "snip": snips.get(m["Z_PK"]) or (text[:160] + ("…" if len(text) > 160 else ""))})
            return {"items": items, "more": more, "words": total_hits}
        finally:
            con.close()

    # ------------------------------------------------------------ cross-contact analysis
    def compare(self, jids: list[str], backup_root: str | None = None) -> dict:
        """What two or more people have in common: groups, direct chats, mentions, identical files."""
        jids = [j for j in dict.fromkeys(jids) if j]
        if len(jids) < 2:
            raise ValueError("Pick at least two people to compare.")
        con = self.db()
        try:
            names, members = self._names(con), self._members(con)
            owner = self.owner(con)
            sessions = {s["id"]: s for s in self._chat_names(con)}
            people = [{"jid": j, "name": self.name_for(j, names)["name"], "number": fmt_number(j), "owner": j == owner,
                       "color": color_for(j)} for j in jids]
            member_of: dict = {}
            mpk: dict = {}  # (session, jid) -> member row ids
            for pk, m in members.items():
                member_of.setdefault(m["session"], set()).add(m["jid"])
                mpk.setdefault((m["session"], m["jid"]), []).append(pk)

            def inside(j, sid):
                return j == owner or j in member_of.get(sid, set())
            shared = []
            for sid, s in sessions.items():
                if s["kind"] != "group" or not all(inside(j, sid) for j in jids):
                    continue
                by = {}
                for j in jids:
                    if j == owner:
                        r = con.execute("SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE "
                                        "WHERE ZCHATSESSION = ? AND ZISFROMME = 1", (sid,)).fetchone()
                    else:
                        ids = mpk.get((sid, j), [])
                        r = con.execute(f"SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE "
                                        f"ZCHATSESSION = ? AND ZGROUPMEMBER IN ({','.join('?' * len(ids)) or 'NULL'})",
                                        (sid, *ids)).fetchone()
                    by[j] = {"n": r[0], "first": mac_to_unix(r[1]), "last": mac_to_unix(r[2])}
                active = [m for m in members.values() if m["session"] == sid]
                shared.append({"chat": sid, "name": s["name"], "members": len(active) + 1, "by": by})
            shared.sort(key=lambda g: -sum(v["n"] for v in g["by"].values()))
            direct = []
            if owner in jids:
                ind = {s["jid"]: sid for sid, s in sessions.items() if s["kind"] == "individual"}
                for j in jids:
                    if j == owner or j not in ind:
                        continue
                    r = con.execute("SELECT SUM(ZISFROMME = 1), SUM(ZISFROMME = 0), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) "
                                    "FROM ZWAMESSAGE WHERE ZCHATSESSION = ?", (ind[j],)).fetchone()
                    direct.append({"a": owner, "b": j, "chat": ind[j], "sent": r[0] or 0, "received": r[1] or 0,
                                   "first": mac_to_unix(r[2]), "last": mac_to_unix(r[3])})
            mentions = []
            for g in shared:
                for a in jids:
                    for b in jids:
                        if a == b:
                            continue
                        digits = re.sub(r"\D", "", b.split("@", 1)[0])
                        if len(digits) < 6:
                            continue
                        if a == owner:
                            cond, w = "ZISFROMME = 1", ()
                        else:
                            ids = mpk.get((g["chat"], a), [])
                            cond, w = f"ZGROUPMEMBER IN ({','.join('?' * len(ids)) or 'NULL'})", tuple(ids)
                        n = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE ZCHATSESSION = ? AND {cond} AND ZTEXT LIKE ?",
                                        (g["chat"], *w, f"%@{digits}%")).fetchone()[0]
                        if n:
                            mentions.append({"from": a, "to": b, "chat": g["chat"], "chat_name": g["name"], "n": n})
            # files each person sent, matched across people by content hash
            sent: dict = {j: [] for j in jids}
            mc = self.cols(con, "ZWAMEDIAITEM")
            if mc:
                on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
                rows = con.execute(f"SELECT m.Z_PK, m.ZCHATSESSION, m.ZMESSAGEDATE, m.ZISFROMME, m.ZFROMJID, m.ZGROUPMEMBER, "
                                   f"m.ZMESSAGETYPE, mi.ZMEDIALOCALPATH FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on} "
                                   f"WHERE mi.ZMEDIALOCALPATH IS NOT NULL").fetchall()
                for pk, sid, date, fm, fj, gm, typ, path in rows:
                    who = owner if fm else (members.get(gm, {}).get("jid") if gm else fj)
                    if who in sent:
                        hit = self.resolve_file(path)
                        if hit:
                            sent[who].append({"msg": pk, "chat": sid, "ts": mac_to_unix(date), "kind": TYPES.get(typ, "other"),
                                              "file_id": hit["file_id"], "size": hit["size"]})
            shared_files, indexed = [], None
            fids = {x["file_id"] for v in sent.values() for x in v}
            if fids:
                c2 = self.case.connect()
                try:
                    try:
                        hashes = {}
                        for i, chunk in enumerate([list(fids)[k:k + 900] for k in range(0, len(fids), 900)]):
                            hashes.update({r[0]: r[1] for r in c2.execute(
                                f"SELECT file_id, sha256 FROM file_hashes WHERE backup IS ? AND sha256 IS NOT NULL AND "
                                f"file_id IN ({','.join('?' * len(chunk))})", (backup_root, *chunk))})
                    except Exception:
                        hashes = {}
                finally:
                    c2.close()
                indexed = {"files": len(fids), "hashed": len(hashes)}
                by_hash: dict = {}
                for j, items in sent.items():
                    for x in items:
                        hsh = hashes.get(x["file_id"])
                        if hsh:
                            by_hash.setdefault(hsh, {}).setdefault(j, []).append(x)
                for hsh, by in by_hash.items():
                    if len(by) >= 2:
                        any_x = next(iter(by.values()))[0]
                        for v in by.values():
                            for x in v:
                                x["chat_name"] = (sessions.get(x["chat"]) or {}).get("name")
                        shared_files.append({"sha256": hsh, "size": any_x["size"], "kind": any_x["kind"],
                                             "file_id": any_x["file_id"], "by": by})
                shared_files.sort(key=lambda f: -len(f["by"]))
            for p in people:
                p["files_sent"] = len(sent[p["jid"]])
            return {"people": people, "shared_groups": shared, "direct": direct, "mentions": mentions,
                    "shared_files": shared_files, "hash_index": indexed}
        finally:
            con.close()

    # ------------------------------------------------------------ hashes
    def _media_join(self, con, where: str = "") -> str:
        mc = self.cols(con, "ZWAMEDIAITEM")
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        cols = self.sel(con, "ZWAMEDIAITEM", ["Z_PK", "ZMEDIALOCALPATH", "ZXMPPTHUMBPATH", "ZTHUMBNAILLOCALPATH",
                                              "ZMEDIAKEY", "ZFILESIZE"], "mi")
        return (f"SELECT {cols}, m.Z_PK AS msg, m.ZCHATSESSION AS chat, m.ZMESSAGEDATE AS date, m.ZISFROMME AS from_me, "
                f"m.ZMESSAGETYPE AS type, m.ZGROUPMEMBER, m.ZFROMJID, m.ZPUSHNAME, m.ZTEXT "
                f"FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on} {where}")

    def _media_hit(self, r, chats, names, members, role) -> dict:
        snd = self._sender(r, names, members)
        c = chats.get(r["chat"]) or {"id": ORPHAN, "name": "Messages without a chat"}
        return {"pk": r["msg"], "media_pk": r["Z_PK"], "chat": c["id"], "chat_name": c.get("name"),
                "ts": mac_to_unix(r["date"]), "from_me": bool(r["from_me"]), "sender": snd["name"],
                "kind": TYPES.get(r["type"], "other"), "role": role, "caption": r.get("ZTEXT")}

    def messages_for_files(self, file_ids: set) -> list[dict]:
        """Messages whose media or thumbnail is one of these backup files."""
        if not file_ids or not self.available:
            return []
        con = self.db()
        try:
            chats = {c["id"]: c for c in self._chat_names(con)}
            names, members = self._names(con), self._members(con)
            self.owner(con)
            out = []
            for r in con.execute(self._media_join(con)):
                r = dict(r)
                for role, col, extra in (("file", "ZMEDIALOCALPATH", ()), ("thumbnail", "ZXMPPTHUMBPATH", (".thumb",)),
                                         ("thumbnail", "ZTHUMBNAILLOCALPATH", ())):
                    hit = self.resolve_file(r.get(col), extra) if r.get(col) else None
                    if hit and hit["file_id"] in file_ids:
                        out.append({**self._media_hit(r, chats, names, members, role), "file_id": hit["file_id"]})
                        break
            out.sort(key=lambda x: x["ts"] or 0)
            return out
        finally:
            con.close()

    def messages_with_media_key_value(self, raw: bytes, exclude=()) -> list[dict]:
        """Messages whose ZMEDIAKEY record holds this exact 32-byte value in any field.
        WhatsApp keeps values there besides the media key; which field matched is reported as is."""
        if not self.available:
            return []
        con = self.db()
        try:
            if "ZMEDIAKEY" not in self.cols(con, "ZWAMEDIAITEM"):
                return []
            chats = {c["id"]: c for c in self._chat_names(con)}
            names, members = self._names(con), self._members(con)
            self.owner(con)
            out = []
            for r in con.execute(self._media_join(con, "WHERE mi.ZMEDIAKEY IS NOT NULL")):
                r = dict(r)
                if r["msg"] in exclude:
                    continue
                for f in media_key_fields(r["ZMEDIAKEY"]):
                    if f.get("hex") == raw.hex():
                        out.append({**self._media_hit(r, chats, names, members, f"ZMEDIAKEY field {f['field']}"),
                                    "file_id": None})
                        break
            return out
        finally:
            con.close()

    # ------------------------------------------------------------ reports
    def contacts(self) -> list[dict]:
        con = self.db()
        try:
            names = self._names(con)
            owner = self.owner(con)
            members = self._members(con)
            sessions = self._chat_names(con)
            by_jid: dict[str, dict] = {}

            def rec(jid):
                return by_jid.setdefault(jid, {"jid": jid, "sent": 0, "received": 0, "group_messages": 0,
                                               "groups": set(), "chat": None, "first": None, "last": None})
            for s in sessions:
                if s["kind"] == "individual" and s["jid"]:
                    rec(s["jid"])["chat"] = s["id"]
            stats = con.execute("SELECT ZCHATSESSION, ZISFROMME, COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) "
                                "FROM ZWAMESSAGE GROUP BY ZCHATSESSION, ZISFROMME").fetchall()
            sess = {s["id"]: s for s in sessions}
            for sid, fm, n, lo, hi in stats:
                s = sess.get(sid)
                if not s or s["kind"] != "individual" or not s["jid"]:
                    continue
                r = rec(s["jid"])
                r["sent" if fm else "received"] += n
                r["first"] = min(x for x in (r["first"], lo) if x is not None) if lo is not None else r["first"]
                r["last"] = max(x for x in (r["last"], hi) if x is not None) if hi is not None else r["last"]
            for pk, m in members.items():
                if m["jid"] and m["jid"] != owner:
                    s = sess.get(m["session"])
                    if s:
                        rec(m["jid"])["groups"].add(s["name"])
            if members:
                for jid, n, lo, hi in con.execute(
                        "SELECT gm.ZMEMBERJID, COUNT(*), MIN(m.ZMESSAGEDATE), MAX(m.ZMESSAGEDATE) FROM ZWAMESSAGE m "
                        "JOIN ZWAGROUPMEMBER gm ON m.ZGROUPMEMBER = gm.Z_PK GROUP BY gm.ZMEMBERJID"):
                    if jid and jid != owner:
                        r = rec(jid)
                        r["group_messages"] += n
                        r["first"] = min(x for x in (r["first"], lo) if x is not None)
                        r["last"] = max(x for x in (r["last"], hi) if x is not None)
            for jid in names:
                if chat_kind(jid) == "individual" and jid != owner:
                    rec(jid)
            blocked = set()
            if self.has(con, "ZWABLACKLISTITEM"):
                blocked = {r[0] for r in con.execute("SELECT ZJID FROM ZWABLACKLISTITEM")}
                for b in blocked:
                    rec(b)
            out = []
            for jid, r in by_jid.items():
                if chat_kind(jid) != "individual":
                    continue
                nm = self.name_for(jid, names)
                n = names.get(jid, {})
                out.append({**r, "groups": sorted(r["groups"]), "name": nm["name"], "name_source": nm["source"],
                            "number": fmt_number(jid), "address_book": self.idents.get(norm_identifier(jid) or ""),
                            "push_name": n.get("push"), "wa_name": n.get("partner") or n.get("member"),
                            "blocked": jid in blocked, "avatar": None, "initials": initials(nm["name"]),
                            "color": color_for(jid), "first": mac_to_unix(r["first"]), "last": mac_to_unix(r["last"]),
                            "total": r["sent"] + r["received"] + r["group_messages"]})
            av = self.avatars(con)
            for o in out:
                o["avatar"] = av.get(o["jid"])
            out.sort(key=lambda o: (-o["total"], o["name"].lower()))
            return out
        finally:
            con.close()

    def groups(self) -> list[dict]:
        con = self.db()
        try:
            names = self._names(con)
            owner = self.owner(con)
            members = self._members(con)
            av = self.avatars(con)
            gi = {}
            if self.has(con, "ZWAGROUPINFO"):
                gc = self.cols(con, "ZWAGROUPINFO")
                get = lambda c: c if c in gc else f"NULL AS {c}"  # noqa: E731
                for r in con.execute(f"SELECT ZCHATSESSION, {get('ZCREATIONDATE')}, {get('ZCREATORJID')}, "
                                     f"{get('ZOWNERJID')}, {get('ZSUBJECTOWNERJID')}, {get('ZSUBJECTTIMESTAMP')} "
                                     "FROM ZWAGROUPINFO"):
                    gi[r[0]] = {"created": mac_to_unix(r[1]), "creator": r[2], "owner": r[3], "subject_by": r[4],
                                "subject_ts": mac_to_unix(r[5])}
            per_member = {(r[0], r[1]): r[2] for r in con.execute(
                "SELECT ZCHATSESSION, ZGROUPMEMBER, COUNT(*) FROM ZWAMESSAGE WHERE ZGROUPMEMBER IS NOT NULL "
                "GROUP BY ZCHATSESSION, ZGROUPMEMBER")}
            per_media = {(r[0], r[1]): r[2] for r in con.execute(
                f"SELECT ZCHATSESSION, ZGROUPMEMBER, COUNT(*) FROM ZWAMESSAGE WHERE ZGROUPMEMBER IS NOT NULL "
                f"AND ZMESSAGETYPE IN {MEDIA_TYPES} GROUP BY ZCHATSESSION, ZGROUPMEMBER")}
            my_media = {r[0]: r[1] for r in con.execute(
                f"SELECT ZCHATSESSION, COUNT(*) FROM ZWAMESSAGE WHERE ZISFROMME = 1 AND ZMESSAGETYPE IN {MEDIA_TYPES} "
                "GROUP BY ZCHATSESSION")}
            stats = {r[0]: r[1:] for r in con.execute(
                "SELECT ZCHATSESSION, COUNT(*), SUM(ZISFROMME), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE "
                "GROUP BY ZCHATSESSION")}
            sc = self.cols(con, "ZWACHATSESSION")
            arch = "ZARCHIVED" if "ZARCHIVED" in sc else "NULL"
            out = []
            for sid, jid, subject, archived in con.execute(
                    f"SELECT Z_PK, ZCONTACTJID, {'ZPARTNERNAME' if 'ZPARTNERNAME' in sc else 'NULL'}, {arch} "
                    "FROM ZWACHATSESSION WHERE ZCONTACTJID LIKE '%@g.us'"):
                info = gi.get(sid, {})
                mem = []
                for mpk, m in members.items():
                    if m["session"] != sid:
                        continue
                    me = m["jid"] == owner
                    nm = {"name": "You", "source": None} if me else self.name_for(m["jid"], names)
                    mem.append({"jid": m["jid"], "name": nm["name"], "number": fmt_number(m["jid"]), "admin": m["admin"],
                                "active": m["active"], "me": me, "messages": per_member.get((sid, mpk), 0),
                                "media": per_media.get((sid, mpk), 0), "color": color_for(m["jid"])})
                st = stats.get(sid, (0, 0, None, None))
                me_row = next((m for m in mem if m["me"]), None)
                if me_row is not None:
                    me_row["messages"] = st[1] or 0
                    me_row["media"] = my_media.get(sid, 0)
                # this phone's place in the group, from the stored fields only (WAInsight shows it as a banner)
                roles = [r for r, ok in (("creator", owner and info.get("creator") == owner),
                                         ("owner", owner and info.get("owner") == owner),
                                         ("admin", me_row is not None and me_row["admin"]),
                                         ("member", me_row is not None and me_row["active"] is not False),
                                         ("former member", me_row is not None and me_row["active"] is False)) if ok]
                mem.sort(key=lambda m: (not m["admin"], -m["messages"], m["name"].lower()))

                def who(j):
                    return None if not j else ("You" if j == owner else self.name_for(j, names)["name"])
                out.append({"id": sid, "jid": jid, "subject": subject or jid, "archived": bool(archived),
                            "created": info.get("created"), "creator": who(info.get("creator")),
                            "creator_jid": info.get("creator"), "owner": who(info.get("owner")),
                            "subject_by": who(info.get("subject_by")), "subject_ts": info.get("subject_ts"),
                            "members": mem, "admins": sum(1 for m in mem if m["admin"]), "my_roles": roles,
                            "former": sum(1 for m in mem if m["active"] is False),
                            "messages": st[0], "mine": st[1] or 0, "first": mac_to_unix(st[2]), "last": mac_to_unix(st[3]),
                            "avatar": av.get(jid), "initials": initials(subject), "color": color_for(jid)})
            out.sort(key=lambda g: g["last"] or 0, reverse=True)
            return out
        finally:
            con.close()

    def listing(self, which: str) -> list[dict]:
        """Deleted or starred messages across every chat."""
        con = self.db()
        try:
            where = {"deleted": "ZMESSAGETYPE = 14", "starred": "ZSTARRED = 1"}[which]
            if which == "starred" and "ZSTARRED" not in self.cols(con, "ZWAMESSAGE"):
                return []
            rows = [dict(r) for r in con.execute(f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS)} FROM ZWAMESSAGE "
                                                 f"WHERE {where} ORDER BY ZMESSAGEDATE DESC")]
            chats = {c["id"]: c for c in self._chat_names(con)}
            items = self._decorate(con, rows)
            for it, r in zip(items, rows):
                c = chats.get(r["ZCHATSESSION"]) or {"id": ORPHAN, "name": "Messages without a chat", "kind": "orphan"}
                it["chat"], it["chat_name"], it["chat_kind"] = c["id"], c.get("name"), c.get("kind")
            return items
        finally:
            con.close()

    def search(self, q: str, limit: int = 300) -> list[dict]:
        from .queries import fts_query
        mq = fts_query(q)
        if not mq:
            return []
        con = self.case.connect()
        try:
            hits = [dict(r) for r in con.execute(
                "SELECT m.src_rowid AS pk, m.ts, m.direction, snippet(messages_fts, 0, '⁣[', ']⁣', '…', 14) AS snip "
                "FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid "
                "WHERE messages_fts MATCH ? AND m.app = ? AND m.src_table='ZWAMESSAGE' ORDER BY m.ts DESC LIMIT ?",
                (mq, self.app, limit))]
        finally:
            con.close()
        if not hits:
            return []
        wcon = self.db()
        try:
            pks = [h["pk"] for h in hits]
            sess = {r[0]: r[1] for r in wcon.execute(
                f"SELECT Z_PK, ZCHATSESSION FROM ZWAMESSAGE WHERE Z_PK IN ({','.join('?' * len(pks))})", pks)}
            chats = {c["id"]: c for c in self._chat_names(wcon)}
        finally:
            wcon.close()
        for h in hits:
            c = chats.get(sess.get(h["pk"])) or {"id": ORPHAN, "name": "Messages without a chat"}
            h["chat"], h["chat_name"] = c.get("id"), c.get("name")
        return hits

    # ------------------------------------------------------------ export
    def export_chat(self, chat_id: int, backup=None, meta: dict | None = None) -> Path:
        """A self-contained offline bundle: index.html, chat.csv, media/, manifest.csv with SHA-256 of every file."""
        from .wa_export import export_chats
        return Path(export_chats(self, backup, [chat_id], True, meta)["path"])

    def all_messages(self, chat_id: int, ctx: dict | None = None) -> list[dict]:
        con = self.db()
        try:
            cond, w = self._chat_where(chat_id)
            rows = [dict(r) for r in con.execute(f"SELECT {self.sel(con, 'ZWAMESSAGE', MSG_COLS)} FROM ZWAMESSAGE "
                                                 f"WHERE {cond} ORDER BY ZMESSAGEDATE, Z_PK", w)]
            out = []
            for i in range(0, len(rows), 900):
                out += self._decorate(con, rows[i:i + 900], ctx)
            return out
        finally:
            con.close()


# ---------------------------------------------------------------- helpers
def tick_level(m: dict) -> int | None:
    """0 clock, 1 one tick, 2 two ticks, 3 two blue ticks. None for incoming or system messages."""
    if not m.get("ZISFROMME") or m.get("ZMESSAGETYPE") == 6:
        return None
    s = m.get("ZMESSAGESTATUS")
    if s is None:
        return None
    if s in (5, 8):
        return 3
    if s == 4:
        return 2
    if s in (2, 3):
        return 1
    return 0


def _audio_label(media, m):
    path = ((media or {}).get("ZMEDIALOCALPATH") or "").lower()
    dur = (media or {}).get("ZMOVIEDURATION")
    lab = "Voice message" if path.endswith(".opus") else "Audio"
    return f"{lab} ({int(dur) // 60}:{int(dur) % 60:02d})" if dur else lab


def _cursor(v: str):
    d, pk = v.rsplit(":", 1)
    return float(d), int(pk)


def _mk_cursor(r: dict) -> str:
    return f"{r['ZMESSAGEDATE']!r}:{r['Z_PK']}"


CSV_HEADER = ["time_utc", "direction", "sender", "sender_jid", "type", "text", "media_file", "media_in_backup",
              "status_code", "starred", "ZWAMESSAGE.Z_PK", "stanza_id"]


def _csv_row(it) -> list:
    m = it.get("media") or {}
    return [iso(it["ts"]), "sent" if it["from_me"] else ("system" if it["kind"] == "event" else "received"),
            it["sender"]["name"], it["sender"].get("jid") or "", it["kind"], it.get("text") or "",
            m.get("name") or "", m.get("state") or "", it.get("status"), int(it["starred"]), it["pk"],
            it.get("stanza") or ""]


def _csv(rows, chat) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_HEADER)
    w.writerows(_csv_row(it) for it in rows)
    return buf.getvalue()


def _html(chat, rows, media_rel, store, meta, back: str | None = None) -> str:
    e = html.escape
    parts = []
    day = None
    for it in rows:
        d = iso(it["ts"])[:10] if it["ts"] else ""
        if d != day:
            day = d
            parts.append(f'<div class="day">{e(d)}</div>')
        if it["kind"] == "event":
            parts.append(f'<div class="event">{e(it["sender"]["name"])} · group event'
                         f'{" (code " + str(it["event"]) + ")" if it.get("event") is not None else ""}'
                         f'{": " + e(it["text"]) if it.get("text") else ""}</div>')
            continue
        cls = "out" if it["from_me"] else "in"
        body = []
        if chat["kind"] == "group" and not it["from_me"]:
            body.append(f'<div class="who" style="color:{e(it["sender"]["color"] or "#888")}">{e(it["sender"]["name"])}</div>')
        m = it.get("media") or {}
        src = media_rel.get(m.get("file_id")) or media_rel.get(m.get("thumb_id"))
        if it["kind"] in ("image", "sticker", "gif") and src:
            body.append(f'<img src="{e(src)}" alt="">' + ('<div class="note">thumbnail only; the full file is not in the backup</div>'
                                                          if not media_rel.get(m.get("file_id")) else ""))
        elif it["kind"] == "audio" and src:
            body.append(f'<audio controls src="{e(src)}"></audio>')
        elif it["kind"] in ("video", "document") and src:
            body.append(f'<a class="file" href="{e(src)}">{e(m.get("title") or m.get("name") or it["kind"])}</a>')
        elif m and m.get("state") in ("missing", "thumb_only") and it["kind"] not in ("location", "contact"):
            body.append(f'<div class="note">{e(TYPE_LABEL.get(it["kind"], it["kind"]))} not in the backup'
                        f'{" (" + e(m.get("name")) + ")" if m.get("name") else ""}</div>')
        if it["kind"] == "location" and m:
            body.append(f'<div class="file">Location {e(str(m.get("lat")))}, {e(str(m.get("lon")))}'
                        f'{" · " + e(m.get("title")) if m.get("title") else ""}</div>')
        if it["kind"] == "contact" and m:
            body.append(f'<div class="file">Contact card: {e(m.get("vcard_name") or "")}</div>')
        text = it.get("text")
        if it["kind"] == "document" and text in (m.get("title"), m.get("name")):
            text = None
        if it["kind"] == "deleted":
            text = "This message was deleted"
        elif it["kind"] in ("image", "video") and not text:
            text = m.get("title")
        if text:
            body.append(f'<div class="txt">{e(text).replace(chr(10), "<br>")}</div>')
        if it.get("link"):
            lk = it["link"]
            body.append(f'<div class="link"><b>{e(lk.get("title") or "")}</b><br>{e(lk.get("summary") or "")}<br>'
                        f'<span>{e(lk.get("url") or "")}</span></div>')
        ticks = {0: "pending", 1: "✓", 2: "✓✓", 3: "✓✓ read"}.get(it["tick"], "")
        body.append(f'<div class="meta">{"★ " if it["starred"] else ""}{e(iso(it["ts"])[11:19] if it["ts"] else "")}'
                    f' {e(ticks)} <span class="pk">#{it["pk"]}</span></div>')
        parts.append(f'<div class="row {cls}"><div class="b {cls}{" del" if it["kind"] == "deleted" else ""}">{"".join(body)}</div></div>')
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(chat['name'])} - WhatsApp export</title>
<style>
body{{margin:0;font:14px/1.45 system-ui,-apple-system,"Segoe UI",sans-serif;background:#0f1418;color:#e6edf2}}
header{{padding:16px 20px;background:#18222a;border-bottom:1px solid #26323b}}
header h1{{margin:0 0 4px;font-size:18px}} header p{{margin:2px 0;color:#9aa8b3;font-size:12.5px}}
main{{max-width:860px;margin:0 auto;padding:12px 16px 40px}}
.day{{text-align:center;margin:14px 0 8px}} .day,.event{{color:#c9d3da;font-size:12px}}
.day{{display:block}} .day::before{{content:""}}
.event{{text-align:center;margin:8px auto;padding:4px 10px;background:#1c262e;border-radius:8px;width:fit-content}}
.row{{display:flex;margin:3px 0}} .row.out{{justify-content:flex-end}}
.b{{max-width:72%;padding:6px 9px 4px;border-radius:9px;background:#1f2a32}} .b.out{{background:#1f4a3f}}
.b.del .txt{{font-style:italic;color:#9aa8b3}}
.b img{{max-width:100%;border-radius:6px;display:block}} .who{{font-weight:600;font-size:12.5px;margin-bottom:2px}}
.meta{{text-align:right;font-size:11px;color:#9aa8b3}} .pk{{opacity:.6}}
.note{{font-size:12px;color:#e9b85a}} .file{{padding:6px 8px;background:rgba(255,255,255,.06);border-radius:6px;margin:2px 0}}
.link{{padding:6px 8px;background:rgba(255,255,255,.06);border-left:3px solid #4aa38c;border-radius:4px;margin:4px 0;font-size:12.5px}}
.link span{{color:#7fc4ff}} a{{color:#7fc4ff}}
</style></head><body>
<header>{f'<p><a href="{e(back)}">All exported chats</a></p>' if back else ''}<h1>{e(chat['name'])}</h1>
<p>{e(chat['jid'] or '')} · {len(rows)} messages · times in UTC</p>
<p>Case {e(str(meta.get('case_number', '')))} · exhibit {e(str(meta.get('exhibit', '')))} · examiner {e(str(meta.get('examiner', '')))}</p>
<p>Source: {e(store.src['path'])} in {e(store.src['domain'])} · working copy SHA-256 {e(store.src['working_sha256'] or '')}</p>
<p>Exported {e(now_iso())} by Orchard {e(str(meta.get('version', '')))}. Each bubble shows its ZWAMESSAGE row number (#).</p>
</header><main>{''.join(parts)}</main></body></html>"""
