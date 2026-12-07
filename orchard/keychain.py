"""Keychain items saved in an encrypted backup (KeychainDomain keychain-backup.plist).

Method after iLEAPP (github.com/abrignoni/iLEAPP, scripts/artifacts/keychain.py, MIT licence, credit to
its authors): the plist holds lists `genp` (passwords), `inet` (internet passwords) and `keys`. Each item's
`v_Data` starts with three little-endian 32-bit numbers (version, protection class, wrapped-key length),
then the item key wrapped (RFC 3394) with the backup keybag's class key, then the item encrypted with
AES-GCM under that key with an empty nonce (J0 is sixteen zero bytes; the last 16 bytes are the tag).
The plaintext is a DER set of (attribute name, value) pairs. `cryptography`'s AESGCM refuses an empty
nonce, so GCM is built here from AES-ECB and GHASH.

Items whose class key is not in the backup keybag (the "ThisDeviceOnly" classes are bound to the
phone's hardware key) cannot be opened from a backup and are listed as not recoverable.

Secrets are never written to disk or to case.db. The summary holds names only; a password is returned
only by `reveal`, which the caller must write to the audit log.
"""
from __future__ import annotations

import base64
import datetime as dt
import plistlib
import struct
import threading

from .backup import crypto

try:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.keywrap import InvalidUnwrap, aes_key_unwrap, aes_key_wrap
except Exception:  # pragma: no cover
    Cipher = None

DOMAIN, PATH = "KeychainDomain", "keychain-backup.plist"

# Keychain protection classes, as numbered by iphone-dataprotection (Bédrune & Sigwald) and iLEAPP.
CLASS_NAMES = {6: "When unlocked", 7: "After first unlock", 8: "Always", 9: "When unlocked, this device only",
               10: "After first unlock, this device only", 11: "Always, this device only",
               12: "When passcode set, this device only"}
THIS_DEVICE_ONLY = {9, 10, 11, 12}

ATTR_LABELS = {"agrp": "Access group", "svce": "Service", "acct": "Account", "srvr": "Server", "ptcl": "Protocol",
               "path": "Path", "port": "Port", "labl": "Label", "desc": "Description", "cdat": "Created",
               "mdat": "Modified", "atyp": "Authentication type", "sdmn": "Security domain", "pdmn": "Accessibility",
               "tomb": "Deleted (tombstone)", "sync": "Synced with iCloud", "musr": "User", "gena": "Generic attribute"}


# ------------------------------------------------------------------ AES-GCM
_R = 0xE1000000000000000000000000000000


def _gf_mul(x: int, y: int) -> int:
    z, v = 0, x
    for i in range(127, -1, -1):
        if (y >> i) & 1:
            z ^= v
        v = (v >> 1) ^ _R if v & 1 else v >> 1
    return z


def _ghash(h: int, data: bytes) -> int:
    y = 0
    for i in range(0, len(data), 16):
        y = _gf_mul(y ^ int.from_bytes(data[i:i + 16], "big"), h)
    return y


def _pad16(b: bytes) -> bytes:
    return b + b"\x00" * (-len(b) % 16)


def _inc32(block: bytes) -> bytes:
    n = (int.from_bytes(block[12:], "big") + 1) & 0xFFFFFFFF
    return block[:12] + n.to_bytes(4, "big")


def _gcm(key: bytes, data: bytes, encrypt: bool, tag: bytes | None = None, j0: bytes = b"\x00" * 16) -> tuple[bytes, bytes]:
    """AES-GCM with no associated data. The keychain uses an empty nonce, i.e. J0 = 0^128 (a 12-byte nonce
    N gives J0 = N || 00000001, which the tests use to compare with a standard implementation)."""
    ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    h = int.from_bytes(ecb.update(b"\x00" * 16), "big")
    mask = ecb.update(j0)
    ctr = _inc32(j0)
    out = bytearray()
    for i in range(0, len(data), 16):
        ks = ecb.update(ctr)
        ctr = _inc32(ctr)
        out += bytes(a ^ b for a, b in zip(ks, data[i:i + 16]))
    ct = bytes(out) if encrypt else data
    s = _ghash(h, _pad16(ct) + struct.pack(">QQ", 0, len(ct) * 8))
    t = bytes(a ^ b for a, b in zip(s.to_bytes(16, "big"), mask))
    if not encrypt and tag is not None and t != tag:
        raise ValueError("GCM tag mismatch")
    return bytes(out), t


def decrypt_item(v_data: bytes, class_keys: dict) -> tuple[int, bytes | None, str]:
    """(protection class, plaintext or None, reason) for one item's v_Data."""
    if len(v_data) < 12:
        return -1, None, "too short"
    _version, cls, klen = struct.unpack("<III", v_data[:12])
    wrapped, body = v_data[12:12 + klen], v_data[12 + klen:]
    ck = class_keys.get(cls)
    if not ck or b"KEY" not in ck:
        return cls, None, "class key not in the backup (bound to this device)"
    if ck.get(b"WRAP") != crypto.WRAP_PASSCODE:
        return cls, None, "class key needs the phone's hardware key"
    try:
        key = aes_key_unwrap(ck[b"KEY"], wrapped)
    except InvalidUnwrap:
        return cls, None, "item key could not be unwrapped (bound to this device)"
    if len(body) < 16:
        return cls, None, "too short"
    try:
        plain, _ = _gcm(key, body[:-16], encrypt=False, tag=body[-16:])
    except ValueError:
        return cls, None, "integrity check failed"
    return cls, plain, ""


def encrypt_item(attrs: dict, cls: int, class_key: bytes, item_key: bytes) -> bytes:
    """The inverse of decrypt_item (used to build synthetic test backups)."""
    ct, tag = _gcm(item_key, der_encode(attrs), encrypt=True)
    wrapped = aes_key_wrap(class_key, item_key)
    return struct.pack("<III", 3, cls, len(wrapped)) + wrapped + ct + tag


# ---------------------------------------------------------------------- DER
def _der_len(data: bytes, pos: int) -> tuple[int, int]:
    first = data[pos]
    pos += 1
    if first < 0x80:
        return first, pos
    n = first & 0x7F
    if not n or pos + n > len(data):
        raise ValueError("bad DER length")
    return int.from_bytes(data[pos:pos + n], "big"), pos + n


def _der_tlv(data: bytes, pos: int):
    tag = data[pos]
    length, pos = _der_len(data, pos + 1)
    if pos + length > len(data):
        raise ValueError("truncated DER value")
    return tag, data[pos:pos + length], pos + length


def der_decode(data: bytes) -> dict:
    """Decode the item's SET of SEQUENCE{UTF8String name, value}."""
    out = {}
    if not data:
        return out
    tag, body, _ = _der_tlv(data, 0)
    if tag not in (0x30, 0x31):
        return out
    pos = 0
    while pos < len(body):
        try:
            t, seq, pos = _der_tlv(body, pos)
        except (ValueError, IndexError):
            break
        if t not in (0x30, 0x31):
            continue
        sp, key, val = 0, None, None
        try:
            while sp < len(seq):
                it, iv, sp = _der_tlv(seq, sp)
                if key is None and it == 0x0C:
                    key = iv.decode("utf-8", "replace")
                    continue
                if it == 0x0C:
                    val = iv.decode("utf-8", "replace")
                elif it == 0x02:
                    val = int.from_bytes(iv, "big", signed=True)
                elif it == 0x01:
                    val = bool(iv and iv[0])
                elif it == 0x18:
                    val = iv.decode("ascii", "replace")
                else:
                    val = bytes(iv)
        except (ValueError, IndexError):
            pass
        if key is not None:
            out[key] = val
    return out


def _enc_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def der_encode(attrs: dict) -> bytes:
    items = []
    for k, v in attrs.items():
        kb = k.encode()
        if isinstance(v, bool):
            vb = b"\x01\x01" + (b"\xff" if v else b"\x00")
        elif isinstance(v, int):
            raw = v.to_bytes(max(1, (v.bit_length() + 8) // 8), "big", signed=True)
            vb = b"\x02" + _enc_len(len(raw)) + raw
        elif isinstance(v, str):
            raw = v.encode()
            vb = b"\x0c" + _enc_len(len(raw)) + raw
        else:
            raw = bytes(v)
            vb = b"\x04" + _enc_len(len(raw)) + raw
        inner = b"\x0c" + _enc_len(len(kb)) + kb + vb
        items.append(b"\x30" + _enc_len(len(inner)) + inner)
    body = b"".join(items)
    return b"\x31" + _enc_len(len(body)) + body


# ------------------------------------------------------------------ summary
_lock = threading.Lock()
_cache: dict = {}


def _date(v):
    if isinstance(v, str) and len(v) >= 14 and v[:14].isdigit():  # GeneralizedTime YYYYMMDDhhmmss[.f]Z
        try:
            return dt.datetime.strptime(v[:14], "%Y%m%d%H%M%S").replace(tzinfo=dt.timezone.utc).timestamp()
        except ValueError:
            return None
    return None


def _text(v):
    if v is None:
        return None
    if isinstance(v, (bytes, bytearray)):
        try:
            s = bytes(v).decode("utf-8")
            return s if s.isprintable() else None
        except UnicodeDecodeError:
            return None
    return str(v)


def load(backup) -> dict:
    """Decrypt every item once per backup (kept in memory only) and return the items with secrets."""
    if not backup or not backup.encrypted:
        return {"status": "not_encrypted"}
    if backup.locked:
        return {"status": "locked"}
    bf = backup.find(DOMAIN, PATH)
    if not bf:
        return {"status": "not_in_backup"}
    key = (str(backup.root), bf.file_id, bf.size)
    with _lock:
        if key in _cache:
            return _cache[key]
        pl = plistlib.loads(backup.read_bytes(bf))
        items = []
        for group in ("genp", "inet", "keys", "cert"):
            for idx, it in enumerate(pl.get(group) or []):
                if not isinstance(it, dict) or not isinstance(it.get("v_Data"), (bytes, bytearray)):
                    continue
                cls, plain, why = decrypt_item(bytes(it["v_Data"]), backup.keybag.class_keys)
                attrs = der_decode(plain) if plain else {}
                items.append({"ref": f"{group}:{idx}", "group": group, "cls": cls, "ok": plain is not None,
                              "why": why, "attrs": attrs})
        res = {"status": "ok", "file_id": bf.file_id, "items": items}
        _cache[key] = res
        return res


def summary(backup) -> dict:
    """Names only: counts per access group, Wi-Fi networks, website accounts, items not recoverable."""
    data = load(backup)
    if data.get("status") != "ok":
        return {"status": data["status"]}
    items = data["items"]
    groups: dict[str, dict] = {}
    wifi, web, other, locked = [], [], [], []
    for it in items:
        a = it["attrs"]
        if not it["ok"]:
            locked.append({"ref": it["ref"], "kind": it["group"], "cls": it["cls"],
                           "class": CLASS_NAMES.get(it["cls"], f"class {it['cls']}"), "why": it["why"]})
            continue
        agrp = _text(a.get("agrp")) or "(none)"
        g = groups.setdefault(agrp, {"agrp": agrp, "items": 0, "passwords": 0, "internet": 0, "keys": 0})
        g["items"] += 1
        g[{"genp": "passwords", "inet": "internet"}.get(it["group"], "keys")] += 1
        row = {"ref": it["ref"], "agrp": agrp, "service": _text(a.get("svce")), "account": _text(a.get("acct")),
               "server": _text(a.get("srvr")), "label": _text(a.get("labl")), "created": _date(a.get("cdat")),
               "modified": _date(a.get("mdat")), "deleted": a.get("tomb") in (1, True, "1", b"1"),
               "cls": it["cls"], "class": CLASS_NAMES.get(it["cls"], f"class {it['cls']}"),
               "has_secret": a.get("v_Data") not in (None, b"", "")}
        if it["group"] == "genp" and agrp == "apple" and row["service"] == "AirPort":
            wifi.append(row)
        elif it["group"] == "inet":
            web.append(row)
        elif it["group"] == "genp":
            other.append(row)
    return {"status": "ok", "total": len(items), "recoverable": len(items) - len(locked),
            "groups": sorted(groups.values(), key=lambda g: (-g["items"], g["agrp"])),
            "wifi": wifi, "web": web, "other": other, "not_recoverable": locked}


def reveal(backup, ref: str) -> dict:
    """The secret of one item, for display after the examiner asked for it. Never stored."""
    data = load(backup)
    if data.get("status") != "ok":
        raise ValueError("The keychain is not available in this backup.")
    for it in data["items"]:
        if it["ref"] == ref:
            if not it["ok"]:
                raise ValueError("This item cannot be opened from a backup.")
            a = it["attrs"]
            v = a.get("v_Data")
            text = _text(v)
            return {"ref": ref, "agrp": _text(a.get("agrp")), "service": _text(a.get("svce")),
                    "account": _text(a.get("acct")), "server": _text(a.get("srvr")),
                    "secret_text": text, "secret_base64": None if text is not None or v is None
                    else base64.b64encode(bytes(v) if not isinstance(v, str) else v.encode()).decode(),
                    "secret_bytes": len(v) if isinstance(v, (bytes, bytearray)) else len(str(v or ""))}
    raise ValueError("No such keychain item.")
