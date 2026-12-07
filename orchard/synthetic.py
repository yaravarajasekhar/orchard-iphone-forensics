"""Synthetic iOS backups for testing and the built-in demo device.

The layout follows the real iOS 10+ backup format (Info/Manifest/Status
plists, Manifest.db with NSKeyedArchiver MBFile records, hashed blob folders,
keybag-based encryption) so the reader and parsers are exercised exactly as
they would be on a real backup. All people, numbers and content are fictional.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import plistlib
import random
import sqlite3
import struct
import tempfile
import uuid
import zlib
from pathlib import Path
from plistlib import UID

from .backup import crypto
from .util import MAC_EPOCH_OFFSET

DEMO_PASSWORD = "orchard-demo"
DEMO_UDID = "00008110-001A2B3C4D5E801E"

DEMO_DEVICE = {
    "DeviceName": "Exhibit A1 iPhone",
    "ProductType": "iPhone15,2",
    "ProductName": "iPhone 14 Pro",
    "ProductVersion": "18.1",
    "BuildVersion": "22B83",
    "SerialNumber": "F2LXK0DEMO01",
    "UniqueDeviceID": DEMO_UDID,
    "IMEI": "356789110000017",
    "ICCID": "8991000000000000017",
    "PhoneNumber": "+91 98450 11223",
}

T0 = dt.datetime(2026, 9, 2, 9, 0, tzinfo=dt.timezone.utc).timestamp()


def _mac(ts: float) -> float:
    return ts - MAC_EPOCH_OFFSET


def _mac_ns(ts: float) -> int:
    return int((ts - MAC_EPOCH_OFFSET) * 1e9)


# --------------------------------------------------------------------- media
def make_png(w=320, h=200, seed=1) -> bytes:
    rnd = random.Random(seed)
    c1 = [rnd.randint(30, 200) for _ in range(3)]
    c2 = [rnd.randint(30, 220) for _ in range(3)]
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        for x in range(w):
            t = (x + y) / (w + h)
            band = 18 if ((x // 40 + y // 40) % 2 == 0) else 0
            raw += bytes(min(255, int(c1[i] * (1 - t) + c2[i] * t) + band) for i in range(3))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b""))


def attributed_body(text: str) -> bytes:
    """Build a typedstream NSAttributedString blob the way iOS 16+ stores message text."""
    b = text.encode("utf-8")
    if len(b) < 0x80:
        ln = bytes([len(b)])
    else:
        ln = b"\x81" + struct.pack("<H", len(b))
    return (b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00"
            b"\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + ln + b
            + b"\x86\x84\x02iI\x01" + bytes([min(len(text), 127)]) + b"\x92\x84\x84\x84\x0cNSDictionary\x00\x94\x84\x01i\x01\x86\x86")


# ------------------------------------------------------------------ builder
class _Builder:
    def __init__(self, root: Path, encrypted: bool, password: str, iterations=(1000, 1000), seed=None,
                 exclude=()):
        self.seed = seed
        self.rng = random.Random(seed) if seed is not None else None
        self.exclude = set(exclude)
        self.root = root
        self.encrypted = encrypted
        self.password = password
        self.rows = []
        self.inode = 100000
        self._dirs = set()
        if encrypted:
            self.class_keys = {c: self._rb(32) for c in range(1, 12)}
            dpic, it = iterations
            self.kb_attrs = dict(SALT=self._rb(20), ITER=it, DPSL=self._rb(20), DPIC=dpic)
            k1 = hashlib.pbkdf2_hmac("sha256", password.encode(), self.kb_attrs["DPSL"], dpic, 32)
            self.pk = hashlib.pbkdf2_hmac("sha1", k1, self.kb_attrs["SALT"], it, 32)

    def keybag(self) -> bytes:
        items = [(b"VERS", 4), (b"TYPE", 1), (b"UUID", self._rb(16)), (b"HMCK", self._rb(40)),
                 (b"WRAP", 0), (b"SALT", self.kb_attrs["SALT"]), (b"ITER", self.kb_attrs["ITER"]),
                 (b"DPWT", 1), (b"DPIC", self.kb_attrs["DPIC"]), (b"DPSL", self.kb_attrs["DPSL"])]
        for cls, key in self.class_keys.items():
            items += [(b"UUID", self._rb(16)), (b"CLAS", cls), (b"WRAP", 2), (b"KTYP", 0),
                      (b"WPKY", crypto.wrap_key(self.pk, key))]
        return crypto.build_tlv(items)

    def _mbfile(self, rel, size, mtime, mode, prot, enc_key=None) -> bytes:
        self.inode += 1
        top = {"RelativePath": UID(2), "LastModified": int(mtime), "Birth": int(mtime) - 3600,
               "LastStatusChange": int(mtime), "Size": size, "Mode": mode, "InodeNumber": self.inode,
               "UserID": 501, "GroupID": 501, "ProtectionClass": prot, "Flags": 0}
        objs = ["$null", top, rel]
        if enc_key is not None:
            objs.append({"NS.data": enc_key, "$class": UID(4)})
            objs.append({"$classname": "NSMutableData", "$classes": ["NSMutableData", "NSData", "NSObject"]})
            top["EncryptionKey"] = UID(3)
        objs.append({"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]})
        top["$class"] = UID(len(objs) - 1)
        return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver",
                               "$top": {"root": UID(1)}, "$objects": objs}, fmt=plistlib.FMT_BINARY)

    def add_dir(self, domain, rel, mtime=T0):
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        self.rows.append((fid, domain, rel, 2, self._mbfile(rel, 0, mtime, 0o40755, 0)))

    def _rb(self, n: int) -> bytes:
        return self.rng.randbytes(n) if self.rng else os.urandom(n)

    def _file_key(self, domain, rel) -> bytes:
        """Per-file key. Seeded builds derive it from the file's name, so it stays put between builds."""
        if self.seed is None:
            return os.urandom(32)
        return hashlib.sha256(f"{self.seed}|{domain}|{rel}".encode()).digest()

    def add_file(self, domain, rel, data: bytes, mtime=T0, prot=3):
        if f"{domain}/{rel}" in self.exclude:
            return
        # register parent directories once
        parts = rel.split("/")
        for i in range(1, len(parts)):
            d = "/".join(parts[:i])
            if (domain, d) not in self._dirs:
                self._dirs.add((domain, d))
                self.add_dir(domain, d, mtime)
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        blob_dir = self.root / fid[:2]
        blob_dir.mkdir(parents=True, exist_ok=True)
        enc_key = None
        payload = data
        if self.encrypted:
            fk = self._file_key(domain, rel)
            enc_key = struct.pack("<L", prot) + crypto.wrap_key(self.class_keys[prot], fk)
            payload = crypto.aes_cbc_encrypt(fk, data)
        (blob_dir / fid).write_bytes(payload)
        self.rows.append((fid, domain, rel, 1, self._mbfile(rel, len(data), mtime, 0o100644, prot, enc_key)))
        return fid

    def add_sqlite(self, domain, rel, build, mtime=T0, keep_wal=False):
        if f"{domain}/{rel}" in self.exclude:
            return
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "db.sqlite"
            con = sqlite3.connect(p)
            if keep_wal:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("PRAGMA wal_autocheckpoint=0")
            build(con, phase=1)
            con.commit()
            if keep_wal:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                build(con, phase=2)  # these rows only exist in the -wal file
                con.commit()
                main = p.read_bytes()
                wal = Path(str(p) + "-wal").read_bytes()
            else:
                main = p.read_bytes()
                wal = None
            con.close()
        self.add_file(domain, rel, main, mtime, prot=3)
        if wal:
            self.add_file(domain, rel + "-wal", wal, mtime, prot=3)

    def finish_manifest_db(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "Manifest.db"
            con = sqlite3.connect(p)
            con.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, flags INTEGER, file BLOB)")
            con.execute("CREATE INDEX FilesDomainIdx ON Files(domain)")
            con.execute("CREATE INDEX FilesRelativePathIdx ON Files(relativePath)")
            con.execute("CREATE INDEX FilesFlagsIdx ON Files(flags)")
            con.execute("CREATE TABLE Properties (key TEXT PRIMARY KEY, value BLOB)")
            con.executemany("INSERT OR REPLACE INTO Files VALUES (?,?,?,?,?)", self.rows)
            con.commit()
            con.close()
            data = p.read_bytes()
        manifest_key = None
        if self.encrypted:
            mk = self._rb(32)
            manifest_key = struct.pack("<L", 4) + crypto.wrap_key(self.class_keys[4], mk)
            data = crypto.aes_cbc_encrypt(mk, data)
        (self.root / "Manifest.db").write_bytes(data)
        return manifest_key


# ------------------------------------------------------------- story data
PEOPLE = [
    # name, phone, email, whatsapp jid
    ("Priya", "Sharma", "+919845022331", "priya.sharma@example.in"),
    ("Sanjay", "Mehta", "+919900155442", "sanjay@vendorworks.example"),
    ("Ravi", "Kumar", "+919731044110", None),
    ("Anita", "Desai", "+919886077665", "anita.desai@example.in"),
    ("Karthik", "Iyer", "+918147012398", None),
    ("Mom", "", "+919845000111", None),
]

IMESSAGE_THREADS = [
    ("+919845022331", [
        (0, 1, "Are you joining the 11 o'clock review?"),
        (4, 0, "Yes, will be there in 10"),
        (70, 1, "Finance wants the vendor shortlist by Friday"),
        (95, 0, "Sanjay's firm is on it. I'll share the sheet later"),
        (100, 1, "Ok. Please keep procurement in the loop"),
        (2900, 0, "Shortlist sent to your mail"),
        (2950, 1, "Got it, thanks"),
    ]),
    ("+919845000111", [
        (0, 1, "Did you eat?"),
        (12, 0, "Yes amma. Busy week at office"),
        (14, 1, "Call me when free"),
    ]),
]

SMS_THREADS = [
    ("VM-HDFCBK", [
        (0, 1, "Rs.48,500.00 credited to A/c XX4412 on 11-11-26 by UPI ref 631511224907. Avl bal Rs.1,02,330.15 -HDFC Bank"),
        (1500, 1, "Rs.12,000.00 debited from A/c XX4412 on 12-11-26 to VPA sanjay.m@okaxis UPI ref 631612880013. Not you? Call 18002586161"),
    ]),
    ("AD-SWIGGY", [(0, 1, "Your order from Meghana Foods is out for delivery. Track: https://swig.gy/x1")]),
]

WA_ME = "919845011223@s.whatsapp.net"
# Each chat: jid, name, group?, archived, unread, profile picture?, members (jid, name, admin), creator, messages.
# Message: (offset_min, who, type, text, extra). who: "me", "them", or a member JID.
# Types follow iOS ChatStorage.sqlite: 0 text, 1 image, 2 video, 3 audio, 4 contact, 5 location, 6 group event,
# 7 link, 8 document, 14 deleted, 15 sticker.
WA_CHATS = [
    dict(jid="919900155442@s.whatsapp.net", name="Sanjay Vendor", group=False, archived=0, unread=0, pic=True,
         msgs=[
             (0, "them", 0, "Sir, our final quote is ready. Can you check if it matches the others?", None),
             (6, "me", 0, "Send it on WhatsApp, not mail", {"status": 5}),
             (9, "them", 8, "Quote_v3_final.pdf", {"title": "Quote_v3_final.pdf", "size": 182044}),
             (30, "me", 0, "Others are at 41 lakh. Keep yours at 39.5 and you will get it", {"status": 5, "starred": 1,
                                                                                        "react": [("7.1", "919900155442@s.whatsapp.net", "👍", 31)]}),
             (31, "me", 14, None, {"status": 5}),
             (33, "them", 0, "Understood sir. Will revise tonight", {"quote": 3}),
             (34, "them", 0, "And the other matter, I will transfer tomorrow as discussed", None),
             (36, "me", 0, "Use the UPI ID I gave. Not the company account", {"status": 4}),
             (37, "me", 4, None, {"status": 4, "vcard": "R. Menon (Treasury)",
                                  "vcard_str": "BEGIN:VCARD\nVERSION:3.0\nFN:R. Menon (Treasury)\nTEL;type=CELL:+91 98110 02233\nEND:VCARD"}),
             (40, "them", 7, "Revised sheet: https://drive.example.in/quote-v3", {
                 "link": ("https://drive.example.in/quote-v3", "Quote v3 – shared folder", "Shared with you by Sanjay M")}),
             (1460, "them", 1, None, {"img": "payment", "caption": "Payment done", "react": [("7.2", None, "🙏", 1462)]}),
             (1461, "them", 1, None, {"img": "upi_ref", "thumb_only": True}),
             (1462, "me", 0, "Ok. Delete this chat", {"status": 5, "quote": 10}),
             (1463, "them", 15, None, {"img": "sticker"}),
             (1464, "them", 38, None, None),
         ]),
    dict(jid="919731044110@s.whatsapp.net", name="Ravi Kumar", group=False, archived=0, unread=2, pic=False,
         msgs=[
             (0, "them", 0, "Bro cricket on Sunday?", None),
             (3, "me", 0, "Can't, deadline", {"status": 5}),
             (5, "them", 3, None, {"duration": 14, "size": 22100}),
             (8, "me", 5, None, {"status": 4, "lat": 12.9352, "lon": 77.6245, "title": "Koramangala"}),
             (600, "them", 0, "Ok next week then", None),
             (601, "them", 0, "Also call me, urgent", None),
             (602, "them", 59, None, None),
             (603, "them", 0, "Check this before the meeting https://bit.ly/3xYz9Qk", None),
         ]),
    dict(jid="120363041122334455@g.us", name="Procurement Team", group=True, archived=0, unread=0, pic=True,
         creator="919886077665@s.whatsapp.net",
         members=[("919886077665@s.whatsapp.net", "Anita Desai", 1), ("918147012398@s.whatsapp.net", "Karthik Iyer", 0),
                  (WA_ME, None, 1)],
         msgs=[
             (-5, "919886077665@s.whatsapp.net", 6, None, {"event": 1}),
             (0, "919886077665@s.whatsapp.net", 0, "Reminder: bids close Friday 5 pm. No side communication with vendors please.",
              {"react": [("7.1", "918147012398@s.whatsapp.net", "👍", 26)]}),
             (20, "me", 0, "Noted", {"status": 5, "delivered": 2, "read": 1, "quote": 1}),
             (25, "918147012398@s.whatsapp.net", 0, "Thanks all", None),
             (30, "919886077665@s.whatsapp.net", 46, "Which vendor should we shortlist?", None),
             (32, "919886077665@s.whatsapp.net", 6, "Procurement Team 2026", {"event": 2}),
         ]),
    dict(jid="120363099887766554@g.us", name="Vendor Leads", group=True, archived=1, unread=0, pic=False,
         creator="919900155442@s.whatsapp.net",
         members=[("919900155442@s.whatsapp.net", "Sanjay Mehta", 1), (WA_ME, None, 0)],
         msgs=[
             (0, "919900155442@s.whatsapp.net", 0, "Adding you here for the next tender", None),
             (2, "me", 1, None, {"status": 5, "img": "payment", "caption": "fyi", "delivered": 1, "read": 1, "fwd": 5}),
             (5, "919900155442@s.whatsapp.net", 14, None, None),
         ]),
    dict(jid="919845000111@s.whatsapp.net", name="Mom", group=False, archived=0, unread=1, pic=False,
         msgs=[(0, "them", 0, "Call me when free", None)]),
]
WA_PUSHNAMES = {"919900155442@s.whatsapp.net": "Sanjay M", "919886077665@s.whatsapp.net": "Anita D",
                "918147012398@s.whatsapp.net": "Karthik", "919731044110@s.whatsapp.net": "Ravi"}
WA_BLOCKED = ["919811100099@s.whatsapp.net"]


def _pb_key(field, wire):
    return _pb_vint((field << 3) | wire)


def _pb_vint(n: int) -> bytes:
    out = b""
    while True:
        b, n = n & 0x7F, n >> 7
        out += bytes([b | (0x80 if n else 0)])
        if not n:
            return out


def _pb_len(field, data: bytes) -> bytes:
    return _pb_key(field, 2) + _pb_vint(len(data)) + data


def _pb_varint(field, n: int) -> bytes:
    return _pb_key(field, 0) + _pb_vint(n)


def _wa_plan():
    """Everything the synthetic WhatsApp database refers to, so the DB and the backup files agree."""
    sessions, messages, media, files, members = [], [], [], [], []
    shared = {}  # same image label -> same bytes (forwarded media)
    images = {"payment": (240, 420, 61), "upi_ref": (240, 420, 62), "sticker": (160, 160, 63)}
    pk_msg = pk_media = pk_member = 0
    for sidx, c in enumerate(WA_CHATS, start=1):
        base = T0 + 86400 * (sidx + 4)
        mem_pk = {}
        for mj, mn, admin in c.get("members", []):
            pk_member += 1
            mem_pk[mj] = pk_member
            members.append((pk_member, sidx, mj, mn, admin))
        first = None
        for i, (off, who, mtype, text, extra) in enumerate(c["msgs"]):
            extra = extra or {}
            pk_msg += 1
            ts = base + off * 60
            first = first or ts
            m = {"pk": pk_msg, "session": sidx, "sort": i, "ts": ts, "from_me": who == "me", "type": mtype, "who": who,
                 "text": text, "extra": extra, "member": mem_pk.get(who) if c["group"] and who != "me" else None,
                 "from_jid": None if who == "me" else (c["jid"] if c["group"] or who == "them" else who),
                 "media": None}
            if mtype in (1, 2, 3, 4, 5, 8, 15):
                pk_media += 1
                h = uuid.UUID(int=pk_media).hex
                ext = {1: "jpg", 2: "mp4", 3: "opus", 8: "pdf", 15: "webp"}.get(mtype)
                local = f"Media/{c['jid']}/{h[0]}/{h[1]}/{h}.{ext}" if ext else None
                thumb = f"Media/{c['jid']}/{h[0]}/{h[1]}/{h}.thumb" if mtype in (1, 2) else None
                data = None
                if mtype in (1, 15):
                    label = extra["img"]
                    if label not in shared:
                        w, hh, seed = images[label]
                        shared[label] = make_png(w, hh, seed)
                    data = shared[label]
                elif mtype == 3:
                    data = b"OggS" + bytes(random.Random(pk_media).getrandbits(8) for _ in range(extra.get("size", 2000)))
                elif mtype == 8:
                    data = b"%PDF-1.7\n% synthetic test document\n%%EOF\n"
                media.append({"pk": pk_media, "msg": pk_msg, "local": local, "thumb": thumb, "type": mtype,
                              "size": len(data) if data else extra.get("size"), "extra": extra})
                m["media"] = pk_media
                if data and local and not extra.get("thumb_only"):
                    files.append(("Message/" + local, data, ts))
                if thumb and data:
                    files.append(("Message/" + thumb, make_png(96, 168, pk_media + 300), ts))
            messages.append(m)
        chat_msgs = messages[-len(c["msgs"]):]
        for m in chat_msgs:
            x = m["extra"]
            meta = b""
            if x.get("quote") is not None:  # field 5: quoted stanza ID (WhatsApp-Chat-Exporter ios_handler.py)
                sid = f"3EB0{chat_msgs[x['quote']]['pk']:016X}".encode()
                meta += _pb_len(5, sid)
            if x.get("fwd"):  # field 17: forward count as observed by iLEAPP whatsApp.py
                meta += _pb_varint(17, x["fwd"])
            if meta:
                if m["media"] is None:
                    pk_media += 1
                    media.append({"pk": pk_media, "msg": m["pk"], "local": None, "thumb": None, "type": m["type"],
                                  "size": None, "extra": {}})
                    m["media"] = pk_media
                next(md for md in media if md["pk"] == m["media"])["meta"] = meta
            if x.get("react"):  # ZWAMESSAGEINFO.ZRECEIPTINFO field 7 (iLEAPP whatsAppExtended.py)
                entries = b""
                for shape, jid, emoji, at in x["react"]:
                    ms = int((base + at * 60) * 1000)
                    if shape == "7.1":
                        entries += _pb_len(1, _pb_len(1, f"R{m['pk']:06d}".encode()) + _pb_len(2, jid.encode())
                                           + _pb_len(3, emoji.encode()) + _pb_varint(4, ms))
                    else:
                        entries += _pb_len(2, _pb_len(1, f"R{m['pk']:06d}".encode()) + _pb_len(2, emoji.encode())
                                           + _pb_varint(3, ms))
                m["receipt"] = _pb_len(7, entries)
        last = messages[-1]
        sessions.append({"pk": sidx, "chat": c, "first": first, "last": last})
        if c.get("pic"):
            files.append((f"Media/Profile/{c['jid']}-1730000000.thumb", make_png(96, 96, sidx + 500), base))
    return {"sessions": sessions, "messages": messages, "media": media, "files": files, "members": members}


CALLS = [
    # offset_min, number, duration_s, originated, answered, provider, calltype, name
    (35, "+919900155442", 412, 1, 1, "com.apple.Telephony", 1, None),
    (1455, "919900155442@s.whatsapp.net", 96, 0, 1, "net.whatsapp.WhatsApp", 1, "Sanjay Vendor"),
    (2000, "+919845000111", 640, 0, 1, "com.apple.Telephony", 1, None),
    (2400, "+918147012398", 0, 0, 0, "com.apple.Telephony", 1, None),
    (2410, "priya.sharma@example.in", 305, 1, 1, "com.apple.FaceTime", 8, None),
]

APPS = {
    "net.whatsapp.WhatsApp": "24.21.79",
    "ph.telegra.Telegraph": "11.3",
    "org.whispersystems.signal": "7.40",
    "com.burbn.instagram": "355.0",
    "com.phonepe.PhonePeApp": "24.10.1",
    "com.google.chrome.ios": "130.0",
    "com.microsoft.Office.Outlook": "4.2440",
}


def _build_sms(con, phase, handles_map={}):
    if phase == 1:
        con.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY AUTOINCREMENT UNIQUE, id TEXT NOT NULL, country TEXT, service TEXT NOT NULL, uncanonicalized_id TEXT, person_centric_id TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, style INTEGER, state INTEGER, account_id TEXT, chat_identifier TEXT, service_name TEXT, room_name TEXT, display_name TEXT, is_archived INTEGER DEFAULT 0);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, text TEXT, handle_id INTEGER DEFAULT 0, subject TEXT, attributedBody BLOB, service TEXT, account TEXT, date INTEGER, date_read INTEGER, date_delivered INTEGER, is_delivered INTEGER DEFAULT 0, is_from_me INTEGER DEFAULT 0, is_read INTEGER DEFAULT 0, is_sent INTEGER DEFAULT 0, cache_has_attachments INTEGER DEFAULT 0, associated_message_guid TEXT, associated_message_type INTEGER DEFAULT 0, date_edited INTEGER DEFAULT 0, date_retracted INTEGER DEFAULT 0, item_type INTEGER DEFAULT 0, group_title TEXT);
        CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER, UNIQUE(chat_id, handle_id));
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER, message_date INTEGER DEFAULT 0, PRIMARY KEY (chat_id, message_id));
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, guid TEXT UNIQUE NOT NULL, created_date INTEGER DEFAULT 0, filename TEXT, uti TEXT, mime_type TEXT, transfer_state INTEGER DEFAULT 0, is_outgoing INTEGER DEFAULT 0, transfer_name TEXT, total_bytes INTEGER DEFAULT 0);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER, UNIQUE(message_id, attachment_id));
        """)
    threads =[(h, "iMessage", m) for h, m in IMESSAGE_THREADS] + [(h, "SMS", m) for h, m in SMS_THREADS]
    if phase == 2:  # newest messages live only in the WAL
        threads = [("+919845022331", "iMessage", [
            (5000, 0, "Can we talk tomorrow? Something about the vendor process is bothering me"),
            (5003, 1, "Sure. 10 am, my cabin"),
        ])]
    base = T0
    for ident, service, msgs in threads:
        h = con.execute("SELECT ROWID FROM handle WHERE id=? AND service=?", (ident, service)).fetchone()
        if h:
            hid = h[0]
        else:
            hid = con.execute("INSERT INTO handle (id, country, service, uncanonicalized_id) VALUES (?,?,?,?)",
                              (ident, "in", service, ident)).lastrowid
        c = con.execute("SELECT ROWID FROM chat WHERE chat_identifier=? AND service_name=?", (ident, service)).fetchone()
        if c:
            cid = c[0]
        else:
            cid = con.execute("INSERT INTO chat (guid, style, state, chat_identifier, service_name) VALUES (?,?,?,?,?)",
                              (f"{service};-;{ident}", 45, 3, ident, service)).lastrowid
            con.execute("INSERT OR IGNORE INTO chat_handle_join VALUES (?,?)", (cid, hid))
        for i, (off, inbound, text) in enumerate(msgs):
            ts = base + off * 60 + (0 if service == "iMessage" else 3 * 86400)
            use_ab = (i % 2 == 1)  # iOS 16+: some rows keep text only in attributedBody
            mid = con.execute(
                "INSERT INTO message (guid, text, handle_id, attributedBody, service, date, date_read, date_delivered, is_delivered, is_from_me, is_read, is_sent) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (str(_uuid4()).upper(), None if use_ab else text, hid, attributed_body(text), service,
                 _mac_ns(ts), _mac_ns(ts + 30) if inbound else 0, _mac_ns(ts + 2), 1, 0 if inbound else 1,
                 1, 0 if inbound else 1)).lastrowid
            con.execute("INSERT INTO chat_message_join VALUES (?,?,?)", (cid, mid, _mac_ns(ts)))
    if phase == 1:
        # one iMessage photo attachment
        mid = con.execute("SELECT ROWID FROM message ORDER BY ROWID LIMIT 1 OFFSET 2").fetchone()[0]
        con.execute("UPDATE message SET cache_has_attachments=1 WHERE ROWID=?", (mid,))
        aid = con.execute(
            "INSERT INTO attachment (guid, created_date, filename, uti, mime_type, transfer_name, total_bytes) VALUES (?,?,?,?,?,?,?)",
            ("at_0_" + str(_uuid4()).upper(), int(_mac(T0 + 70 * 60)),
             "~/Library/SMS/Attachments/3c/12/AB11CD22-EEFF-4411-9922-001122334455/IMG_4471.png",
             "public.png", "image/png", "IMG_4471.png", 0)).lastrowid
        con.execute("INSERT INTO message_attachment_join VALUES (?,?)", (mid, aid))
        _add_recently_deleted(con)
        # two messages written and then deleted (not via Recently Deleted): their bytes stay in the page's
        # free space, for the Recovered records page (secure_delete is off on many builds, on in some)
        con.execute("PRAGMA secure_delete=OFF")
        for k, txt in enumerate(("Send the 2 lakh to the second UPI ID this time, not the usual one",
                                 "Ok. Wiping this thread now")):
            con.execute("INSERT INTO message (guid, text, handle_id, service, date, is_from_me) VALUES (?,?,?,?,?,?)",
                        (f"DELETED-DEMO-{k}", txt, 0, "iMessage", _mac_ns(T0 + 86400 * 4 + k * 300), k))
        con.execute("DELETE FROM message WHERE guid LIKE 'DELETED-DEMO-%'")


# iMessages the user deleted (iOS 16+ "Recently Deleted"): (minutes after T0, inbound, text, deleted minutes after T0)
RECENTLY_DELETED = [
    (2960, 1, "Delete this chat after reading. Cash handed over at the usual place", 3010),
    (2962, 0, "Done. Deleting now", 3012),
]


def _add_recently_deleted(con):
    """The iOS 16+ layout: the message row stays, its chat link moves to chat_recoverable_message_join and its
    text to recoverable_message_part (a typedstream); message.text and attributedBody are empty."""
    con.executescript("""
    CREATE TABLE chat_recoverable_message_join (chat_id INTEGER REFERENCES chat (ROWID) ON DELETE CASCADE, message_id INTEGER REFERENCES message (ROWID) ON DELETE CASCADE, delete_date INTEGER, ck_sync_state INTEGER DEFAULT 0, PRIMARY KEY (chat_id, message_id), CHECK (delete_date != 0));
    CREATE TABLE recoverable_message_part (chat_id INTEGER REFERENCES chat (ROWID) ON DELETE CASCADE, message_id INTEGER REFERENCES message (ROWID) ON DELETE CASCADE, part_index INTEGER, delete_date INTEGER, part_text BLOB NOT NULL, ck_sync_state INTEGER DEFAULT 0, PRIMARY KEY (chat_id, message_id, part_index), CHECK (delete_date != 0));
    """)
    cid, hid = con.execute("SELECT c.ROWID, h.ROWID FROM chat c JOIN handle h ON h.id = c.chat_identifier "
                           "WHERE c.chat_identifier = '+919845022331' AND c.service_name = 'iMessage'").fetchone()
    for off, inbound, text, deleted in RECENTLY_DELETED:
        ts, dts = T0 + off * 60, T0 + deleted * 60
        mid = con.execute(
            "INSERT INTO message (guid, text, handle_id, attributedBody, service, date, date_read, date_delivered, "
            "is_delivered, is_from_me, is_read, is_sent) VALUES (?,NULL,?,NULL,'iMessage',?,?,?,1,?,1,?)",
            (str(_uuid4()).upper(), hid, _mac_ns(ts), _mac_ns(ts + 30) if inbound else 0, _mac_ns(ts + 2),
             0 if inbound else 1, 0 if inbound else 1)).lastrowid
        con.execute("INSERT INTO chat_recoverable_message_join VALUES (?,?,?,0)", (cid, mid, _mac_ns(dts)))
        con.execute("INSERT INTO recoverable_message_part VALUES (?,?,0,?,?,0)",
                    (cid, mid, _mac_ns(dts), attributed_body(text)))


def _build_whatsapp(con, phase):
    """A ChatStorage.sqlite with the table and column layout of current iOS WhatsApp builds."""
    con.executescript("""
    CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZARCHIVED INTEGER, ZCONTACTABID INTEGER, ZFLAGS INTEGER, ZHIDDEN INTEGER, ZMESSAGECOUNTER INTEGER, ZREMOVED INTEGER, ZSESSIONTYPE INTEGER, ZSPOTLIGHTSTATUS INTEGER, ZUNREADCOUNT INTEGER, ZGROUPINFO INTEGER, ZLASTMESSAGE INTEGER, ZPROPERTIES INTEGER, ZLASTMESSAGEDATE TIMESTAMP, ZLOCATIONSHARINGENDDATE TIMESTAMP, ZCONTACTIDENTIFIER VARCHAR, ZCONTACTJID VARCHAR, ZETAG VARCHAR, ZLASTMESSAGETEXT VARCHAR, ZPARTNERNAME VARCHAR, ZSAVEDINPUT VARCHAR);
    CREATE TABLE ZWAGROUPINFO (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZSTATE INTEGER, ZCHATSESSION INTEGER, ZLASTMESSAGEOWNER INTEGER, ZPRIMARYADMIN INTEGER, ZCREATIONDATE TIMESTAMP, ZSUBJECTTIMESTAMP TIMESTAMP, ZCREATORJID VARCHAR, ZOWNERJID VARCHAR, ZPICTUREID VARCHAR, ZPICTUREPATH VARCHAR, ZSOURCEJID VARCHAR, ZSUBJECTOWNERJID VARCHAR);
    CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZISACTIVE INTEGER, ZISADMIN INTEGER, ZSENDERKEYSENT INTEGER, ZCHATSESSION INTEGER, ZRECENTGROUPCHAT INTEGER, ZCONTACTIDENTIFIER VARCHAR, ZCONTACTNAME VARCHAR, ZFIRSTNAME VARCHAR, ZMEMBERJID VARCHAR);
    CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCHILDMESSAGESDELIVEREDCOUNT INTEGER, ZCHILDMESSAGESPLAYEDCOUNT INTEGER, ZCHILDMESSAGESREADCOUNT INTEGER, ZDATAITEMVERSION INTEGER, ZDOCID INTEGER, ZENCRETRYCOUNT INTEGER, ZFILTEREDRECIPIENTCOUNT INTEGER, ZFLAGS INTEGER, ZGROUPEVENTTYPE INTEGER, ZISFROMME INTEGER, ZMESSAGEERRORSTATUS INTEGER, ZMESSAGESTATUS INTEGER, ZMESSAGETYPE INTEGER, ZSORT INTEGER, ZSPOTLIGHTSTATUS INTEGER, ZSTARRED INTEGER, ZCHATSESSION INTEGER, ZGROUPMEMBER INTEGER, ZLASTSESSION INTEGER, ZMEDIAITEM INTEGER, ZMESSAGEINFO INTEGER, ZPARENTMESSAGE INTEGER, ZMESSAGEDATE TIMESTAMP, ZSENTDATE TIMESTAMP, ZFROMJID VARCHAR, ZMEDIASECTIONID VARCHAR, ZPHASH VARCHAR, ZPUSHNAME VARCHAR, ZSTANZAID VARCHAR, ZTEXT VARCHAR, ZTOJID VARCHAR);
    CREATE INDEX ZWAMESSAGE_ZCHATSESSION_INDEX ON ZWAMESSAGE (ZCHATSESSION);
    CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCLOUDSTATUS INTEGER, ZFILESIZE INTEGER, ZMEDIAORIGIN INTEGER, ZMOVIEDURATION INTEGER, ZMESSAGE INTEGER, ZASPECTRATIO FLOAT, ZHACCURACY FLOAT, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZMEDIAURLDATE TIMESTAMP, ZAUTHORNAME VARCHAR, ZCOLLECTIONNAME VARCHAR, ZMEDIALOCALPATH VARCHAR, ZMEDIAURL VARCHAR, ZTHUMBNAILLOCALPATH VARCHAR, ZTITLE VARCHAR, ZVCARDNAME VARCHAR, ZVCARDSTRING VARCHAR, ZXMPPTHUMBPATH VARCHAR, ZMEDIAKEY BLOB, ZMETADATA BLOB);
    CREATE TABLE ZWAMESSAGEDATAITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZINDEX INTEGER, ZMESSAGE INTEGER, ZCONTENT1 VARCHAR, ZCONTENT2 VARCHAR, ZMATCHEDTEXT VARCHAR, ZSECTIONID VARCHAR, ZSUMMARY VARCHAR, ZTITLE VARCHAR);
    CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZJID VARCHAR, ZPUSHNAME VARCHAR);
    CREATE TABLE ZWAPROFILEPICTUREITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZREQUESTDATE TIMESTAMP, ZJID VARCHAR, ZPATH VARCHAR, ZPICTUREID VARCHAR);
    CREATE TABLE ZWABLACKLISTITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZJID VARCHAR);
    """)
    plan = _wa_plan()
    by_pk = {m["pk"]: m for m in plan["messages"]}
    for sess in plan["sessions"]:
        c, last, sidx = sess["chat"], sess["last"], sess["pk"]
        n = sum(1 for m in plan["messages"] if m["session"] == sidx)
        gi = sidx if c["group"] else None
        con.execute("INSERT INTO ZWACHATSESSION (Z_PK, Z_ENT, Z_OPT, ZARCHIVED, ZHIDDEN, ZMESSAGECOUNTER, ZREMOVED, "
                    "ZSESSIONTYPE, ZUNREADCOUNT, ZGROUPINFO, ZLASTMESSAGE, ZLASTMESSAGEDATE, ZCONTACTJID, "
                    "ZLASTMESSAGETEXT, ZPARTNERNAME) VALUES (?,4,1,?,0,?,0,?,?,?,?,?,?,?,?)",
                    (sidx, c["archived"], n, 1 if c["group"] else 0, c["unread"], gi, last["pk"], _mac(last["ts"]),
                     c["jid"], last["text"], c["name"]))
        if c["group"]:
            con.execute("INSERT INTO ZWAGROUPINFO (Z_PK, Z_ENT, Z_OPT, ZSTATE, ZCHATSESSION, ZCREATIONDATE, "
                        "ZSUBJECTTIMESTAMP, ZCREATORJID, ZOWNERJID, ZPICTUREPATH, ZSUBJECTOWNERJID) "
                        "VALUES (?,5,1,0,?,?,?,?,?,?,?)",
                        (sidx, sidx, _mac(sess["first"] - 600), _mac(sess["first"] - 600), c["creator"], c["creator"],
                         f"Media/Profile/{c['jid']}-1730000000" if c.get("pic") else None, c["creator"]))
        if c.get("pic"):
            con.execute("INSERT INTO ZWAPROFILEPICTUREITEM (Z_ENT, Z_OPT, ZREQUESTDATE, ZJID, ZPATH, ZPICTUREID) "
                        "VALUES (11,1,?,?,?,'1730000000')",
                        (_mac(sess["first"]), c["jid"], f"Media/Profile/{c['jid']}-1730000000"))
    for pk, sidx, mj, mn, admin in plan["members"]:
        con.execute("INSERT INTO ZWAGROUPMEMBER (Z_PK, Z_ENT, Z_OPT, ZISACTIVE, ZISADMIN, ZCHATSESSION, ZCONTACTNAME, "
                    "ZFIRSTNAME, ZMEMBERJID) VALUES (?,9,1,1,?,?,?,?,?)",
                    (pk, admin, sidx, mn, (mn or "").split(" ")[0] or None, mj))
    for m in plan["messages"]:
        x, c = m["extra"], plan["sessions"][m["session"] - 1]["chat"]
        status = x.get("status", 5 if m["from_me"] else 0) if m["type"] != 6 else 6
        con.execute("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZCHILDMESSAGESDELIVEREDCOUNT, "
                    "ZCHILDMESSAGESREADCOUNT, ZFLAGS, ZGROUPEVENTTYPE, ZISFROMME, ZMESSAGESTATUS, ZMESSAGETYPE, ZSORT, "
                    "ZSTARRED, ZCHATSESSION, ZGROUPMEMBER, ZMEDIAITEM, ZMESSAGEDATE, ZSENTDATE, ZFROMJID, ZPUSHNAME, "
                    "ZSTANZAID, ZTEXT, ZTOJID) VALUES (?,8,1,?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (m["pk"], x.get("delivered"), x.get("read"), x.get("event"), 1 if m["from_me"] else 0, status,
                     m["type"], m["sort"], x.get("starred", 0), m["session"], m["member"], m["media"], _mac(m["ts"]),
                     _mac(m["ts"] - 2) if m["from_me"] else _mac(m["ts"] - 4), m["from_jid"],
                     None if m["from_me"] else WA_PUSHNAMES.get(c["jid"] if m["who"] == "them" else m["who"]),
                     f"3EB0{m['pk']:016X}", m["text"],
                     c["jid"] if m["from_me"] else WA_ME))
        if x.get("link"):
            url, title, summary = x["link"]
            con.execute("INSERT INTO ZWAMESSAGEDATAITEM (Z_ENT, Z_OPT, ZINDEX, ZMESSAGE, ZCONTENT1, ZMATCHEDTEXT, "
                        "ZSUMMARY, ZTITLE) VALUES (10,1,0,?,?,?,?,?)", (m["pk"], url, url, summary, title))
    for md in plan["media"]:
        x = md["extra"]
        con.execute("INSERT INTO ZWAMEDIAITEM (Z_PK, Z_ENT, Z_OPT, ZFILESIZE, ZMOVIEDURATION, ZMESSAGE, ZLATITUDE, "
                    "ZLONGITUDE, ZMEDIALOCALPATH, ZMEDIAURL, ZTITLE, ZVCARDNAME, ZVCARDSTRING, ZXMPPTHUMBPATH, ZMEDIAKEY) "
                    "VALUES (?,7,1,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (md["pk"], md["size"], x.get("duration"), md["msg"], x.get("lat"), x.get("lon"), md["local"],
                     f"https://mmg.whatsapp.net/v/t62.7118-24/{md['pk']:08d}.enc" if md["local"] else None,
                     x.get("caption") or x.get("title"), x.get("vcard"), x.get("vcard_str"), md["thumb"],
                     wa_media_key_record(md["pk"]) if md["local"] else None))
    for md in plan["media"]:
        if md.get("meta"):
            con.execute("UPDATE ZWAMEDIAITEM SET ZMETADATA = ? WHERE Z_PK = ?", (md["meta"], md["pk"]))
    con.execute("CREATE TABLE ZWAMESSAGEINFO (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZMESSAGE INTEGER, "
                "ZRECEIPTINFO BLOB)")
    for m in plan["messages"]:
        if m.get("receipt"):
            info = con.execute("INSERT INTO ZWAMESSAGEINFO (Z_ENT, Z_OPT, ZMESSAGE, ZRECEIPTINFO) VALUES (12,1,?,?)",
                               (m["pk"], m["receipt"])).lastrowid
            con.execute("UPDATE ZWAMESSAGE SET ZMESSAGEINFO = ? WHERE Z_PK = ?", (info, m["pk"]))
    for jid, name in WA_PUSHNAMES.items():
        con.execute("INSERT INTO ZWAPROFILEPUSHNAME (Z_ENT, Z_OPT, ZJID, ZPUSHNAME) VALUES (6,1,?,?)", (jid, name))
    for jid in WA_BLOCKED:
        con.execute("INSERT INTO ZWABLACKLISTITEM (Z_ENT, Z_OPT, ZJID) VALUES (3,1,?)", (jid,))
    del by_pk


WA_CALLS = [
    # offset_min after T0+7d, peer jid, duration_s, outcome, video, group jid
    (40, "919900155442@s.whatsapp.net", 184.0, 1, 0, None),
    (310, "919886077665@s.whatsapp.net", 0.0, 2, 1, None),
    (1210, "919900155442@s.whatsapp.net", 61.5, 1, 1, None),
]


def wa_media_key(pk: int) -> bytes:
    return hashlib.sha256(f"orchard-test-media-key-{pk}".encode()).digest()


def wa_media_key_record(pk: int) -> bytes:
    """ZMEDIAKEY as WhatsApp stores it on iOS: a small protobuf whose field 1 is the 32-byte media key.
    Field 2 here is an arbitrary 32-byte test value; field 3 a varint."""
    f2 = hashlib.sha256(f"orchard-test-field2-{pk}".encode()).digest()
    return b"\x0a\x20" + wa_media_key(pk) + b"\x12\x20" + f2 + b"\x18\xb9\x84\xa5\xf1\x05\x20\x00"


def _build_wa_calls(con, phase):
    """WhatsApp's own call log (CallHistory.sqlite in its app group)."""
    con.executescript("""
    CREATE TABLE ZWAAGGREGATECALLEVENT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZMISSEDREASON INTEGER, ZVIDEO INTEGER, ZFIRSTDEVICEUSED VARCHAR);
    CREATE TABLE ZWACDCALLEVENT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZBYTESRECEIVED INTEGER, ZBYTESSENT INTEGER, ZOUTCOME INTEGER, ZAGGREGATECALLEVENT INTEGER, ZDATE TIMESTAMP, ZDURATION FLOAT, ZCALLIDSTRING VARCHAR, ZGROUPCALLCREATORUSERJIDSTRING VARCHAR, ZGROUPJIDSTRING VARCHAR);
    CREATE TABLE ZWACDCALLEVENTPARTICIPANT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZOUTCOME INTEGER, Z1PARTICIPANTS INTEGER, ZJIDSTRING VARCHAR);
    """)
    for i, (off, jid, dur, outcome, video, group) in enumerate(WA_CALLS, start=1):
        ts = T0 + 86400 * 7 + off * 60
        con.execute("INSERT INTO ZWAAGGREGATECALLEVENT VALUES (?,1,1,?,?,?)", (i, 0 if outcome == 1 else 1, video, "iPhone"))
        con.execute("INSERT INTO ZWACDCALLEVENT VALUES (?,2,1,?,?,?,?,?,?,?,?,?)",
                    (i, int(dur * 9000), int(dur * 8000), outcome, i, _mac(ts), dur,
                     f"{_uuid4().hex[:16].upper()}", None, group))
        con.execute("INSERT INTO ZWACDCALLEVENTPARTICIPANT VALUES (?,3,1,?,?,?)", (i, outcome, i, jid))


def _build_wa_contacts(con, phase):
    """WhatsApp's own address book (ContactsV2.sqlite)."""
    con.executescript("""
    CREATE TABLE ZWAADDRESSBOOKCONTACT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFULLNAME VARCHAR, ZGIVENNAME VARCHAR, ZPHONENUMBER VARCHAR, ZWHATSAPPID VARCHAR, ZABOUTTEXT VARCHAR);
    """)
    for i, (first, last, phone, _email) in enumerate(PEOPLE, start=1):
        digits = "".join(ch for ch in phone if ch.isdigit())
        con.execute("INSERT INTO ZWAADDRESSBOOKCONTACT VALUES (?,1,1,?,?,?,?,?)",
                    (i, f"{first} {last}".strip(), first, phone, f"{digits}@s.whatsapp.net" if len(digits) >= 10 else None,
                     "Available" if i % 2 else "Busy at the site office"))


def _build_calls(con, phase):
    con.executescript("""
    CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZANSWERED INTEGER, ZCALLTYPE INTEGER, ZDISCONNECTED_CAUSE INTEGER, ZFACE_TIME_DATA INTEGER, ZHANDLE_TYPE INTEGER, ZNUMBER_AVAILABILITY INTEGER, ZORIGINATED INTEGER, ZREAD INTEGER, ZDATE TIMESTAMP, ZDURATION FLOAT, ZADDRESS BLOB, ZDEVICE_ID VARCHAR, ZISO_COUNTRY_CODE VARCHAR, ZLOCATION VARCHAR, ZNAME VARCHAR, ZSERVICE_PROVIDER VARCHAR, ZUNIQUE_ID VARCHAR);
    """)
    for i, (off, num, dur, orig, ans, prov, ctype, name) in enumerate(CALLS, start=1):
        ts = T0 + 86400 * 6 + off * 60
        con.execute("INSERT INTO ZCALLRECORD VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i, 2, 1, ans, ctype, 0 if ans else 6, None, 2, 0, orig, 1, _mac(ts), float(dur),
                     num.encode(), None, "in", "India" if prov == "com.apple.Telephony" else None, name, prov,
                     str(_uuid4()).upper()))


def _build_contacts(con, phase):
    con.executescript("""
    CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, First TEXT, Last TEXT, Middle TEXT, Organization TEXT, Department TEXT, Note TEXT, Kind INTEGER, Birthday TEXT, JobTitle TEXT, Nickname TEXT, CreationDate INTEGER, ModificationDate INTEGER);
    CREATE TABLE ABMultiValueLabel (value TEXT, UNIQUE(value));
    CREATE TABLE ABMultiValue (UID INTEGER PRIMARY KEY, record_id INTEGER, property INTEGER, identifier INTEGER, label INTEGER, value TEXT);
    INSERT INTO ABMultiValueLabel VALUES ('_$!<Mobile>!$_'), ('_$!<Work>!$_'), ('_$!<Home>!$_');
    """)
    orgs = {"Sanjay": "VendorWorks Pvt Ltd", "Anita": "Procurement", "Priya": "Finance"}
    for first, last, phone, email in PEOPLE:
        rid = con.execute("INSERT INTO ABPerson (First, Last, Organization, Kind, CreationDate, ModificationDate) VALUES (?,?,?,?,?,?)",
                          (first, last or None, orgs.get(first), 0, int(_mac(T0 - 86400 * 200)), int(_mac(T0 - 86400 * 3)))).lastrowid
        con.execute("INSERT INTO ABMultiValue (record_id, property, identifier, label, value) VALUES (?,?,?,?,?)",
                    (rid, 3, 0, 1, phone))
        if email:
            con.execute("INSERT INTO ABMultiValue (record_id, property, identifier, label, value) VALUES (?,?,?,?,?)",
                        (rid, 4, 0, 2, email))


WA_CHAT_DB = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite"
_UUID_RNG = [None]


def _uuid4():
    r = _UUID_RNG[0]
    return uuid.UUID(int=r.getrandbits(128), version=4) if r else uuid.uuid4()


def make_backup(dest_parent: Path | str, encrypted: bool = False, password: str = DEMO_PASSWORD,
                udid: str = DEMO_UDID, iterations=(1000, 1000), seed=None, exclude=()) -> Path:
    """Create a synthetic backup folder `<dest_parent>/<udid>` and return its path.

    `seed` makes key material deterministic, so two builds share every unchanged file byte for byte
    (as two backups of one phone do). `exclude` leaves out "domain/path" entries, e.g. WA_CHAT_DB to
    imitate WhatsApp keeping its chat database out of the backup.
    """
    root = Path(dest_parent) / udid
    root.mkdir(parents=True, exist_ok=True)
    _UUID_RNG[0] = random.Random(f"uuid|{seed}") if seed is not None else None
    b = _Builder(root, encrypted, password, iterations, seed=seed, exclude=exclude)

    b.add_sqlite("HomeDomain", "Library/SMS/sms.db", _build_sms, keep_wal=True)
    b.add_sqlite("HomeDomain", "Library/AddressBook/AddressBook.sqlitedb", _build_contacts)
    if encrypted:  # Apple only includes call history in encrypted backups
        b.add_sqlite("HomeDomain", "Library/CallHistoryDB/CallHistory.storedata", _build_calls)
    b.add_file("HomeDomain", "Library/Preferences/com.apple.springboard.plist",
               plistlib.dumps({"SBShowBatteryPercentage": True}, fmt=plistlib.FMT_BINARY))
    b.add_file("MediaDomain", "Library/SMS/Attachments/3c/12/AB11CD22-EEFF-4411-9922-001122334455/IMG_4471.png",
               make_png(seed=7), T0 + 70 * 60)
    for n in (1, 2):
        b.add_file("CameraRollDomain", f"Media/DCIM/100APPLE/IMG_00{n}1.PNG", make_png(seed=n + 20), T0 + n * 86400)

    wa_group = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
    b.add_sqlite(wa_group, "ChatStorage.sqlite", _build_whatsapp)
    # media, thumbnails and profile pictures referenced by the WhatsApp database
    for rel, data, ts in _wa_plan()["files"]:
        b.add_file(wa_group, rel, data, ts)
    b.add_file("AppDomain-net.whatsapp.WhatsApp", "Library/Preferences/net.whatsapp.WhatsApp.plist",
               plistlib.dumps({"OwnJabberID": WA_ME}, fmt=plistlib.FMT_BINARY))
    b.add_sqlite(wa_group, "CallHistory.sqlite", _build_wa_calls)
    b.add_sqlite(wa_group, "ContactsV2.sqlite", _build_wa_contacts)
    b.add_file(wa_group, "Library/Preferences/group.net.whatsapp.WhatsApp.shared.plist",
               plistlib.dumps({"OwnJabberID": WA_ME, "LastKnownPushName": "Ravi", "ChatBackupFrequency": 2},
                              fmt=plistlib.FMT_BINARY))
    # a photo still on the phone whose message is gone (no row in ZWAMEDIAITEM points to it)
    b.add_file(wa_group, "Message/Media/919900155442@s.whatsapp.net/7/3/7f3c1e9a-2b44-4c10-9d0e-5a1b2c3d4e5f.jpg",
               make_png(seed=91), T0 + 86400 * 5)
    b.add_file(wa_group, "Library/Stickers/Recents/a91c.webp", make_png(seed=92), T0 + 86400 * 4)
    # Telegram: app shell only — its message store is excluded from backups
    b.add_file("AppDomain-ph.telegra.Telegraph", "Library/Preferences/ph.telegra.Telegraph.plist",
               plistlib.dumps({"kCFPreferencesVersion": 1}, fmt=plistlib.FMT_BINARY))
    # Signal: nothing at all is backed up
    b.add_file("AppDomain-com.burbn.instagram", "Library/Preferences/com.burbn.instagram.plist",
               plistlib.dumps({"last-logged-in-username": "demo.user"}, fmt=plistlib.FMT_BINARY))
    b.add_file("AppDomain-com.phonepe.PhonePeApp", "Documents/app_state.json", b'{"lastLogin":"2026-11-10T08:22:00Z"}')
    b.add_file("AppDomain-com.phonepe.PhonePeApp", "Library/Preferences/com.phonepe.PhonePeApp.plist",
               plistlib.dumps({"onboarded": True}, fmt=plistlib.FMT_BINARY))

    def _chrome(con, phase):
        con.executescript("CREATE TABLE urls (id INTEGER PRIMARY KEY, url TEXT, title TEXT, visit_count INTEGER, last_visit_time INTEGER);"
                          "INSERT INTO urls VALUES (1,'https://www.example.in/tenders/2026','Tenders 2026',3,13377000000000000);")
    b.add_sqlite("AppDomain-com.google.chrome.ios", "Library/Application Support/Google/Chrome/Default/History", _chrome)
    b.add_file("AppDomain-com.microsoft.Office.Outlook", "Library/Preferences/com.microsoft.Office.Outlook.plist",
               plistlib.dumps({"accounts": 1}, fmt=plistlib.FMT_BINARY))
    add_ios_artifacts(b, encrypted)
    from .synthetic_forensics import add_forensic_fixtures  # spyware-check and keychain fixtures
    add_forensic_fixtures(b, encrypted)

    return finish_backup(b, root, udid, encrypted)


def finish_backup(b: "_Builder", root: Path, udid: str, encrypted: bool) -> Path:
    """Write Manifest.db and the backup's plists; return the backup folder."""
    manifest_key = b.finish_manifest_db()
    now = dt.datetime(2026, 11, 18, 10, 30, tzinfo=dt.timezone.utc)
    dev = DEMO_DEVICE
    info = {
        "Build Version": dev["BuildVersion"], "Device Name": dev["DeviceName"], "Display Name": dev["DeviceName"],
        "GUID": _uuid4().hex.upper(), "ICCID": dev["ICCID"], "IMEI": dev["IMEI"],
        "Installed Applications": list(APPS), "Last Backup Date": now.replace(tzinfo=None),
        "Phone Number": dev["PhoneNumber"], "Product Name": dev["ProductName"],
        "Product Type": dev["ProductType"], "Product Version": dev["ProductVersion"],
        "Serial Number": dev["SerialNumber"], "Target Identifier": udid, "Target Type": "Device",
        "Unique Identifier": udid, "iTunes Version": "12.13.4",
    }
    manifest = {
        "Version": "10.0", "SystemDomainsVersion": "24.0", "Date": now.replace(tzinfo=None),
        "IsEncrypted": encrypted, "WasPasscodeSet": True,
        "Lockdown": {"BuildVersion": dev["BuildVersion"], "DeviceName": dev["DeviceName"],
                     "ProductType": dev["ProductType"], "ProductVersion": dev["ProductVersion"],
                     "SerialNumber": dev["SerialNumber"], "UniqueDeviceID": udid},
        "Applications": {bid: {"CFBundleIdentifier": bid, "CFBundleVersion": ver,
                               "ContainerContentClass": "Data/Application",
                               "Path": f"/private/var/containers/Bundle/Application/{_uuid4()}/App.app"}
                         for bid, ver in APPS.items()},
    }
    if encrypted:
        manifest["BackupKeyBag"] = b.keybag()
        manifest["ManifestKey"] = manifest_key
    else:
        manifest["BackupKeyBag"] = crypto.build_tlv([(b"VERS", 4), (b"TYPE", 1), (b"UUID", _uuid4().bytes)])
    status = {"BackupState": "new", "Date": now.replace(tzinfo=None), "IsFullBackup": True,
              "SnapshotState": "finished", "UUID": str(_uuid4()).upper(), "Version": "3.3"}
    for name, obj in (("Info.plist", info), ("Manifest.plist", manifest), ("Status.plist", status)):
        with open(root / name, "wb") as f:
            plistlib.dump(obj, f, fmt=plistlib.FMT_XML if name == "Info.plist" else plistlib.FMT_BINARY)
    return root


def simulate_incremental(target_root: Path | str, encrypted: bool, password: str, udid: str, seed,
                         filter_callback=None, progress=None, exclude=()) -> dict:
    """Do to `target_root` what a phone's incremental backup does, for tests and the demo device.

    Builds the phone's current state (`seed`, minus `exclude`) and sends only the files that differ
    from the folder: each one goes through `filter_callback` and is then written with
    ``open(path, "wb")``, exactly as pymobiledevice3's device link writes received files.
    """
    target_root = Path(target_root)
    tmp = Path(tempfile.mkdtemp(prefix="orchard-phone-"))
    now = make_backup(tmp, encrypted=encrypted, password=password, udid=udid, seed=seed, exclude=exclude)
    files = [p for p in now.rglob("*") if p.is_file()]
    sent = []
    for i, p in enumerate(files):
        rel = p.relative_to(now)
        dst = target_root / rel
        data = p.read_bytes()
        if dst.exists() and dst.read_bytes() == data:
            continue
        name = f"{udid}/{rel.as_posix()}"
        if filter_callback is not None:
            filter_callback(type("BackupFile", (), {"file_name": name, "device_name": rel.as_posix()})())
        dst.parent.mkdir(parents=True, exist_ok=True)
        with open(dst, "wb") as f:  # the device link's write
            f.write(data)
        sent.append(rel.as_posix())
        if progress:
            progress(100 * (i + 1) / len(files))
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return {"sent": sent, "total": len(files)}


# ------------------------------------------------- other iOS artifacts (Safari, Notes, Photos, ...)
# Table and column layouts follow the iLEAPP modules each parser cites (github.com/abrignoni/iLEAPP).
SAFARI_VISITS = [
    # offset_min after T0+3d, url, title, origin
    (0, "https://eproc.example.gov.in/tenders/2026-14", "Tender 2026/14 – Supply of network equipment", 0),
    (3, "https://eproc.example.gov.in/tenders/2026-14/bids", "Bids received – Tender 2026/14", 0),
    (55, "https://www.google.com/search?q=upi+daily+transfer+limit+hdfc", "upi daily transfer limit hdfc - Google Search", 0),
    (57, "https://www.hdfcbank.example/personal/pay/upi-limits", "UPI limits | HDFC Bank", 0),
    (1440, "https://www.google.com/search?q=how+to+permanently+delete+whatsapp+chat+iphone",
     "how to permanently delete whatsapp chat iphone - Google Search", 0),
    (1442, "https://faq.whatsapp.example/how-to-delete-chats", "How to delete chats | WhatsApp Help Center", 0),
    (1501, "http://vendorworks.example.in/", None, 0),               # redirected to https
    (1501.02, "https://vendorworks.example.in/", "VendorWorks Pvt Ltd – Network solutions", 0),
    (2880, "https://www.google.com/maps/place/Meghana+Foods+Koramangala", "Meghana Foods – Google Maps", 1),
]


def _build_safari_history(con, phase):
    con.executescript("""
    CREATE TABLE history_items (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, domain_expansion TEXT NULL, visit_count INTEGER NOT NULL, daily_visit_counts BLOB NOT NULL, weekly_visit_counts BLOB NULL, autocomplete_triggers BLOB NULL, should_recompute_derived_visit_counts INTEGER NOT NULL, visit_count_score INTEGER NOT NULL, status_code INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE history_visits (id INTEGER PRIMARY KEY AUTOINCREMENT, history_item INTEGER NOT NULL REFERENCES history_items(id) ON DELETE CASCADE, visit_time REAL NOT NULL, title TEXT NULL, load_successful BOOLEAN NOT NULL DEFAULT 1, http_non_get BOOLEAN NOT NULL DEFAULT 0, synthesized BOOLEAN NOT NULL DEFAULT 0, redirect_source INTEGER NULL UNIQUE REFERENCES history_visits(id) ON DELETE CASCADE, redirect_destination INTEGER NULL UNIQUE REFERENCES history_visits(id) ON DELETE CASCADE, origin INTEGER NOT NULL DEFAULT 0, generation INTEGER NOT NULL DEFAULT 0, attributes INTEGER NOT NULL DEFAULT 0, score INTEGER NOT NULL DEFAULT 0);
    """)
    for off, url, title, origin in SAFARI_VISITS:
        host = url.split("/")[2]
        con.execute("INSERT OR IGNORE INTO history_items (url, domain_expansion, visit_count, daily_visit_counts, "
                    "should_recompute_derived_visit_counts, visit_count_score) VALUES (?,?,0,x'',0,0)",
                    (url, host.replace("www.", "").split(".")[0]))
        item = con.execute("SELECT id FROM history_items WHERE url=?", (url,)).fetchone()[0]
        con.execute("UPDATE history_items SET visit_count = visit_count + 1 WHERE id=?", (item,))
        con.execute("INSERT INTO history_visits (history_item, visit_time, title, origin) VALUES (?,?,?,?)",
                    (item, _mac(T0 + 3 * 86400 + off * 60), title, origin))
    # the http visit was redirected to the https one
    con.execute("UPDATE history_visits SET redirect_destination=8, load_successful=0 WHERE id=7")
    con.execute("UPDATE history_visits SET redirect_source=7 WHERE id=8")


def _build_safari_bookmarks(con, phase):
    con.executescript("""
    CREATE TABLE bookmarks (id INTEGER PRIMARY KEY AUTOINCREMENT, special_id INTEGER DEFAULT 0, parent INTEGER, type INTEGER, title TEXT, url TEXT, num_children INTEGER DEFAULT 0, editable INTEGER DEFAULT 1, deletable INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0, hidden_ancestor_count INTEGER DEFAULT 0, order_index INTEGER NOT NULL, external_uuid TEXT UNIQUE, read INTEGER DEFAULT NULL, last_modified REAL DEFAULT NULL, server_id TEXT, sync_key TEXT, added INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0, extra_attributes BLOB DEFAULT NULL);
    """)
    rows = [
        (0, None, 1, "", None, 0, None),
        (1, 0, 1, "BookmarksBar", None, 0, None),
        (2, 0, 1, "BookmarksMenu", None, 1, None),
        (3, 0, 1, "com.apple.ReadingList", None, 2, None),
        (4, 1, 1, "Work", None, 0, -20),
        (5, 4, 0, "eProcurement portal", "https://eproc.example.gov.in/", 0, -20),
        (6, 4, 0, "VendorWorks Pvt Ltd", "https://vendorworks.example.in/", 1, 2),
        (7, 1, 0, "HDFC NetBanking", "https://netbanking.hdfcbank.example/", 1, -40),
        (8, 3, 0, "How to delete chats | WhatsApp Help Center", "https://faq.whatsapp.example/how-to-delete-chats", 0, 4),
    ]
    for i, parent, typ, title, url, order, mod_day in rows:
        con.execute("INSERT INTO bookmarks (id, parent, type, title, url, order_index, external_uuid, last_modified) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (i, parent, typ, title, url, order, str(uuid.UUID(int=0xB00C0000 + i)).upper(),
                     _mac(T0 + mod_day * 86400) if mod_day is not None else None))


def _build_safari_tabs(con, phase):
    """SafariTabs.db (iOS 15+): tabs are rows of its bookmarks table under a tab group row."""
    con.executescript("""
    CREATE TABLE bookmarks (id INTEGER PRIMARY KEY AUTOINCREMENT, special_id INTEGER DEFAULT 0, parent INTEGER, type INTEGER, subtype INTEGER DEFAULT 0, title TEXT, url TEXT, num_children INTEGER DEFAULT 0, editable INTEGER DEFAULT 1, deletable INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0, order_index INTEGER NOT NULL, external_uuid TEXT UNIQUE, read INTEGER DEFAULT NULL, last_modified REAL DEFAULT NULL, server_id TEXT, sync_key TEXT, added INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0, extra_attributes BLOB DEFAULT NULL, local_attributes BLOB DEFAULT NULL, date_closed REAL DEFAULT NULL);
    """)
    when = lambda m: dt.datetime.fromtimestamp(T0 + 4 * 86400 + m * 60, dt.timezone.utc).replace(tzinfo=None)  # noqa: E731
    con.execute("INSERT INTO bookmarks (id, parent, type, title, order_index, external_uuid) VALUES (1, 0, 1, 'Local', 0, 'LocalProfile')")
    con.execute("INSERT INTO bookmarks (id, parent, type, title, order_index, external_uuid) VALUES (2, 0, 1, 'Tender', 1, ?)",
                (str(uuid.UUID(int=0x7AB60002)).upper(),))
    tabs = [
        (10, 2, "Bids received – Tender 2026/14", "https://eproc.example.gov.in/tenders/2026-14/bids", 30, None),
        (11, 1, "UPI limits | HDFC Bank", "https://www.hdfcbank.example/personal/pay/upi-limits", 95, None),
        (12, 1, "How to delete chats | WhatsApp Help Center", "https://faq.whatsapp.example/how-to-delete-chats", 1445, 1450),
    ]
    for i, parent, title, url, viewed, closed in tabs:
        extra = plistlib.dumps({"DateLastViewed": when(viewed)}, fmt=plistlib.FMT_BINARY)
        local = plistlib.dumps({"LastVisitTime": when(viewed - 1), "OpenedFromLink": False, "TabIndex": i - 10},
                               fmt=plistlib.FMT_BINARY)
        con.execute("INSERT INTO bookmarks (id, parent, type, title, url, order_index, external_uuid, last_modified, "
                    "extra_attributes, local_attributes, date_closed) VALUES (?,?,0,?,?,?,?,?,?,?,?)",
                    (i, parent, title, url, i, str(uuid.UUID(int=0x7AB60000 + i)).upper(),
                     _mac(T0 + 4 * 86400 + viewed * 60), extra, local,
                     _mac(T0 + 4 * 86400 + closed * 60) if closed else None))


def _build_cloud_tabs(con, phase):
    con.executescript("""
    CREATE TABLE cloud_tab_devices (system_fields BLOB NOT NULL, device_uuid TEXT PRIMARY KEY, device_name TEXT, has_duplicate_device_name BOOLEAN DEFAULT 0, is_ephemeral_device BOOLEAN DEFAULT 0, last_modified REAL DEFAULT 0);
    CREATE TABLE cloud_tabs (system_fields BLOB NOT NULL, tab_uuid TEXT PRIMARY KEY, device_uuid TEXT NOT NULL REFERENCES cloud_tab_devices(device_uuid) ON DELETE CASCADE, position BLOB NOT NULL, title TEXT, url TEXT NOT NULL, is_showing_reader BOOLEAN DEFAULT 0, is_pinned BOOLEAN DEFAULT 0, reader_scroll_position_page_index INTEGER DEFAULT 0, scene_id TEXT);
    """)
    dev = str(uuid.UUID(int=0xC10D0001)).upper()
    con.execute("INSERT INTO cloud_tab_devices (system_fields, device_uuid, device_name) VALUES (x'', ?, 'R. Nair’s MacBook Air')", (dev,))
    con.execute("INSERT INTO cloud_tabs (system_fields, tab_uuid, device_uuid, position, title, url) VALUES (x'', ?, ?, x'', ?, ?)",
                (str(uuid.UUID(int=0xC10D0101)).upper(), dev, "Quote_v3_final – shared folder",
                 "https://drive.example.in/quote-v3"))


def note_body(text: str) -> bytes:
    """ZICNOTEDATA.ZDATA as Notes stores it: gzip of a protobuf whose field 2 > 3 > 2 is the text."""
    def vint(n):
        out = bytearray()
        while True:
            b = n & 0x7F
            n >>= 7
            out.append(b | (0x80 if n else 0))
            if not n:
                return bytes(out)

    def ld(num, payload):
        return vint(num << 3 | 2) + vint(len(payload)) + payload
    raw = text.encode("utf-8")
    note = ld(2, raw) + ld(5, b"\x08" + vint(len(text)))           # text, one attribute run
    doc = b"\x08\x00" + b"\x10\x00" + ld(3, note)
    import gzip
    return gzip.compress(b"\x08\x00" + ld(2, doc), mtime=0)


NOTES_ACCOUNT_DIR = "Accounts/4C1F2A7E-9B3D-4E61-8A2F-0D5E6B7C8A91"
NOTE_MEDIA_ID = "8F1C2D3E-4A5B-4C6D-8E7F-901A2B3C4D5E"
NOTES = [
    # pk, folder pk, title, text, created day, modified min after created, locked, marked for deletion, pinned
    (10, 4, "Vendor shortlist", "Vendor shortlist – tender 2026/14\n1. VendorWorks Pvt Ltd – 39.5 L\n"
     "2. Apex Infra – 41 L\n3. Sri Lakshmi Traders – 41.2 L\nTalk to S. before Friday", 1, 2950, 0, 0, 1),
    (11, 2, "UPI IDs", "sanjay.m@okaxis\nr.menon@okhdfc (treasury)\nnot the company account", 5, 30, 0, 0, 0),
    (12, 2, "Personal", None, 6, 10, 1, 0, 0),
    (13, 3, "Old quote figures", "Earlier figures: 44 L, 43.5 L. Do not share.", 2, 60, 0, 0, 0),
    (14, 2, "Draft", "Sanjay – amount ready, will confirm by evening", 7, 5, 0, 1, 0),
]


def _build_notes(con, phase):
    con.executescript("""
    CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZISPASSWORDPROTECTED INTEGER, ZMARKEDFORDELETION INTEGER, ZISPINNED INTEGER, ZACCOUNT2 INTEGER, ZACCOUNT4 INTEGER, ZACCOUNT7 INTEGER, ZFOLDER INTEGER, ZNOTE INTEGER, ZATTACHMENT1 INTEGER, ZNOTEDATA INTEGER, ZCREATIONDATE TIMESTAMP, ZCREATIONDATE1 TIMESTAMP, ZCREATIONDATE3 TIMESTAMP, ZMODIFICATIONDATE TIMESTAMP, ZMODIFICATIONDATE1 TIMESTAMP, ZIDENTIFIER VARCHAR, ZTITLE1 VARCHAR, ZTITLE2 VARCHAR, ZSNIPPET VARCHAR, ZNAME VARCHAR, ZPASSWORDHINT VARCHAR, ZTYPEUTI VARCHAR, ZFILENAME VARCHAR, ZFILESIZE INTEGER, ZCRYPTOITERATIONCOUNT INTEGER, ZCRYPTOSALT BLOB, ZCRYPTOWRAPPEDKEY BLOB);
    CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZNOTE INTEGER, ZCRYPTOINITIALIZATIONVECTOR BLOB, ZCRYPTOTAG BLOB, ZDATA BLOB);
    """)
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, Z_ENT, Z_OPT, ZNAME, ZIDENTIFIER) VALUES (1, 14, 3, 'iCloud', ?)",
                (NOTES_ACCOUNT_DIR.split("/")[1],))
    for pk, title in ((2, "Notes"), (3, "Recently Deleted"), (4, "Work")):
        con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, Z_ENT, Z_OPT, ZTITLE2, ZACCOUNT4, ZIDENTIFIER) "
                    "VALUES (?, 15, 2, ?, 1, ?)", (pk, title, str(uuid.UUID(int=0xF0D0000 + pk)).upper()))
    for pk, folder, title, text, day, mod, locked, deleted, pinned in NOTES:
        created = T0 + day * 86400 + 3600
        con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, Z_ENT, Z_OPT, ZISPASSWORDPROTECTED, ZMARKEDFORDELETION, "
                    "ZISPINNED, ZACCOUNT7, ZFOLDER, ZNOTEDATA, ZCREATIONDATE3, ZMODIFICATIONDATE1, ZIDENTIFIER, ZTITLE1, "
                    "ZSNIPPET, ZPASSWORDHINT, ZCRYPTOITERATIONCOUNT, ZCRYPTOSALT, ZCRYPTOWRAPPEDKEY) "
                    "VALUES (?, 12, 5, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (pk, locked, deleted, pinned, folder, pk + 100, _mac(created), _mac(created + mod * 60),
                     str(uuid.UUID(int=0x0E0E0000 + pk)).upper(), title,
                     None if locked else text.split("\n")[1 if "\n" in text else 0][:60],
                     "usual" if locked else None, 20000 if locked else None,
                     hashlib.sha256(b"salt%d" % pk).digest()[:16] if locked else None,
                     hashlib.sha256(b"key%d" % pk).digest()[:24] if locked else None))
        # a locked note's ZDATA is ciphertext; stand-in bytes that are not gzip
        data = hashlib.sha256(b"locked-note").digest() * 4 if locked else note_body(text)
        con.execute("INSERT INTO ZICNOTEDATA (Z_PK, Z_ENT, Z_OPT, ZNOTE, ZDATA) VALUES (?, 19, 1, ?, ?)",
                    (pk + 100, pk, data))
    # one picture attached to the shortlist note: attachment row (ZNOTE) and its media row (ZATTACHMENT1)
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, Z_ENT, Z_OPT, ZNOTE, ZTYPEUTI, ZIDENTIFIER, ZCREATIONDATE, "
                "ZMODIFICATIONDATE) VALUES (20, 5, 2, 10, 'public.png', ?, ?, ?)",
                (str(uuid.UUID(int=0xA7700020)).upper(), _mac(T0 + 86400 + 3700), _mac(T0 + 86400 + 3700)))
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, Z_ENT, Z_OPT, ZATTACHMENT1, ZFILENAME, ZIDENTIFIER, ZFILESIZE) "
                "VALUES (21, 11, 1, 20, 'Bid sheet.png', ?, ?)", (NOTE_MEDIA_ID, len(make_png(200, 140, 71))))


PHOTO_ASSETS = [
    # pk, file, directory, kind, day, lat, lon, hidden, trashed, favorite, w, h, original name, duration
    (1, "IMG_0011.PNG", "DCIM/100APPLE", 0, 1, 12.9716, 77.5946, 0, 0, 1, 320, 200, "IMG_0011.PNG", 0),
    (2, "IMG_0021.PNG", "DCIM/100APPLE", 0, 2, 12.9352, 77.6245, 1, 0, 0, 320, 200, "IMG_0021.PNG", 0),
    (3, "IMG_0034.MOV", "DCIM/100APPLE", 1, 6, 12.9352, 77.6245, 0, 1, 0, 1920, 1080, "IMG_0034.MOV", 41.2),
    (4, "IMG_0040.HEIC", "DCIM/100APPLE", 0, 7, -180.0, -180.0, 0, 0, 0, 4032, 3024, "IMG_0040.HEIC", 0),
    (5, "IMG_0052.JPG", "DCIM/100APPLE", 0, 8, -180.0, -180.0, 0, 0, 0, 1280, 960,
     "WhatsApp Image 2026-09-10 at 10.21.33.jpeg", 0),
]


def _build_photos(con, phase):
    con.executescript("""
    CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFAVORITE INTEGER, ZHIDDEN INTEGER, ZKIND INTEGER, ZKINDSUBTYPE INTEGER, ZTRASHEDSTATE INTEGER, ZVISIBILITYSTATE INTEGER, ZSAVEDASSETTYPE INTEGER, ZHEIGHT INTEGER, ZWIDTH INTEGER, ZADDITIONALATTRIBUTES INTEGER, ZADDEDDATE TIMESTAMP, ZDATECREATED TIMESTAMP, ZDURATION FLOAT, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZMODIFICATIONDATE TIMESTAMP, ZTRASHEDDATE TIMESTAMP, ZDIRECTORY VARCHAR, ZFILENAME VARCHAR, ZUNIFORMTYPEIDENTIFIER VARCHAR, ZUUID VARCHAR);
    CREATE TABLE ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZASSET INTEGER, ZORIGINALFILESIZE INTEGER, ZORIGINALHEIGHT INTEGER, ZORIGINALWIDTH INTEGER, ZEXIFTIMESTAMPSTRING VARCHAR, ZORIGINALFILENAME VARCHAR, ZTIMEZONENAME VARCHAR, ZIMPORTEDBYBUNDLEIDENTIFIER VARCHAR);
    """)
    utis = {"PNG": "public.png", "MOV": "com.apple.quicktime-movie", "HEIC": "public.heic", "JPG": "public.jpeg"}
    for pk, name, folder, kind, day, lat, lon, hidden, trashed, fav, w, h, orig, duration in PHOTO_ASSETS:
        ts = T0 + day * 86400 + 1800
        con.execute("INSERT INTO ZASSET VALUES (?, 3, 4, ?, ?, ?, 0, ?, 0, 3, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (pk, fav, hidden, kind, trashed, h, w, pk + 100, _mac(ts + 60), _mac(ts), duration, lat, lon,
                     _mac(ts + 120), _mac(ts + 86400) if trashed else None, folder, name,
                     utis[name.rsplit(".", 1)[1]], str(uuid.UUID(int=0x9A0000 + pk)).upper()))
        con.execute("INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (?, 1, 1, ?, ?, ?, ?, ?, ?, 'Asia/Kolkata', ?)",
                    (pk + 100, pk, w * h // 3, h, w,
                     dt.datetime.fromtimestamp(ts + 19800, dt.timezone.utc).strftime("%Y:%m:%d %H:%M:%S"), orig,
                     "net.whatsapp.WhatsApp" if orig.startswith("WhatsApp") else None))


def _build_calendar(con, phase):
    con.executescript("""
    CREATE TABLE Store (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, type INTEGER, external_id TEXT);
    CREATE TABLE Calendar (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, store_id INTEGER, title TEXT, color TEXT, sharing_status INTEGER DEFAULT 0, notes TEXT);
    CREATE TABLE Location (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, address TEXT, latitude REAL, longitude REAL, item_owner_id INTEGER);
    CREATE TABLE Identity (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, display_name TEXT, address TEXT, first_name TEXT, last_name TEXT);
    CREATE TABLE Participant (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, entity_type INTEGER, type INTEGER, status INTEGER, pending_status INTEGER, role INTEGER, identity_id INTEGER, owner_id INTEGER, external_rep BLOB, UUID TEXT, email TEXT, phone_number TEXT, is_self INTEGER);
    CREATE TABLE CalendarItem (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, summary TEXT, location_id INTEGER, description TEXT, start_date REAL, start_tz TEXT, end_date REAL, all_day INTEGER, calendar_id INTEGER, orig_item_id INTEGER, orig_date REAL, organizer_id INTEGER, url TEXT, creation_date REAL, last_modified REAL, has_attendees INTEGER, status INTEGER, availability INTEGER, calendar_scale TEXT, unique_identifier TEXT);
    INSERT INTO Store (name, type) VALUES ('iCloud', 2), ('Default', 0);
    INSERT INTO Calendar (store_id, title, color) VALUES (1, 'Work', '#1BADF8'), (1, 'Home', '#63DA38');
    INSERT INTO Location (title, address, latitude, longitude) VALUES ('Meghana Foods', '124, 80 Feet Rd, Koramangala, Bengaluru', 12.9352, 77.6245);
    INSERT INTO Identity (display_name, address) VALUES ('Anita Desai', 'mailto:anita.desai@example.in'), ('Priya Sharma', 'mailto:priya.sharma@example.in');
    """)
    ev = [
        # summary, description, start (h after T0), duration h, all day, calendar, location, organizer, attendees, created (h)
        ("Tender 2026/14 – bid review", "Committee review of the three bids. No vendor contact.", 2, 1, 0, 1, None,
         "anita.desai@example.in", ["priya.sharma@example.in"], -48),
        ("Lunch – S.M.", None, 125, 1.5, 0, 1, 1, None, [], 100),
        ("Bids close", "Tender 2026/14, 5 pm", 63, 24, 1, 1, None, None, [], -200),   # all day: midnight, floating
        ("Amma's appointment", None, 170, 1, 0, 2, None, None, [], 150),
    ]
    for i, (summary, desc, start_h, dur_h, all_day, cal, loc, org, att, created_h) in enumerate(ev, start=1):
        start = T0 + start_h * 3600
        org_id = None
        if org:
            org_id = con.execute("INSERT INTO Participant (entity_type, type, status, role, identity_id, email) "
                                 "VALUES (8, 1, 0, 1, 1, ?)", (org,)).lastrowid
        con.execute("INSERT INTO CalendarItem (ROWID, summary, location_id, description, start_date, start_tz, end_date, "
                    "all_day, calendar_id, organizer_id, creation_date, last_modified, has_attendees, status, "
                    "availability, calendar_scale, unique_identifier) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (i, summary, loc, desc, _mac(start), "_float" if all_day else "Asia/Kolkata",
                     _mac(start + dur_h * 3600), all_day, cal, org_id, _mac(T0 + created_h * 3600),
                     _mac(T0 + created_h * 3600 + 600), 1 if att else 0, 0, 0, None,
                     str(uuid.UUID(int=0xCA100000 + i)).upper()))
        for email in att:
            con.execute("INSERT INTO Participant (entity_type, type, status, role, identity_id, owner_id, email) "
                        "VALUES (7, 1, 2, 1, 2, ?, ?)", (i, email))


def _build_reminders(con, phase):
    con.executescript("""
    CREATE TABLE ZREMCDBASELIST (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZMARKEDFORDELETION INTEGER, ZNAME VARCHAR, ZCKIDENTIFIER VARCHAR);
    CREATE TABLE ZREMCDREMINDER (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCOMPLETED INTEGER, ZFLAGGED INTEGER, ZMARKEDFORDELETION INTEGER, ZPRIORITY INTEGER, ZLIST INTEGER, ZCOMPLETIONDATE TIMESTAMP, ZCREATIONDATE TIMESTAMP, ZDUEDATE TIMESTAMP, ZLASTMODIFIEDDATE TIMESTAMP, ZNOTES VARCHAR, ZTITLE VARCHAR, ZCKIDENTIFIER VARCHAR);
    INSERT INTO ZREMCDBASELIST VALUES (1, 30, 1, 0, 'Reminders', NULL), (2, 30, 1, 0, 'Office', NULL);
    """)
    rows = [
        # title, notes, list, created h, due h, completed h, flagged, marked for deletion
        ("Send shortlist to finance", "Before Friday 5 pm", 2, 1, 50, 48, 0, 0),
        ("Call Sanjay about revised quote", None, 2, 26, 30, 29, 0, 0),
        ("Transfer to R. Menon", "UPI, not company account", 1, 34, 48, None, 1, 0),
        ("Clear chats", None, 1, 60, None, None, 0, 1),
    ]
    for i, (title, notes, lst, c, due, done, flag, gone) in enumerate(rows, start=1):
        con.execute("INSERT INTO ZREMCDREMINDER VALUES (?, 31, 2, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (i, 1 if done else 0, flag, gone, lst, _mac(T0 + done * 3600) if done else None,
                     _mac(T0 + c * 3600), _mac(T0 + due * 3600) if due else None,
                     _mac(T0 + (done or c) * 3600 + 60), notes, title, str(uuid.UUID(int=0x2E300000 + i)).upper()))


def _build_voicemail(con, phase):
    con.executescript("""
    CREATE TABLE voicemail (ROWID INTEGER PRIMARY KEY AUTOINCREMENT, remote_uid INTEGER, date INTEGER, token TEXT, sender TEXT, callback_num TEXT, duration INTEGER, expiration INTEGER, trashed_date INTEGER, flags INTEGER, receiver TEXT, uuid TEXT);
    """)
    # `date` and `trashed_date` as Unix seconds (values above 978307200; see parsers/voicemail.py)
    con.execute("INSERT INTO voicemail VALUES (1, 101, ?, 'Complete', '+919900155442', '+919900155442', 23, 0, 0, 3, "
                "'+919845011223', ?)", (int(T0 + 6 * 86400 + 1500 * 60), str(uuid.UUID(int=0x0F0C0001)).upper()))
    con.execute("INSERT INTO voicemail VALUES (2, 102, ?, 'Complete', '+918147012398', '+918147012398', 9, 0, ?, 75, "
                "'+919845011223', ?)", (int(T0 + 6 * 86400 + 2402 * 60), int(T0 + 9 * 86400),
                                        str(uuid.UUID(int=0x0F0C0002)).upper()))


def wifi_known_networks() -> bytes:
    when = lambda h: dt.datetime.fromtimestamp(T0 + h * 3600, dt.timezone.utc).replace(tzinfo=None)  # noqa: E731
    nets = {
        "OfficeNet-5G": dict(AddedAt=when(-900), JoinedByUserAt=when(-900), JoinedBySystemAt=when(170),
                             UpdatedAt=when(170), SupportedSecurityTypes="WPA2 Personal", AddReason="Manual",
                             __OSSpecific__={"BSSID": "a4:2b:b0:1:2c:3"}),
        "MeghanaFoods_Guest": dict(AddedAt=when(125), JoinedByUserAt=when(125), UpdatedAt=when(126),
                                   SupportedSecurityTypes="Open", Hidden=False,
                                   CaptiveProfile={"CaptiveNetwork": True,
                                                   "UserPortalURL": "http://portal.meghana.example/login"},
                                   __OSSpecific__={"BSSID": "f0:9f:c2:10:20:30"}),
        "Sanjay's iPhone": dict(AddedAt=when(150), JoinedByUserAt=when(150), UpdatedAt=when(151),
                                SupportedSecurityTypes="WPA2 Personal", Hidden=False,
                                __OSSpecific__={"BSSID": "6a:2:11:aa:bb:cc"}),
    }
    out = {f"wifi.network.ssid.{name}": {"SSID": name.encode(), **v} for name, v in nets.items()}
    return plistlib.dumps(out, fmt=plistlib.FMT_BINARY)


def _build_accounts(con, phase):
    con.executescript("""
    CREATE TABLE ZACCOUNTTYPE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZSUPPORTSAUTHENTICATION INTEGER, ZACCOUNTTYPEDESCRIPTION VARCHAR, ZIDENTIFIER VARCHAR, ZOWNINGBUNDLEID VARCHAR);
    CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZACTIVE INTEGER, ZAUTHENTICATED INTEGER, ZVISIBLE INTEGER, ZACCOUNTTYPE INTEGER, ZPARENTACCOUNT INTEGER, ZDATE TIMESTAMP, ZACCOUNTDESCRIPTION VARCHAR, ZAUTHENTICATIONTYPE VARCHAR, ZIDENTIFIER VARCHAR, ZOWNINGBUNDLEID VARCHAR, ZUSERNAME VARCHAR);
    INSERT INTO ZACCOUNTTYPE VALUES (1, 2, 1, 1, 'iCloud', 'com.apple.account.AppleAccount', NULL),
        (2, 2, 1, 1, 'Gmail', 'com.apple.account.Google', NULL),
        (3, 2, 1, 1, 'WhatsApp', 'net.whatsapp.WhatsApp.account', 'net.whatsapp.WhatsApp');
    """)
    rows = [(1, 1, -400, "iCloud", "r.nair.demo@icloud.example", None),
            (2, 2, -300, "Gmail", "r.nair.demo@gmail.example", None),
            (3, 3, -200, "WhatsApp", "+91 98450 11223", "net.whatsapp.WhatsApp")]
    for pk, typ, day, desc, user, bundle in rows:
        con.execute("INSERT INTO ZACCOUNT VALUES (?, 1, 1, 1, 1, 1, ?, NULL, ?, ?, NULL, ?, ?, ?)",
                    (pk, typ, _mac(T0 + day * 86400), desc, str(uuid.UUID(int=0xACC00000 + pk)).upper(), bundle, user))


def add_ios_artifacts(b: "_Builder", encrypted: bool) -> None:
    """Safari, Notes, Photos, Calendar, Reminders, Voicemail, Wi-Fi and Accounts in their backup locations.
    As on a real phone, Safari history and Wi-Fi settings are only in encrypted backups."""
    if encrypted:
        b.add_sqlite("HomeDomain", "Library/Safari/History.db", _build_safari_history)
        b.add_file("SystemPreferencesDomain", "com.apple.wifi.known-networks.plist", wifi_known_networks())
    b.add_sqlite("HomeDomain", "Library/Safari/Bookmarks.db", _build_safari_bookmarks)
    b.add_sqlite("HomeDomain", "Library/Safari/SafariTabs.db", _build_safari_tabs)
    b.add_sqlite("HomeDomain", "Library/Safari/CloudTabs.db", _build_cloud_tabs)
    notes = "AppDomainGroup-group.com.apple.notes"
    b.add_sqlite(notes, "NoteStore.sqlite", _build_notes)
    b.add_file(notes, f"{NOTES_ACCOUNT_DIR}/Media/{NOTE_MEDIA_ID}/Bid sheet.png", make_png(200, 140, 71), T0 + 86400)
    b.add_sqlite("CameraRollDomain", "Media/PhotoData/Photos.sqlite", _build_photos)
    b.add_sqlite("HomeDomain", "Library/Calendar/Calendar.sqlitedb", _build_calendar)
    b.add_sqlite("AppDomainGroup-group.com.apple.reminders",
                 "Container_v1/Stores/Data-6E1B2C3D-4F5A-4B6C-9D7E-8F9A0B1C2D3E.sqlite", _build_reminders)
    b.add_sqlite("HomeDomain", "Library/Voicemail/voicemail.db", _build_voicemail)
    b.add_file("HomeDomain", "Library/Voicemail/1.amr",
               b"#!AMR\n" + bytes(random.Random(77).getrandbits(8) for _ in range(1500)), T0 + 6 * 86400)
    b.add_file("HomeDomain", "Library/Voicemail/1.transcript", plistlib.dumps(
        {"transcriptionString": "Sir this is Sanjay. The amount is done as discussed. Call me back on this number.",
         "confidence": 0.82}, fmt=plistlib.FMT_BINARY), T0 + 6 * 86400)
    b.add_sqlite("HomeDomain", "Library/Accounts/Accounts3.sqlite", _build_accounts)
    from . import synthetic_device  # installed apps, permissions, data use, Bluetooth, SIM, CoreDuet, Maps, Health ...
    synthetic_device.add(b, encrypted)
