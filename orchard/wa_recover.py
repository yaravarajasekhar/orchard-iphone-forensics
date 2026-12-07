"""Retrieve WhatsApp media that is not on the phone from WhatsApp's media servers.

When WhatsApp delivers a photo, video, voice note or document, the sender's phone has already uploaded
it to WhatsApp's media servers encrypted with a random 32-byte media key. Each receiving phone keeps
the download URL (ZWAMEDIAITEM.ZMEDIAURL) and the media key (field 1 of the small protobuf record in
ZWAMEDIAITEM.ZMEDIAKEY). If the file itself is gone from the phone (never downloaded, cleared from
storage, view-once, or its message deleted while the media row survived), the same encrypted file
can sometimes still be downloaded from that URL and decrypted with that key. WhatsApp keeps media on
its servers only for a limited time, so old URLs usually return an error.

This contacts WhatsApp's servers from this computer. It changes nothing on the phone or in the
evidence. Every attempt (URL, HTTP status, bytes, hashes, result) is written to the case audit log
and to recovered/whatsapp/log.csv; recovered files go to recovered/whatsapp/ in the case folder.

Decryption follows WhatsApp's published scheme: HKDF-SHA256 expands the media key to 112 bytes with
an info string for the media type; bytes 0-16 are the IV, 16-48 the AES-256-CBC key, 48-80 the HMAC
key. The download is the ciphertext followed by the first 10 bytes of HMAC-SHA256(iv + ciphertext);
the MAC is checked before anything is decrypted, so a file is only kept if it is provably the one the
phone's record describes.

Messages themselves are not on WhatsApp's servers once delivered, so deleted messages cannot be
retrieved this way; only media files.
"""
from __future__ import annotations

import csv
import functools
import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .hashindex import media_key_fields
from .util import mac_to_unix, now_iso, safe_component

INFO = {"image": b"WhatsApp Image Keys", "video": b"WhatsApp Video Keys", "audio": b"WhatsApp Audio Keys",
        "document": b"WhatsApp Document Keys"}
KIND_INFO = {"image": "image", "sticker": "image", "gif": "video", "video": "video", "audio": "audio",
             "document": "document"}
ALLOWED_SUFFIX = ".whatsapp.net"
MAX_BYTES = 2 * 1024 * 1024 * 1024
UA = "Orchard forensic media retrieval"


class RecoverError(Exception):
    pass


def hkdf_sha256(key: bytes, info: bytes, length: int = 112, salt: bytes = b"") -> bytes:
    """RFC 5869 HKDF with SHA-256 (empty salt = 32 zero bytes)."""
    prk = hmac.new(salt or b"\x00" * 32, key, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


@functools.lru_cache(maxsize=1 << 16)  # pure; the media gallery asks again for every item on each request
def media_key(record) -> bytes | None:
    """The 32-byte media key from a ZMEDIAKEY value (protobuf field 1, or the raw 32 bytes)."""
    for f in media_key_fields(record):
        if f["field"] == 1 and f.get("len") == 32:
            return bytes.fromhex(f["hex"])
    return None


def decrypt(blob: bytes, key: bytes, kind: str) -> tuple[bytes, str]:
    """Check the MAC, then decrypt. Tries the expected media type first, then the others.
    Returns (plaintext, media type whose keys matched). Raises RecoverError if no MAC matches."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    if len(blob) < 10 + 16:
        raise RecoverError("The download is too short to be an encrypted WhatsApp file.")
    body, mac = blob[:-10], blob[-10:]
    first = KIND_INFO.get(kind, "image")
    for t in [first] + [x for x in INFO if x != first]:
        k = hkdf_sha256(key, INFO[t])
        iv, ck, mk = k[:16], k[16:48], k[48:80]
        if hmac.compare_digest(hmac.new(mk, iv + body, hashlib.sha256).digest()[:10], mac):
            d = Cipher(algorithms.AES(ck), modes.CBC(iv)).decryptor()
            padded = d.update(body) + d.finalize()
            u = padding.PKCS7(128).unpadder()
            return u.update(padded) + u.finalize(), t
    raise RecoverError("The file's MAC does not match the media key on the phone, so it is not the same file.")


def encrypt_for_test(plain: bytes, key: bytes, kind: str) -> bytes:
    """The sender's side of the scheme (used by tests and the demo)."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    k = hkdf_sha256(key, INFO[KIND_INFO.get(kind, "image")])
    iv, ck, mk = k[:16], k[16:48], k[48:80]
    p = padding.PKCS7(128).padder()
    data = p.update(plain) + p.finalize()
    e = Cipher(algorithms.AES(ck), modes.CBC(iv)).encryptor()
    body = e.update(data) + e.finalize()
    return body + hmac.new(mk, iv + body, hashlib.sha256).digest()[:10]


def url_allowed(url: str, allow_hosts=()) -> bool:
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if host in allow_hosts:  # tests only: a local server standing in for WhatsApp's
        return u.scheme in ("http", "https")
    return u.scheme == "https" and (host == ALLOWED_SUFFIX[1:] or host.endswith(ALLOWED_SUFFIX))


def _store_dir(case) -> Path:
    d = case.folder / "recovered" / "whatsapp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def recovered_index(case) -> dict:
    """media Z_PK -> what was recovered for it (read by the chat view)."""
    p = case.folder / "recovered" / "whatsapp" / "index.json"
    try:
        return {int(k): v for k, v in json.loads(p.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}




def attempts_index(case) -> dict:
    """media Z_PK -> the last attempt to retrieve it: {time, result, status, tries}."""
    p = case.folder / "recovered" / "whatsapp" / "attempts.json"
    try:
        return {int(k): v for k, v in json.loads(p.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}


@functools.lru_cache(maxsize=1 << 16)  # pure, as media_key
def url_expiry(url) -> int | None:
    """The Unix time at which a WhatsApp media link stops working, or None when the link does not say.

    WhatsApp's media links carry `oe=<hexadecimal Unix time>`, the expiry of the signed link. Source: WAInsight
    (akhil-dara) gui/app/services/media_crypto.py, parse_url_expiry / check_url_expiry. The server can still have
    deleted the file before that time, so a link that has not expired is only *likely* to work."""
    if not url:
        return None
    try:
        oe = urllib.parse.parse_qs(urllib.parse.urlsplit(str(url)).query).get("oe", [None])[0]
        return int(oe, 16) if oe else None
    except ValueError:
        return None


def server_state(url, key, now: float | None = None) -> tuple[str, int | None]:
    """What WhatsApp's server can still give for a file that is not in the backup:
    downloadable (link and key, link not expired), expired (link past its oe= time), no_key, no_url."""
    if not url:
        return "no_url", None
    if not key:
        return "no_key", None
    exp = url_expiry(url)
    if exp is not None and exp <= (time.time() if now is None else now):
        return "expired", exp
    return "downloadable", exp


STATES = ("in_backup", "recovered", "downloadable", "expired", "no_key", "no_url")


def _media_rows(store, chat: int | None = None) -> list[dict]:
    """Every media row of a media message, with where its file is: in the backup, retrieved earlier, or what the
    server could still give. One indexed pass; the file lookups are dictionary hits."""
    con = store.db()
    try:
        if not store.has(con, "ZWAMEDIAITEM"):
            return []
        mc = store.cols(con, "ZWAMEDIAITEM")
        from .wa import MEDIA_TYPES, TYPES, VIEW_ONCE
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        cols = store.sel(con, "ZWAMEDIAITEM", ["Z_PK", "ZMEDIALOCALPATH", "ZXMPPTHUMBPATH", "ZTHUMBNAILLOCALPATH",
                                               "ZMEDIAURL", "ZMEDIAKEY", "ZFILESIZE", "ZTITLE", "ZVCARDSTRING"], "mi")
        # a media row whose message row is gone is kept when it still has a download link (kind unknown)
        where, args = f"m.ZMESSAGETYPE IN {MEDIA_TYPES}", []
        if "ZMEDIAURL" in mc:
            where = f"({where} OR (m.Z_PK IS NULL AND mi.ZMEDIAURL IS NOT NULL AND mi.ZMEDIAURL != ''))"
        if chat is not None:
            where += " AND m.ZCHATSESSION = ?"
            args.append(chat)
        rows = [dict(r) for r in con.execute(
            f"SELECT {cols}, m.Z_PK AS msg, m.ZCHATSESSION AS chat, m.ZMESSAGEDATE AS date, m.ZISFROMME AS from_me, "
            f"m.ZMESSAGETYPE AS type FROM ZWAMEDIAITEM mi LEFT JOIN ZWAMESSAGE m ON {on} WHERE {where}", args)]
        chats = {c["id"]: c for c in store._chat_names(con)}
    finally:
        con.close()
    done = store.recovered() if hasattr(store, "recovered") else recovered_index(store.case)
    tries = attempts_index(store.case)
    now = time.time()
    out = []
    for r in rows:
        key = media_key(r["ZMEDIAKEY"])
        if store.resolve_file(r.get("ZMEDIALOCALPATH")):
            state, exp = "in_backup", None
        elif r["Z_PK"] in done:
            state, exp = "recovered", url_expiry(r.get("ZMEDIAURL"))
        else:
            state, exp = server_state(r.get("ZMEDIAURL"), key, now)
        c = chats.get(r.get("chat")) or {}
        out.append({"media_pk": r["Z_PK"], "msg": r.get("msg"), "chat": r.get("chat"), "chat_name": c.get("name"),
                    "chat_kind": c.get("kind"), "kind": TYPES.get(r.get("type"), "other"), "type": r.get("type"),
                    "view_once": r.get("type") in VIEW_ONCE, "ts": mac_to_unix(r.get("date")),
                    "from_me": bool(r.get("from_me")), "state": state, "expires": exp, "url": r.get("ZMEDIAURL"),
                    "size": r.get("ZFILESIZE"), "title": r.get("ZTITLE"),
                    "name": (r.get("ZMEDIALOCALPATH") or "").rsplit("/", 1)[-1] or None,
                    "thumb": bool(store.resolve_file(r.get("ZXMPPTHUMBPATH"), (".thumb",)) or
                                  store.resolve_file(r.get("ZTHUMBNAILLOCALPATH"))),
                    "last": tries.get(r["Z_PK"]), "_key": key, "_record": r.get("ZMEDIAKEY")})
    return out


def _match(x: dict, kind: str | None, scope: str | None, mine: str | None) -> bool:
    if kind == "view_once":
        if not x["view_once"]:
            return False
    elif kind and x["kind"] != kind:
        return False
    if scope == "people" and x["chat_kind"] != "individual" or scope == "groups" and x["chat_kind"] != "group":
        return False
    if mine == "mine" and not x["from_me"] or mine == "others" and x["from_me"]:
        return False
    return True


def overview(store, chat: int | None = None, kind: str | None = None, scope: str | None = None,
             mine: str | None = None) -> dict:
    """WAInsight's Media Recovery breakdown, for iOS: per chat and per kind, how many media files are in the backup,
    were retrieved already, can still be downloaded, have an expired link, lack the key, or have no link at all."""
    rows = [x for x in _media_rows(store) if _match(x, kind, scope, mine)]
    blank = lambda: dict.fromkeys(STATES, 0)  # noqa: E731
    tot, per_chat, kinds = blank(), {}, {}
    for x in rows:
        tot[x["state"]] += 1
        c = per_chat.setdefault(x["chat"], {"chat": x["chat"], "name": x["chat_name"], "kind": x["chat_kind"],
                                            "counts": blank(), "by_kind": {}})
        c["counts"][x["state"]] += 1
        k = "view_once" if x["view_once"] else x["kind"]
        c["by_kind"].setdefault(k, blank())[x["state"]] += 1
        kinds[k] = kinds.get(k, 0) + 1
    chats = sorted(per_chat.values(), key=lambda c: (-c["counts"]["downloadable"], -sum(c["counts"].values())))
    for c in chats:
        c["total"] = sum(c["counts"].values())
    detail = per_chat.get(chat) if chat is not None else None
    failed = sum(1 for x in rows if x["state"] in ("downloadable", "expired") and x["last"]
                 and x["last"].get("result") != "recovered")
    return {"totals": {**tot, "total": len(rows)}, "chats": chats, "kinds": kinds, "detail": detail,
            "failed": failed, "now": int(time.time())}


def candidates(store, chat: int | None = None, kind: str | None = None, scope: str | None = None,
               mine: str | None = None) -> list[dict]:
    """Media rows whose file is not in the backup but whose URL and media key are (retrieved ones included,
    flagged `recovered`)."""
    out = []
    for x in _media_rows(store, chat):
        if x["state"] not in ("downloadable", "expired", "recovered") or not x["_key"] or not _match(x, kind, scope, mine):
            continue
        x["recovered"] = x["state"] == "recovered"
        x["no_message"] = x["msg"] is None
        out.append(x)
    out.sort(key=lambda x: x["ts"] or 0, reverse=True)
    return out


def public(c: dict) -> dict:
    """A candidate without its key material (for the browser)."""
    return {k: v for k, v in c.items() if not k.startswith("_")}


def _download(url: str, timeout: float, opener) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with opener(req, timeout=timeout) as r:
            data = r.read(MAX_BYTES + 1)
            if len(data) > MAX_BYTES:
                raise RecoverError("The download is larger than 2 GB; stopped.")
            return r.status, data, dict(r.headers.items())
    except urllib.error.HTTPError as e:
        return e.code, b"", dict(e.headers.items()) if e.headers else {}


def _key_match(record, plain_sha: str, enc_sha: str) -> str | None:
    """Byte-for-byte comparison of the two SHA-256 values with the other 32-byte fields WhatsApp keeps in ZMEDIAKEY.
    No public source says what those fields are; a match is reported as a fact, not as a meaning."""
    for f in media_key_fields(record):
        if f.get("len") == 32 and f["field"] != 1:
            if f["hex"] == plain_sha:
                return f"ZMEDIAKEY field {f['field']} equals the SHA-256 of the decrypted file"
            if f["hex"] == enc_sha:
                return f"ZMEDIAKEY field {f['field']} equals the SHA-256 of the downloaded (encrypted) file"
    return None


def _png(seed: int) -> bytes:
    """A small valid PNG (standard library only) used as the simulated server's picture in demo cases."""
    import struct
    import zlib
    w = h = 96
    rows = b"".join(b"\x00" + bytes(v for x in range(w) for v in ((x * 2 + seed * 37) % 256, (y * 2) % 256, (seed * 53) % 256))
                    for y in range(h))
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))


def is_demo(case) -> bool:
    try:
        return bool((case.load_meta().get("evidence") or {}).get("demo"))
    except Exception:
        return False


def _demo_opener(cands: list[dict]):
    """The demo iPhone is simulated, so its WhatsApp media server is too: nothing leaves this computer.
    Every fifth item answers 404 (as a purged file would); the others return the file encrypted with the key
    the database holds, so the real MAC check and decryption run."""
    by_url = {c["url"]: c for c in cands}

    class Resp:
        status, headers = 200, {}

        def __init__(self, data):
            self.data = data

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n=-1):
            return self.data

    def opener(req, timeout=None):
        c = by_url.get(req.full_url)
        if not c or c["media_pk"] % 5 == 0:
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found (simulated)", {}, None)
        plain = _png(c["media_pk"]) if c["kind"] in ("image", "sticker") else \
            f"Orchard demo: simulated WhatsApp {c['kind']} for media row {c['media_pk']}\n".encode() * 8
        return Resp(encrypt_for_test(plain, c["_key"], c["kind"]))
    return opener


LOG_OLD = ["time_utc", "media_pk", "message_pk", "chat", "kind", "url", "http_status", "bytes",
           "encrypted_sha256", "file", "sha256", "result"]
LOG_NEW = ["link_expires_utc", "key_field_match", "simulated"]


def recover(store, media_pks=None, authority: str = "", examiner: str = "examiner", progress=None,
            cancel: threading.Event | None = None, workers: int = 6, timeout: float = 30.0,
            allow_hosts=(), opener=None, chat: int | None = None, kind: str | None = None,
            scope: str | None = None, mine: str | None = None, include_expired: bool = False,
            failed_only: bool = False) -> dict:
    """Try to download and decrypt media that is not in the backup.

    media_pks: exactly these items (an expired link is tried too: the examiner asked for it). None: every item
    matching the filters that has not been retrieved yet; links past their expiry are left out unless
    include_expired, and failed_only keeps only items an earlier attempt could not retrieve."""
    case = store.case
    allc = candidates(store, chat, kind, scope, mine)
    if media_pks is not None:
        want = {int(x) for x in media_pks}
        cands = [c for c in allc if c["media_pk"] in want and not c["recovered"]]
        skipped = 0
    else:
        pend = [c for c in allc if not c["recovered"]]
        if failed_only:
            pend = [c for c in pend if c["last"] and c["last"].get("result") != "recovered"]
        cands = [c for c in pend if include_expired or c["state"] != "expired"]
        skipped = len(pend) - len(cands)
    simulated = is_demo(case) and opener is None
    if opener is None:
        opener = _demo_opener(allc) if simulated else urllib.request.urlopen
    out_dir = _store_dir(case)
    log_path = out_dir / "log.csv"
    lock = threading.Lock()
    index = recovered_index(case)
    tries = attempts_index(case)
    results = []
    case.audit.append("whatsapp.server_retrieval_started", {
        "items": len(cands), "authority": authority, "examiner": examiner, "skipped_expired": skipped,
        "filters": {"chat": chat, "kind": kind, "scope": scope, "mine": mine, "include_expired": include_expired,
                    "failed_only": failed_only, "items": None if media_pks is None else sorted(int(x) for x in media_pks)},
        "simulated": simulated,
        "note": "Downloads WhatsApp media from WhatsApp's servers using URLs and media keys stored on the phone."
                + (" Demo case: the server is simulated and nothing leaves this computer." if simulated else "")},
        actor=examiner)

    def one(c):
        if cancel is not None and cancel.is_set():
            return None
        rec = {"media_pk": c["media_pk"], "msg": c["msg"], "chat": c["chat_name"], "chat_id": c["chat"],
               "kind": c["kind"], "url": c["url"], "expires": c["expires"],
               "time": now_iso(), "status": None, "bytes": 0, "enc_sha256": None, "sha256": None, "result": None,
               "file": None, "keys": None, "key_match": None}
        if not url_allowed(c["url"], allow_hosts):
            rec["result"] = "skipped: the URL is not on a WhatsApp media server"
            return rec
        try:
            status, data, _headers = _download(c["url"], timeout, opener)
        except RecoverError as e:
            rec["result"] = str(e)
            return rec
        except Exception as e:  # network trouble: record it, go on with the rest
            rec["result"] = f"network error: {type(e).__name__}: {e}"
            return rec
        rec["status"] = status
        if status != 200 or not data:
            rec["result"] = "not available on the server" if status in (403, 404, 410) else f"HTTP {status}"
            return rec
        rec["bytes"] = len(data)
        rec["enc_sha256"] = hashlib.sha256(data).hexdigest()
        try:
            plain, used = decrypt(data, c["_key"], c["kind"])
        except RecoverError as e:
            rec["result"] = str(e)
            return rec
        except Exception as e:
            rec["result"] = f"could not decrypt: {type(e).__name__}"
            return rec
        name = safe_component(f"{c['media_pk']}_{c['name'] or (c['kind'] + '.bin')}")[:140]
        p = out_dir / name
        p.write_bytes(plain)
        rec.update(sha256=hashlib.sha256(plain).hexdigest(), plain_bytes=len(plain), file=name, keys=used,
                   result="recovered")
        rec["key_match"] = _key_match(c["_record"], rec["sha256"], rec["enc_sha256"])
        return rec

    t0 = time.monotonic()
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        futs = [ex.submit(one, c) for c in cands]
        for fu in as_completed(futs):
            rec = fu.result()
            done += 1
            if rec is None:
                continue
            with lock:
                results.append(rec)
                prev = tries.get(rec["media_pk"]) or {}
                tries[rec["media_pk"]] = {"time": rec["time"], "result": rec["result"], "status": rec["status"],
                                          "tries": int(prev.get("tries") or 0) + 1}
                if rec["result"] == "recovered":
                    index[rec["media_pk"]] = {"file": rec["file"], "sha256": rec["sha256"], "bytes": rec["plain_bytes"],
                                              "enc_sha256": rec["enc_sha256"], "url": rec["url"], "time": rec["time"],
                                              "keys": rec["keys"], "key_match": rec["key_match"],
                                              "simulated": simulated}
                case.audit.append("whatsapp.server_retrieval", {**{k: rec.get(k) for k in (
                    "media_pk", "msg", "url", "status", "bytes", "enc_sha256", "sha256", "result", "file", "key_match")},
                    "link_expires": rec["expires"], "simulated": simulated}, actor=examiner)
            if progress:
                ok = sum(1 for r in results if r["result"] == "recovered")
                progress(done, len(cands), ok, rec)
    try:
        head = log_path.read_text(encoding="utf-8").splitlines()[0].split(",")
    except (OSError, IndexError):
        head = None
    cols = LOG_OLD if head == LOG_OLD else LOG_OLD + LOG_NEW
    iso_t = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t else ""  # noqa: E731
    with open(log_path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if head is None:
            w.writerow(cols)
        for r in sorted(results, key=lambda x: x["media_pk"]):
            row = [r["time"], r["media_pk"], r["msg"], r["chat"], r["kind"], r["url"], r["status"], r["bytes"],
                   r["enc_sha256"], r["file"], r["sha256"], r["result"]]
            w.writerow(row + ([iso_t(r["expires"]), r["key_match"] or "", "yes" if simulated else ""] if cols != LOG_OLD else []))
    (out_dir / "index.json").write_text(json.dumps({str(k): v for k, v in index.items()}, indent=1), encoding="utf-8")
    (out_dir / "attempts.json").write_text(json.dumps({str(k): v for k, v in tries.items()}, indent=1), encoding="utf-8")
    ok = sum(1 for r in results if r["result"] == "recovered")
    gone = sum(1 for r in results if r["result"] == "not available on the server")
    summary = {"tried": len(results), "recovered": ok, "seconds": round(time.monotonic() - t0, 2),
               "unavailable": gone, "failed": len(results) - ok - gone, "skipped_expired": skipped,
               "simulated": simulated, "folder": str(out_dir)}
    case.audit.append("whatsapp.server_retrieval_finished", summary, actor=examiner)
    return {**summary, "items": sorted(results, key=lambda x: (x["result"] != "recovered", -(x["media_pk"])))}
