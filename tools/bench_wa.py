"""Benchmark the WhatsApp workspace at scale on a synthetic encrypted backup.

    python tools/bench_wa.py OUT_DIR [--chats 150] [--messages 150000] [--media 3000]

Builds an encrypted backup whose ChatStorage.sqlite holds the requested number of chats, messages and
media files (media are random bytes, a few large enough to be streamed), indexes it into a case, then
times: chat list, export of every chat with media, building the hash index, and a hash search.
"""
from __future__ import annotations

import argparse
import hashlib
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from orchard import hashindex, synthetic, wa, wa_export  # noqa: E402
from orchard.backup.reader import Backup  # noqa: E402
from orchard.case import SCHEMA, Case, ingest  # noqa: E402

GROUP = "AppDomainGroup-group.net.whatsapp.WhatsApp.shared"


def build(out: Path, chats: int, messages: int, media: int, seed=7):
    rng = random.Random(seed)
    files = []

    def big(con, phase):
        synthetic._build_whatsapp(con, phase)
        base_s = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWACHATSESSION").fetchone()[0]
        base_m = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAMESSAGE").fetchone()[0]
        base_i = con.execute("SELECT COALESCE(MAX(Z_PK),0) FROM ZWAMEDIAITEM").fetchone()[0]
        jids = [f"9198{rng.randrange(10**7, 10**8)}@s.whatsapp.net" for _ in range(chats)]
        for i, jid in enumerate(jids, start=1):
            con.execute("INSERT INTO ZWACHATSESSION (Z_PK, Z_ENT, Z_OPT, ZCONTACTJID, ZPARTNERNAME, ZSESSIONTYPE, "
                        "ZLASTMESSAGEDATE, ZMESSAGECOUNTER, ZUNREADCOUNT, ZARCHIVED, ZREMOVED, ZHIDDEN) "
                        "VALUES (?,4,1,?,?,0,?,0,0,0,0,0)", (base_s + i, jid, f"Bench contact {i}", 7.5e8))
        media_at = set(rng.sample(range(messages), media))
        mi = 0
        rows, mrows = [], []
        for k in range(messages):
            s = rng.randrange(chats)
            pk = base_m + 1 + k
            out = rng.random() < 0.45
            t = 7.0e8 + k * 37.0
            typ, item = 0, None
            if k in media_at:
                mi += 1
                item = base_i + mi
                typ = rng.choice((1, 1, 1, 2, 3, 8))
                ext = {1: "jpg", 2: "mp4", 3: "opus", 8: "pdf"}[typ]
                size = 13 * 1024 * 1024 if mi % 400 == 0 else rng.randrange(40_000, 600_000)
                rel = f"Message/Media/{jids[s]}/{mi % 10}/{mi % 7}/bench-{mi:06d}.{ext}"
                files.append((rel, size, mi))
                mrows.append((item, size, pk, rel))
            rows.append((pk, base_s + 1 + s, int(out), typ, 6 if out else 0, t, None if out else jids[s],
                         jids[s] if out else None, f"bench message {k} lorem ipsum dolor {rng.randrange(10**6)}",
                         item, f"3A{k:018X}"))
        con.executemany("INSERT INTO ZWAMESSAGE (Z_PK, Z_ENT, Z_OPT, ZCHATSESSION, ZISFROMME, ZMESSAGETYPE, "
                        "ZMESSAGESTATUS, ZMESSAGEDATE, ZFROMJID, ZTOJID, ZTEXT, ZMEDIAITEM, ZSTANZAID) "
                        "VALUES (?,9,1,?,?,?,?,?,?,?,?,?,?)", rows)
        con.executemany("INSERT INTO ZWAMEDIAITEM (Z_PK, Z_ENT, Z_OPT, ZFILESIZE, ZMESSAGE, ZMEDIALOCALPATH, ZMEDIAKEY) "
                        "VALUES (?,7,1,?,?,?,?)", [(a, b, c, d, synthetic.wa_media_key_record(a)) for a, b, c, d in mrows])
        con.execute("UPDATE ZWACHATSESSION SET ZMESSAGECOUNTER = (SELECT COUNT(*) FROM ZWAMESSAGE m "
                    "WHERE m.ZCHATSESSION = ZWACHATSESSION.Z_PK)")

    root = out / "backup" / "BENCH"
    root.mkdir(parents=True, exist_ok=True)
    synthetic._UUID_RNG[0] = random.Random("bench")
    b = synthetic._Builder(root, True, "pw", seed=seed)
    b.add_sqlite(GROUP, "ChatStorage.sqlite", big)
    for rel, data, ts in synthetic._wa_plan()["files"]:
        b.add_file(GROUP, rel, data, ts)
    for rel, size, n in files:
        b.add_file(GROUP, rel, random.Random(n).randbytes(size))
    return synthetic.finish_backup(b, root, "BENCH", True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--chats", type=int, default=150)
    ap.add_argument("--messages", type=int, default=150_000)
    ap.add_argument("--media", type=int, default=3000)
    a = ap.parse_args()
    out = Path(a.out)
    t = time.time()
    root = build(out, a.chats, a.messages, a.media)
    print(f"built backup in {time.time() - t:.1f}s")
    case = Case.create(out / "cases", {"case_number": "BENCH", "examiner": "bench"})
    c = case.connect(); c.executescript(SCHEMA); c.close()
    bk = Backup(root, case.working)
    bk.unlock("pw")
    t = time.time(); ingest(case, bk); print(f"indexed in {time.time() - t:.1f}s")
    st = wa.Store(case)
    t = time.time(); chats = st.chats(); print(f"chat list: {len(chats)} chats in {time.time() - t:.2f}s")
    t = time.time()
    res = wa_export.export_chats(st, bk, None, True, {"case_number": "BENCH"})
    print(f"export all: {res['chats']} chats, {res['messages']:,} messages, {res['media']:,} media, "
          f"{res['bytes'] / 1e6:.0f} MB in {res['seconds']}s (total {time.time() - t:.1f}s)")
    t = time.time(); r = hashindex.build(case, bk, "whatsapp"); print(f"hash index: {r} wall {time.time() - t:.1f}s")
    some = next(f for f in st.files if f.endswith(".pdf"))
    fid = st.files[some][0]
    con = case.connect()
    sha = con.execute("SELECT sha256 FROM file_hashes WHERE file_id=?", (fid,)).fetchone()[0]
    con.close()
    t = time.time(); hs = hashindex.search(case, str(bk.root), sha, st)
    print(f"hash search: {len(hs['files'])} file(s), {len(hs['messages'])} message(s) in {time.time() - t:.2f}s")
    check = hashlib.sha256(b"".join(bk.iter_plain(bk.by_id(fid)))).hexdigest()
    assert check == sha, "hash mismatch"


if __name__ == "__main__":
    main()
