"""Helpers shared by parsers: identifier normalisation and typedstream text."""
from __future__ import annotations

import re

_DIGITS = re.compile(r"\D+")


def norm_identifier(value: str | None) -> str | None:
    """Normalise a phone number, email or WhatsApp JID for matching.

    Phone numbers are reduced to their last 10 digits so +91 98450 22331,
    09845022331 and 919845022331@s.whatsapp.net all match one contact.
    """
    if not value:
        return None
    v = str(value).strip()
    if "@" in v and not v.endswith(("@s.whatsapp.net", "@c.us", "@lid")):
        if v.endswith("@g.us"):
            return v.lower()
        return v.lower()  # email
    if "@" in v:
        v = v.split("@", 1)[0]
    digits = _DIGITS.sub("", v)
    if len(digits) >= 7:
        return digits[-10:]
    return v.lower()


def decode_attributed_body(blob) -> str | None:
    """Extract the plain string from an NSAttributedString typedstream blob.

    iOS 16+ often leaves message.text NULL and stores the text here.
    """
    if not blob:
        return None
    b = bytes(blob)
    i = b.find(b"NSString")
    if i < 0:
        return None
    j = b.find(b"+", i + 8, i + 20)
    if j < 0:
        return None
    j += 1
    if j >= len(b):
        return None
    n = b[j]
    j += 1
    if n == 0x81:
        n = int.from_bytes(b[j:j + 2], "little")
        j += 2
    elif n == 0x82:
        n = int.from_bytes(b[j:j + 4], "little")
        j += 4
    elif n >= 0x80:
        return None
    if n <= 0 or j + n > len(b):
        return None
    return b[j:j + n].decode("utf-8", "replace")


def sms_attachment_location(filename: str | None) -> tuple[str, str] | None:
    """Map sms.db attachment.filename to (domain, relativePath) in the backup."""
    if not filename:
        return None
    f = filename
    for prefix in ("~/", "/var/mobile/", "/private/var/mobile/"):
        if f.startswith(prefix):
            f = f[len(prefix):]
            break
    return ("MediaDomain", f)


# ------------------------------------------------- helpers for the artifact parsers
def cocoa_or_unix(value) -> float | None:
    """Unix seconds from a time stored either as Mac absolute time or, in newer iOS builds, as Unix time.

    Rule from iLEAPP (scripts/artifacts/safariHistory.py, safariTabs.py): Mac absolute values for
    any date before 2032 stay below 978307200 while Unix values for any date after 2001 are above it,
    so the magnitude tells the two encodings apart. Null and zero give None.
    """
    from ..util import MAC_EPOCH_OFFSET, mac_to_unix
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v == 0:
        return None
    return v if v > MAC_EPOCH_OFFSET else mac_to_unix(v)


def select_list(cols: set, wanted, alias: str = "") -> str:
    """SELECT list naming every wanted column; one the table lacks is selected as NULL under its name,
    so rows always carry every key and a missing column across iOS versions never breaks the query."""
    p = alias + "." if alias else ""
    return ", ".join(f"{p}{c}" if c in cols else f"NULL AS {c}" for c in wanted)


def raw_value(v):
    """A stored value made JSON-safe for the "as stored" view: blobs become their size and first bytes."""
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
        return {"$bytes": len(b), "hex": b[:48].hex()}
    return v


def raw_row(row) -> dict:
    return {k: raw_value(row[k]) for k in row.keys()}
