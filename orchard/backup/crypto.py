"""iOS backup keybag handling and AES helpers (iOS 10.2+ backup format).

Key derivation for encrypted backups:
    k1  = PBKDF2-HMAC-SHA256(password, DPSL, DPIC)   # ~10,000,000 rounds on real backups
    key = PBKDF2-HMAC-SHA1(k1, SALT, ITER)
Class keys are AES-key-wrapped (RFC 3394) with `key`; per-file keys are wrapped
with a class key; content is AES-256-CBC with a zero IV.
"""
from __future__ import annotations

import hashlib
import struct

try:  # cryptography ships with pymobiledevice3; needed only for encrypted backups
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.keywrap import (
        InvalidUnwrap,
        aes_key_unwrap,
        aes_key_wrap,
    )
    HAVE_CRYPTO = True
except Exception:  # pragma: no cover
    HAVE_CRYPTO = False
    InvalidUnwrap = Exception  # type: ignore

WRAP_DEVICE = 1
WRAP_PASSCODE = 2
_CLASSKEY_TAGS = {b"CLAS", b"WRAP", b"WPKY", b"KTYP", b"PBKY"}
ZERO_IV = b"\x00" * 16


class CryptoUnavailable(RuntimeError):
    pass


class WrongPassword(ValueError):
    pass


def _need_crypto():
    if not HAVE_CRYPTO:
        raise CryptoUnavailable(
            "Encrypted backups need the 'cryptography' package (pip install cryptography)."
        )


def tlv_blocks(data: bytes):
    i = 0
    n = len(data)
    while i + 8 <= n:
        tag = data[i:i + 4]
        length = struct.unpack(">L", data[i + 4:i + 8])[0]
        yield tag, data[i + 8:i + 8 + length]
        i += 8 + length


def build_tlv(items) -> bytes:
    out = bytearray()
    for tag, val in items:
        if isinstance(val, int):
            val = struct.pack(">L", val)
        out += tag + struct.pack(">L", len(val)) + val
    return bytes(out)


class Keybag:
    def __init__(self, data: bytes):
        self.attrs: dict[bytes, object] = {}
        self.class_keys: dict[int, dict] = {}
        self.uuid = None
        self.wrap = None
        self.type = None
        self.unlocked = False
        current = None
        for tag, val in tlv_blocks(data):
            v = struct.unpack(">L", val)[0] if len(val) == 4 else val
            if tag == b"TYPE":
                self.type = v
            elif tag == b"UUID" and self.uuid is None:
                self.uuid = v
            elif tag == b"WRAP" and self.wrap is None:
                self.wrap = v
            elif tag == b"UUID":
                if current is not None and b"CLAS" in current:
                    self.class_keys[current[b"CLAS"]] = current
                current = {b"UUID": v}
            elif current is not None and tag in _CLASSKEY_TAGS:
                current[tag] = v
            else:
                self.attrs[tag] = v
        if current is not None and b"CLAS" in current:
            self.class_keys[current[b"CLAS"]] = current

    @property
    def iterations(self) -> tuple[int, int]:
        return int(self.attrs.get(b"DPIC", 0) or 0), int(self.attrs.get(b"ITER", 0) or 0)

    def derive_key(self, password: str | bytes) -> bytes:
        if isinstance(password, str):
            password = password.encode("utf-8")
        dpsl = self.attrs.get(b"DPSL")
        dpic = self.attrs.get(b"DPIC")
        salt = self.attrs[b"SALT"]
        it = self.attrs[b"ITER"]
        if dpsl and dpic:  # iOS 10.2+
            password = hashlib.pbkdf2_hmac("sha256", password, dpsl, int(dpic), 32)
        return hashlib.pbkdf2_hmac("sha1", password, salt, int(it), 32)

    def unlock(self, password: str | bytes) -> None:
        _need_crypto()
        key = self.derive_key(password)
        any_unwrapped = False
        for ck in self.class_keys.values():
            if b"WPKY" not in ck:
                continue
            if ck.get(b"WRAP", 0) & WRAP_PASSCODE:
                try:
                    ck[b"KEY"] = aes_key_unwrap(key, ck[b"WPKY"])
                    any_unwrapped = True
                except InvalidUnwrap as e:
                    raise WrongPassword("The backup password is incorrect.") from e
        if not any_unwrapped:
            raise WrongPassword("No class keys could be unwrapped with this password.")
        self.unlocked = True

    def unwrap_key(self, protection_class: int, wrapped: bytes) -> bytes:
        _need_crypto()
        ck = self.class_keys.get(protection_class)
        if not ck or b"KEY" not in ck:
            raise KeyError(f"class key {protection_class} not available")
        return aes_key_unwrap(ck[b"KEY"], wrapped)

    def unwrap_persistent_key(self, blob: bytes) -> bytes:
        """`blob` is 4-byte little-endian protection class + wrapped key."""
        cls = struct.unpack("<L", blob[:4])[0]
        return self.unwrap_key(cls, blob[4:])


def strip_pkcs7(b: bytes) -> bytes:
    if not b:
        return b
    n = b[-1]
    if 1 <= n <= 16 and b[-n:] == bytes([n]) * n:
        return b[:-n]
    return b


def aes_cbc_decrypt(key: bytes, data: bytes) -> bytes:
    _need_crypto()
    d = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV)).decryptor()
    return d.update(data) + d.finalize()


def aes_cbc_encrypt(key: bytes, data: bytes) -> bytes:
    """Used only by the synthetic test-backup generator."""
    _need_crypto()
    pad = 16 - len(data) % 16
    data = data + bytes([pad]) * pad
    e = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV)).encryptor()
    return e.update(data) + e.finalize()


def decrypt_stream(key: bytes, src, dst, plain_size: int | None = None, chunk=4 * 1024 * 1024) -> int:
    """Stream-decrypt `src` file object into `dst`; returns bytes written."""
    _need_crypto()
    d = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV)).decryptor()
    written = 0
    pending = b""
    while True:
        b = src.read(chunk)
        if not b:
            break
        out = pending + d.update(b)
        # hold back the last block so padding can be removed at the end
        pending, out = out[-16:], out[:-16]
        dst.write(out)
        written += len(out)
    tail = strip_pkcs7(pending + d.finalize()) if plain_size is None else pending + d.finalize()
    dst.write(tail)
    written += len(tail)
    if plain_size is not None and 0 <= plain_size < written:
        dst.truncate(plain_size)
        written = plain_size
    return written


def iter_decrypt(key: bytes, path, plain_size: int | None = None, chunk=4 * 1024 * 1024):
    """Decrypt a backup blob file chunk by chunk (AES-256-CBC, zero IV), yielding plaintext."""
    _need_crypto()
    d = Cipher(algorithms.AES(key), modes.CBC(ZERO_IV)).decryptor()
    pending, given = b"", 0
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            out = pending + d.update(b)
            pending, out = out[-16:], out[:-16]
            if plain_size is not None and given + len(out) > plain_size:
                out = out[:max(0, plain_size - given)]
            if out:
                given += len(out)
                yield out
    tail = pending + d.finalize()
    if plain_size is None:
        tail = strip_pkcs7(tail)
    else:
        tail = tail[:max(0, plain_size - given)]
    if tail:
        yield tail


def wrap_key(kek: bytes, key: bytes) -> bytes:
    _need_crypto()
    return aes_key_wrap(kek, key)
