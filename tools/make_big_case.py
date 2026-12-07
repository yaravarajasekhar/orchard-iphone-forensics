"""Build a LARGE synthetic case for performance work (a big real phone, roughly).

    python tools/make_big_case.py [OUT_DIR] [--scale 1.0]

At --scale 1: ~300k WhatsApp messages in ~2,000 chats (two 50k-message chats, big groups), ~40k WhatsApp
media rows (about 60% of them with a file in the backup), ~100k SMS/iMessages, 20k contacts, 30k calls,
50k Safari visits and 30k Photos rows, on top of the normal demo backup. The backup is encrypted (call
history and Safari history are only in encrypted backups); the case gets a `.backup_password` so a dev
server opens it unlocked. Default OUT_DIR: ~/.cache/orchard-dev/perf. Prints the timings of each phase.

The demo builders in orchard/synthetic.py are wrapped for the duration of the build (their default output
is unchanged); bulk rows are appended after the demo rows, with the same tables and columns.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchard import synthetic as syn  # noqa: E402
from orchard.backup.reader import Backup  # noqa: E402
from orchard.case import SCHEMA, Case, ingest  # noqa: E402

PASSWORD = "orchard-perf"
UDID = "00008110-00PERF0BIGCASE1"
WA_GROUP = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"
DAY = 86400.0
MAC = syn.MAC_EPOCH_OFFSET  # Apple time = Unix time - MAC
SPAN = 3 * 365 * DAY  # data spread over three years before the demo data

WORDS = ("meeting tender payment invoice vendor account transfer cash amount bank ready tomorrow today tonight "
         "office site report draft final approve sanction quote rate lakh crore rupees deal call later done "
         "okay sure thanks please send share document photo video location address road station airport hotel "
         "train flight ticket booking family dinner lunch breakfast cricket match movie birthday wedding party "
         "doctor hospital medicine school college exam result project client server laptop phone number "
         "password otp code link website order delivery parcel courier receipt bill gst tax return refund "
         "sorry late traffic rain weather morning evening night weekend monday tuesday wednesday thursday "
         "friday saturday sunday urgent important confidential delete chat message forward group admin "
         "bengaluru mumbai delhi chennai hyderabad pune kolkata mysuru koramangala indiranagar whitefield").split()
NAMES = ("Aarav Vivaan Aditya Vihaan Arjun Sai Reyansh Krishna Ishaan Rohan Ananya Diya Saanvi Aadhya Myra "
         "Pari Anika Navya Kavya Riya Meera Neha Pooja Rahul Amit Suresh Ramesh Mahesh Ganesh Lakshmi Deepa "
         "Kiran Manoj Vinod Ashok Sunita Geeta Usha Rekha Farhan Imran Salma Zoya Joseph Mary Thomas Anil").split()
SURNAMES = ("Sharma Verma Iyer Rao Reddy Nair Menon Gupta Singh Kumar Patel Shah Joshi Kulkarni Desai Pillai "
            "Das Bose Sen Khan Ali D'Souza Fernandes Gowda Hegde Shetty Naidu Chopra Malhotra Kapoor").split()
DOMAINS = ("example.in news.example.com shop.example.in bank.example.co.in maps.example.com video.example.com "
           "docs.example.org tenders.example.gov.in mail.example.com bit.ly t.example.me").split()


def _text(rng: random.Random, n_min=2, n_max=18) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(rng.randint(n_min, n_max))).capitalize()


def _person(rng) -> str:
    return f"{rng.choice(NAMES)} {rng.choice(SURNAMES)}"


class Plan:
    """Who exists in the big case, shared by every builder so names, numbers and JIDs agree."""

    def __init__(self, scale: float, seed: int):
        self.scale = scale
        self.rng = random.Random(seed)
        self.n = lambda x: max(1, int(x * scale))  # noqa: E731
        rng = self.rng
        # 20k people; the first ones also have WhatsApp chats and SMS threads
        self.people = []
        seen = set()
        while len(self.people) < self.n(20_000):
            num = f"9{rng.randrange(6, 10)}{rng.randrange(10**8, 10**9)}"
            if num in seen:
                continue
            seen.add(num)
            self.people.append((rng.choice(NAMES), rng.choice(SURNAMES), "+91" + num))
        self.t_end = syn.T0 - DAY
        self.t_start = self.t_end - SPAN
        self.media_files: list = []  # (rel, data, ts) for the WhatsApp media that are in the backup

    def ts(self) -> float:
        return self.rng.uniform(self.t_start, self.t_end)


# --------------------------------------------------------------------------- WhatsApp
def add_whatsapp(con, plan: Plan):
    rng, n = plan.rng, plan.n
    base_s = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWACHATSESSION").fetchone()[0]
    base_m = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAMESSAGE").fetchone()[0]
    base_i = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAMEDIAITEM").fetchone()[0]
    base_g = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAGROUPMEMBER").fetchone()[0]
    base_gi = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAGROUPINFO").fetchone()[0]
    me = syn.WA_ME
    n_chats, n_groups = n(2000), n(150)
    people = plan.people[: n_chats * 2]
    jid_of = lambda p: p[2].lstrip("+") + "@s.whatsapp.net"  # noqa: E731
    # message budget per chat: two 50k chats (one person, one big group), one 30k group, the rest Zipf-like
    total = n(300_000)
    big = [n(50_000), n(50_000), n(30_000)]
    rest = max(0, total - sum(big))
    weights = [1.0 / (i + 1) ** 0.9 for i in range(n_chats - 3)]
    wsum = sum(weights)
    budget = big + [max(1, int(rest * w / wsum)) for w in weights]
    chats = []
    member_rows, info_rows = [], []
    gpk = base_g
    for i in range(n_chats):
        sid = base_s + 1 + i
        is_group = i == 1 or i == 2 or (i >= 3 and i % (n_chats // n_groups or 1) == 0)
        if is_group:
            jid = f"1203630{rng.randrange(10**10, 10**11)}@g.us"
            size = {1: n(500), 2: n(300)}.get(i, rng.randint(4, 60))
            mem = []
            for p in rng.sample(people, min(size, len(people))):
                gpk += 1
                mem.append((gpk, jid_of(p)))
                member_rows.append((gpk, int(rng.random() < 0.05), sid, f"{p[0]} {p[1]}", p[0], jid_of(p)))
            gpk += 1
            member_rows.append((gpk, 1, sid, None, None, me))
            info_rows.append((base_gi + len(info_rows) + 1, sid, mem[0][1]))
            chats.append({"sid": sid, "jid": jid, "group": True, "members": mem, "n": budget[i],
                          "name": f"{rng.choice(WORDS).capitalize()} {rng.choice(WORDS)} group {i}"})
        else:
            p = people[i]
            chats.append({"sid": sid, "jid": jid_of(p), "group": False, "n": budget[i],
                          "name": f"{p[0]} {p[1]}" if rng.random() < 0.6 else None})
    con.executemany("INSERT INTO ZWAGROUPMEMBER (Z_PK, Z_ENT, Z_OPT, ZISACTIVE, ZISADMIN, ZCHATSESSION, ZCONTACTNAME, "
                    "ZFIRSTNAME, ZMEMBERJID) VALUES (?,9,1,1,?,?,?,?,?)", member_rows)
    con.executemany("INSERT INTO ZWAGROUPINFO (Z_PK, Z_ENT, Z_OPT, ZSTATE, ZCHATSESSION, ZCREATIONDATE, ZSUBJECTTIMESTAMP, "
                    "ZCREATORJID, ZOWNERJID, ZSUBJECTOWNERJID) VALUES (?,5,1,0,?,?,?,?,?,?)",
                    [(pk, sid, plan.t_start - MAC, plan.t_start - MAC, cj, cj, cj) for pk, sid, cj in info_rows])
    media_quota = n(40_000)
    n_msgs = sum(c["n"] for c in chats)
    p_media = min(0.5, media_quota / max(1, n_msgs))
    pk, mpk = base_m, base_i
    msg_rows, media_rows, data_rows, info_rows2 = [], [], [], []
    sessions = []
    info_pk = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAMESSAGEINFO").fetchone()[0] \
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='ZWAMESSAGEINFO'").fetchone() else None
    for c in chats:
        # each chat lives in a random window of the three years
        t0 = plan.ts()
        span = rng.uniform(30 * DAY, min(SPAN, plan.t_end - t0 + 30 * DAY))
        times = sorted(min(plan.t_end, t0 + rng.random() * span) for _ in range(c["n"]))
        stanzas = []
        last = None
        for k, t in enumerate(times):
            pk += 1
            out = rng.random() < 0.42
            typ, text, item, member, event = 0, None, None, None, None
            r = rng.random()
            if c["group"] and r < 0.004:
                typ, event, out = 6, rng.choice((1, 2, 3, 4, 12)), False
            elif r < 0.014:
                typ = 14
            elif rng.random() < p_media:
                typ = rng.choice((1, 1, 1, 1, 2, 2, 3, 3, 8, 15, 5))
            else:
                text = _text(rng)
                if rng.random() < 0.02:
                    text += f" https://{rng.choice(DOMAINS)}/{rng.choice(WORDS)}/{rng.randrange(10**6)}"
            if typ in (1, 2, 3, 8, 15, 5):
                mpk += 1
                item = mpk
                ext = {1: "jpg", 2: "mp4", 3: "opus", 8: "pdf", 15: "webp"}.get(typ)
                h = uuid.UUID(int=rng.getrandbits(128)).hex
                local = f"Media/{c['jid']}/{h[0]}/{h[1]}/{h}.{ext}" if ext else None
                size = rng.randrange(800, 4000)
                lat = lon = None
                title = None
                if typ == 5:
                    lat, lon = 12.9 + rng.random() * 0.2, 77.5 + rng.random() * 0.2
                    title = f"{rng.choice(WORDS).capitalize()} {rng.choice(WORDS)}"
                elif typ == 8:
                    title = f"{rng.choice(WORDS)}_{rng.randrange(1000)}.pdf"
                elif typ == 1 and rng.random() < 0.2:
                    title = _text(rng, 1, 6)
                media_rows.append((item, size, pk, lat, lon, local,
                                   f"https://mmg.whatsapp.net/v/t62.7118-24/{item:08d}.enc" if local else None,
                                   title, None, None, syn.wa_media_key_record(item) if local else None))
                if local and rng.random() < 0.6:
                    head = {1: b"\xff\xd8\xff\xe0", 2: b"\x00\x00\x00\x18ftypmp42", 3: b"OggS", 8: b"%PDF-1.7\n",
                            15: b"RIFF\x00\x00\x00\x00WEBP"}[typ]
                    plan.media_files.append(("Message/" + local, head + rng.randbytes(size - len(head)), t))
            if c["group"] and not out:
                member = rng.choice(c["members"])[0]
            stanza = f"3EB0{pk:016X}"
            stanzas.append(stanza)
            if typ == 0 and k > 5 and rng.random() < 0.015:  # a reply: ZMETADATA field 5 on a media row
                mpk += 1
                media_rows.append((mpk, None, pk, None, None, None, None, None,
                                   syn._pb_len(5, rng.choice(stanzas[-50:-1]).encode()), None, None))
                item = mpk
            minfo = None
            if info_pk is not None and typ == 0 and rng.random() < 0.003:
                info_pk += 1
                minfo = info_pk
                ms = int(t * 1000) + 60000
                entry = syn._pb_len(2, syn._pb_len(1, f"R{pk:06d}".encode()) + syn._pb_len(2, "👍".encode())
                                    + syn._pb_varint(3, ms))
                info_rows2.append((info_pk, pk, syn._pb_len(7, entry)))
            if typ == 0 and text and "https://" in text and rng.random() < 0.4:
                url = text.rsplit(" ", 1)[-1]
                data_rows.append((pk, url, url, _text(rng, 3, 10), _text(rng, 2, 5)))
            msg_rows.append((pk, event, int(out), (5 if out else 0) if typ != 6 else 6, typ, k,
                             int(rng.random() < 0.003), c["sid"], member, item, t - MAC,
                             t - MAC - 2, None if out else c["jid"],
                             None if out or rng.random() < 0.7 else rng.choice(NAMES), stanza, text,
                             c["jid"] if out else me, minfo))
            last = (pk, t, text)
            if len(msg_rows) >= 50_000:
                _flush_wa(con, msg_rows, media_rows, data_rows, info_rows2)
        if last:
            sessions.append((c["sid"], int(rng.random() < 0.05), c["n"], 1 if c["group"] else 0,
                             rng.choice((0, 0, 0, 0, 1, 3, 12)), last[0], last[1] - MAC, c["jid"],
                             (last[2] or "")[:100], c["name"]))
    _flush_wa(con, msg_rows, media_rows, data_rows, info_rows2)
    con.executemany("INSERT INTO ZWACHATSESSION (Z_PK, Z_ENT, Z_OPT, ZARCHIVED, ZHIDDEN, ZMESSAGECOUNTER, ZREMOVED, "
                    "ZSESSIONTYPE, ZUNREADCOUNT, ZLASTMESSAGE, ZLASTMESSAGEDATE, ZCONTACTJID, ZLASTMESSAGETEXT, ZPARTNERNAME) "
                    "VALUES (?,4,1,?,0,?,0,?,?,?,?,?,?,?)", sessions)
    con.execute("UPDATE ZWACHATSESSION SET ZGROUPINFO = (SELECT g.Z_PK FROM ZWAGROUPINFO g WHERE g.ZCHATSESSION = "
                "ZWACHATSESSION.Z_PK) WHERE ZGROUPINFO IS NULL AND ZCONTACTJID LIKE '%@g.us'")
    con.executemany("INSERT INTO ZWAPROFILEPUSHNAME (Z_ENT, Z_OPT, ZJID, ZPUSHNAME) VALUES (6,1,?,?)",
                    [(jid_of(p), p[0]) for p in people[: n(3000)]])


def _flush_wa(con, msg_rows, media_rows, data_rows, info_rows):
    con.executemany("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZGROUPEVENTTYPE, ZISFROMME, ZMESSAGESTATUS, ZMESSAGETYPE, "
                    "ZSORT, ZSTARRED, ZCHATSESSION, ZGROUPMEMBER, ZMEDIAITEM, ZMESSAGEDATE, ZSENTDATE, ZFROMJID, ZPUSHNAME, "
                    "ZSTANZAID, ZTEXT, ZTOJID, ZMESSAGEINFO) VALUES (?,8,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", msg_rows)
    con.executemany("INSERT INTO ZWAMEDIAITEM (Z_PK, Z_ENT, Z_OPT, ZFILESIZE, ZMESSAGE, ZLATITUDE, ZLONGITUDE, "
                    "ZMEDIALOCALPATH, ZMEDIAURL, ZTITLE, ZMETADATA, ZVCARDNAME, ZMEDIAKEY) VALUES (?,7,1,?,?,?,?,?,?,?,?,?,?)",
                    media_rows)
    con.executemany("INSERT INTO ZWAMESSAGEDATAITEM (Z_ENT, Z_OPT, ZINDEX, ZMESSAGE, ZCONTENT1, ZMATCHEDTEXT, ZSUMMARY, "
                    "ZTITLE) VALUES (10,1,0,?,?,?,?,?)", data_rows)
    if info_rows:
        con.executemany("INSERT INTO ZWAMESSAGEINFO (Z_PK, Z_ENT, Z_OPT, ZMESSAGE, ZRECEIPTINFO) VALUES (?,12,1,?,?)",
                        info_rows)
    for lst in (msg_rows, media_rows, data_rows, info_rows):
        lst.clear()


# --------------------------------------------------------------------------- other stores
def add_sms(con, plan: Plan):
    rng, n = plan.rng, plan.n
    threads = n(1500)
    total = n(100_000)
    weights = [1.0 / (i + 1) ** 0.8 for i in range(threads)]
    wsum = sum(weights)
    rows, joins = [], []
    mid = con.execute("SELECT COALESCE(MAX(ROWID),0) FROM message").fetchone()[0]
    for i in range(threads):
        p = plan.people[(i * 7) % len(plan.people)]
        service = "iMessage" if i % 3 else "SMS"
        hid = con.execute("INSERT INTO handle (id, country, service, uncanonicalized_id) VALUES (?,?,?,?)",
                          (p[2], "in", service, p[2])).lastrowid
        cid = con.execute("INSERT INTO chat (guid, style, state, chat_identifier, service_name) VALUES (?,?,?,?,?)",
                          (f"{service};-;{p[2]}", 45, 3, p[2], service)).lastrowid
        con.execute("INSERT OR IGNORE INTO chat_handle_join VALUES (?,?)", (cid, hid))
        for _ in range(max(1, int(total * weights[i] / wsum))):
            mid += 1
            t = plan.ts()
            inbound = rng.random() < 0.55
            text = _text(rng, 2, 25)
            ab = syn.attributed_body(text) if rng.random() < 0.3 else None
            rows.append((mid, str(uuid.UUID(int=rng.getrandbits(128))).upper(), None if ab else text, hid, ab, service,
                         syn._mac_ns(t), syn._mac_ns(t + 30) if inbound else 0, syn._mac_ns(t + 2), 1,
                         0 if inbound else 1, 1, 0 if inbound else 1))
            joins.append((cid, mid, syn._mac_ns(t)))
        if len(rows) > 20000:
            _flush_sms(con, rows, joins)
    _flush_sms(con, rows, joins)


def _flush_sms(con, rows, joins):
    con.executemany("INSERT INTO message (ROWID, guid, text, handle_id, attributedBody, service, date, date_read, "
                    "date_delivered, is_delivered, is_from_me, is_read, is_sent) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO chat_message_join VALUES (?,?,?)", joins)
    rows.clear()
    joins.clear()


def add_contacts(con, plan: Plan):
    rng = plan.rng
    for first, last, phone in plan.people:
        rid = con.execute("INSERT INTO ABPerson (First, Last, Kind, CreationDate, ModificationDate) VALUES (?,?,?,?,?)",
                          (first, last, 0, int(plan.ts() - MAC), int(plan.ts() - MAC))
                          ).lastrowid
        con.execute("INSERT INTO ABMultiValue (record_id, property, identifier, label, value) VALUES (?,?,?,?,?)",
                    (rid, 3, 0, 1, phone))
        if rng.random() < 0.2:
            con.execute("INSERT INTO ABMultiValue (record_id, property, identifier, label, value) VALUES (?,?,?,?,?)",
                        (rid, 4, 0, 2, f"{first.lower()}.{last.lower()}@example.in"))


def add_calls(con, plan: Plan):
    rng = plan.rng
    rows = []
    for i in range(plan.n(30_000)):
        p = rng.choice(plan.people[:3000])
        t = plan.ts()
        ans = int(rng.random() < 0.8)
        rows.append((2, 1, ans, 1, 0 if ans else 6, None, 2, 0, int(rng.random() < 0.5), 1, t - MAC,
                     float(rng.randrange(0, 1800)) if ans else 0.0, p[2].encode(), None, "in", "India", None,
                     "com.apple.Telephony", str(uuid.UUID(int=rng.getrandbits(128))).upper()))
    con.executemany("INSERT INTO ZCALLRECORD (Z_ENT, Z_OPT, ZANSWERED, ZCALLTYPE, ZDISCONNECTED_CAUSE, ZFACE_TIME_DATA, "
                    "ZHANDLE_TYPE, ZNUMBER_AVAILABILITY, ZORIGINATED, ZREAD, ZDATE, ZDURATION, ZADDRESS, ZDEVICE_ID, "
                    "ZISO_COUNTRY_CODE, ZLOCATION, ZNAME, ZSERVICE_PROVIDER, ZUNIQUE_ID) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def add_safari(con, plan: Plan):
    rng = plan.rng
    urls = [f"https://{rng.choice(DOMAINS)}/{rng.choice(WORDS)}/{rng.choice(WORDS)}-{i}" for i in range(plan.n(15_000))]
    base = con.execute("SELECT COALESCE(MAX(id),0) FROM history_items").fetchone()[0]
    visits = [(base + 1 + rng.randrange(len(urls)), plan.ts() - MAC, _text(rng, 2, 7), 0)
              for _ in range(plan.n(50_000))]
    count = {}
    for v in visits:
        count[v[0]] = count.get(v[0], 0) + 1
    con.executemany("INSERT INTO history_items (id, url, domain_expansion, visit_count, daily_visit_counts, "
                    "should_recompute_derived_visit_counts, visit_count_score) VALUES (?,?,?,?,x'',0,0)",
                    [(base + 1 + i, u, u.split("/")[2].split(".")[0], count.get(base + 1 + i, 0))
                     for i, u in enumerate(urls)])
    con.executemany("INSERT INTO history_visits (history_item, visit_time, title, origin) VALUES (?,?,?,?)", visits)


def add_photos(con, plan: Plan):
    rng = plan.rng
    base = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZASSET").fetchone()[0]
    a_rows, x_rows = [], []
    for i in range(plan.n(30_000)):
        pk = base + 1 + i
        t = plan.ts()
        kind = 1 if rng.random() < 0.1 else 0
        name = f"IMG_{pk:05d}." + ("MOV" if kind else rng.choice(("HEIC", "JPG", "PNG")))
        utis = {"PNG": "public.png", "MOV": "com.apple.quicktime-movie", "HEIC": "public.heic", "JPG": "public.jpeg"}
        lat, lon = (12.8 + rng.random() * 0.4, 77.4 + rng.random() * 0.4) if rng.random() < 0.6 else (None, None)
        a_rows.append((pk, int(rng.random() < 0.02), int(rng.random() < 0.01), kind, int(rng.random() < 0.01), 3024, 4032,
                       pk + 1_000_000, t + 60 - MAC, t - MAC, rng.uniform(1, 60) if kind else 0,
                       lat, lon, t + 120 - MAC, None, f"DCIM/{100 + pk // 1000}APPLE", name,
                       utis[name.rsplit('.', 1)[1]], str(uuid.UUID(int=0xB00000 + pk)).upper()))
        x_rows.append((pk + 1_000_000, pk, 3024 * 4032 // 3, 3024, 4032, "2025:01:01 10:00:00", name,
                       "net.whatsapp.WhatsApp" if rng.random() < 0.15 else None))
    con.executemany("INSERT INTO ZASSET VALUES (?, 3, 4, ?, ?, ?, 0, ?, 0, 3, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", a_rows)
    con.executemany("INSERT INTO ZADDITIONALASSETATTRIBUTES VALUES (?, 1, 1, ?, ?, ?, ?, ?, ?, 'Asia/Kolkata', ?)", x_rows)


# --------------------------------------------------------------------------- build
def build_backup(dest: Path, plan: Plan) -> Path:
    orig = {k: getattr(syn, k) for k in ("_build_whatsapp", "_build_sms", "_build_contacts", "_build_calls",
                                         "_build_safari_history", "_build_photos", "add_ios_artifacts")}

    def wrap(name, extra):
        def f(con, phase, *a, **kw):
            orig[name](con, phase, *a, **kw)
            if phase == 1:
                t = time.time()
                extra(con, plan)
                print(f"  {name[7:]}: +bulk rows in {time.time() - t:.1f}s", flush=True)
        return f

    def ios(b, encrypted):
        orig["add_ios_artifacts"](b, encrypted)
        t = time.time()
        for rel, data, ts in plan.media_files:
            b.add_file(WA_GROUP, rel, data, ts)
        print(f"  {len(plan.media_files):,} WhatsApp media files written in {time.time() - t:.1f}s", flush=True)

    syn._build_whatsapp = wrap("_build_whatsapp", add_whatsapp)
    syn._build_sms = wrap("_build_sms", add_sms)
    syn._build_contacts = wrap("_build_contacts", add_contacts)
    syn._build_calls = wrap("_build_calls", add_calls)
    syn._build_safari_history = wrap("_build_safari_history", add_safari)
    syn._build_photos = wrap("_build_photos", add_photos)
    syn.add_ios_artifacts = ios
    try:
        return syn.make_backup(dest, encrypted=True, password=PASSWORD, udid=UDID, seed=4242)
    finally:
        for k, v in orig.items():
            setattr(syn, k, v)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("out", nargs="?", default=str(Path.home() / ".cache/orchard-dev/perf"))
    ap.add_argument("--scale", type=float, default=1.0, help="1.0 = ~300k WhatsApp messages; 0.05 for a quick check")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--name", default=None, help="case folder name (default big or big-SCALE)")
    a = ap.parse_args()
    out = Path(a.out)
    name = a.name or ("big" if a.scale == 1 else f"big-{a.scale:g}")
    work = out / name
    if work.exists():
        shutil.rmtree(work)
    (work / "backup").mkdir(parents=True)
    timings = {}
    t = time.time()
    plan = Plan(a.scale, a.seed)
    root = build_backup(work / "backup", plan)
    timings["build_backup_s"] = round(time.time() - t, 1)
    print(f"built backup in {timings['build_backup_s']}s: {root}", flush=True)

    case = Case.create(work / "cases", {"case_number": "PERF-" + name.upper(), "examiner": "perf"})
    c = case.connect()
    c.executescript(SCHEMA)
    c.close()
    t = time.time()
    bk = Backup(root, case.working)
    bk.unlock(PASSWORD)
    timings["unlock_s"] = round(time.time() - t, 1)
    meta = case.load_meta()
    meta["evidence"] = {"type": "existing_backup", "backup_root": str(root), "encrypted": True,
                        "device": bk.device_summary()}
    case.save_meta(meta)
    (case.folder / ".backup_password").write_text(PASSWORD, encoding="utf-8")
    t = time.time()
    counts = ingest(case, bk, progress=lambda p, m: None)
    timings["index_s"] = round(time.time() - t, 1)
    print(f"indexed in {timings['index_s']}s: {counts}", flush=True)
    t = time.time()
    r = case.hash_evidence(bk.root)
    timings["hash_evidence_s"] = round(time.time() - t, 1)
    print(f"hashed {r['files']:,} evidence files in {timings['hash_evidence_s']}s", flush=True)
    con = case.connect()
    items = {k: v for k, v in con.execute("SELECT kind, COUNT(*) FROM items GROUP BY kind")}
    con.close()
    info = {"case": str(case.folder), "backup": str(root), "scale": a.scale, "counts": counts, "items": items,
            "timings": timings}
    (work / "case_info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    print(json.dumps(info, indent=1))


if __name__ == "__main__":
    os.environ.setdefault("TMPDIR", str(Path.home() / ".cache/orchard-dev/tmp"))
    main()
