"""One person across all apps: contacts, iMessage/SMS/RCS handles, WhatsApp and call history merged.

Identifiers are normalised so one number written different ways matches:
  phone numbers become +<country code><number>. Numbers without a country code are taken as Indian (+91):
  a 10-digit number gets +91, an 11-digit number starting with 0 drops the 0 and gets +91, a 12-digit
  number starting with 91 gets a +. Numbers starting with + or 00 keep their own country code.
  Email addresses are lower-cased (a leading mailto: is dropped). WhatsApp JIDs become the phone number.
  Anything else (bank and shop sender IDs such as VM-HDFCBK, short codes) is kept as written, lower-cased.
Identifiers that appear on the same address-book card are one person; nothing else is merged.
WhatsApp is read through orchard.wa.Store (read-only); the other apps come from case.db.
"""
from __future__ import annotations

import json
import re

WA_APPS = ("WhatsApp", "WhatsApp Business")
_NON_DIGIT = re.compile(r"\D+")


def norm(value) -> str | None:
    """Canonical form of a phone number, email address or WhatsApp JID (see the module notes)."""
    if value is None:
        return None
    v = str(value).strip()
    if not v or v.lower() == "me":
        return None
    low = v.lower()
    for p in ("mailto:", "tel:", "sms:"):
        if low.startswith(p):
            v, low = v[len(p):].strip(), low[len(p):].strip()
    if low.endswith(("@s.whatsapp.net", "@c.us")):
        d = _NON_DIGIT.sub("", low.split("@", 1)[0])
        return "+" + d if d else None
    if low.endswith(("@g.us", "@lid", "@broadcast", "@newsletter")):
        return low  # groups and WhatsApp's hidden-number IDs are not phone numbers
    if "@" in low:
        return low
    d = _NON_DIGIT.sub("", v)
    letters = re.search(r"[A-Za-z]", v)
    if letters or len(d) < 7:
        return low  # sender IDs and short codes, as written
    if v.startswith("+"):
        return "+" + d
    if d.startswith("00"):
        return "+" + d[2:]
    if len(d) == 10:
        return "+91" + d
    if len(d) == 11 and d.startswith("0"):
        return "+91" + d[1:]
    if len(d) == 12 and d.startswith("91"):
        return "+" + d
    return d  # some other length: kept as digits rather than guessed


def kind_of(key: str) -> str:
    if key.startswith("+"):
        return "phone"
    if "@" in key:
        return "email"
    return "other"


class _Union:
    def __init__(self):
        self.parent: dict[str, str] = {}

    def find(self, x: str) -> str:
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def join(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


def _wa_contacts(store) -> tuple[list[dict], str | None]:
    """WhatsApp people from the WhatsApp database, or ([], reason) when it cannot be read."""
    if store is None:
        return [], "No WhatsApp chat database in this case."
    from .wa import Unavailable
    try:
        return store.contacts(), None
    except Unavailable as e:
        return [], str(e)


def _span(a, lo, hi):
    a[0] = lo if a[0] is None or (lo is not None and lo < a[0]) else a[0]
    a[1] = hi if a[1] is None or (hi is not None and hi > a[1]) else a[1]


_BUILT: dict = {}


def _build_key(con, store):
    """What the people list is made from: the case index (as of its last indexing) and the WhatsApp copy."""
    try:
        db = next((r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main"), "")
        at = con.execute("SELECT value FROM meta WHERE key='ingested_at'").fetchone()
        wa = None
        if store is not None and getattr(store, "path", None) is not None and store.path.exists():
            st = store.path.stat()
            wa = (str(store.path), st.st_size, st.st_mtime_ns)
        return (db, at[0] if at else None, wa) if db and at else None
    except Exception:
        return None


def build(con, store=None) -> dict:
    """Everyone in the case: {'people': [...], 'whatsapp_note': str|None}. Built once per indexing (it reads
    every contact, message sender and call), then reused; callers do not change the result."""
    key = _build_key(con, store)
    if key is not None and key in _BUILT:
        return _BUILT[key]
    res = _build(con, store)
    if key is not None:
        _BUILT.clear()  # one case at a time
        _BUILT[key] = res
    return res


def _build(con, store=None) -> dict:
    uf = _Union()
    raw: dict[str, set] = {}          # key -> identifiers as stored
    sources: dict[str, set] = {}      # key -> where it was seen
    names: dict[str, tuple] = {}      # key -> (name, source), best first
    contacts: dict[str, set] = {}     # key -> contact ids
    msgs: dict[str, dict] = {}        # key -> app -> count
    calls: dict[str, dict] = {}       # key -> app -> count
    span: dict[str, list] = {}

    def see(value, source):
        k = norm(value)
        if not k or k.endswith(("@g.us", "@broadcast", "@newsletter")):
            return None
        uf.find(k)
        raw.setdefault(k, set()).add(str(value))
        sources.setdefault(k, set()).add(source)
        span.setdefault(k, [None, None])
        return k

    def name(k, n, src, rank):
        if n and (k not in names or rank < names[k][2]):
            names[k] = (n, src, rank)

    for c in con.execute("SELECT id, name, phones, emails FROM contacts"):
        keys = []
        for item in json.loads(c["phones"] or "[]") + json.loads(c["emails"] or "[]"):
            k = see(item.get("value"), "Contacts")
            if k:
                keys.append(k)
                contacts.setdefault(k, set()).add(c["id"])
                name(k, c["name"], "address book", 0)
        for k in keys[1:]:
            uf.join(keys[0], k)

    wa_people, wa_note = _wa_contacts(store)
    wa: dict[str, dict] = {}
    if wa_people:
        for p in wa_people:
            k = see(p["jid"], "WhatsApp")
            if not k:
                continue
            wa[k] = p
            msgs.setdefault(k, {})
            msgs[k]["WhatsApp"] = msgs[k].get("WhatsApp", 0) + (p.get("total") or 0)
            _span(span[k], p.get("first"), p.get("last"))
            if p.get("wa_name"):
                name(k, p["wa_name"], "WhatsApp", 1)
            elif p.get("push_name"):
                name(k, "~" + p["push_name"], "WhatsApp push name", 2)

    skip = WA_APPS if wa_people else ("",)  # WhatsApp numbers come from its own database when it can be read
    q = ("SELECT c.app, c.ident, c.is_group, m.sender, m.direction, COUNT(*) AS n, MIN(m.ts) AS lo, MAX(m.ts) AS hi "
         "FROM messages m JOIN conversations c ON c.id = m.conv_id "
         f"WHERE c.app NOT IN ({','.join('?' * len(skip))}) GROUP BY c.id, m.sender, m.direction")
    for r in con.execute(q, skip):
        if r["is_group"]:
            if r["direction"] != "in":
                continue
            k = see(r["sender"], r["app"])
        else:
            k = see(r["ident"], r["app"])
        if not k:
            continue
        msgs.setdefault(k, {})
        msgs[k][r["app"]] = msgs[k].get(r["app"], 0) + r["n"]
        _span(span[k], r["lo"], r["hi"])

    for r in con.execute("SELECT app, address, name, COUNT(*) AS n, MIN(ts) AS lo, MAX(ts) AS hi FROM calls "
                         "GROUP BY app, address"):
        k = see(r["address"], "Calls")
        if not k:
            continue
        calls.setdefault(k, {})
        calls[k][r["app"] or "Phone"] = calls[k].get(r["app"] or "Phone", 0) + r["n"]
        _span(span[k], r["lo"], r["hi"])

    groups: dict[str, list] = {}
    for k in raw:
        groups.setdefault(uf.find(k), []).append(k)
    people = []
    for root, keys in groups.items():
        keys.sort(key=lambda k: ({"phone": 0, "email": 1}.get(kind_of(k), 2), k))
        best = sorted((names[k] for k in keys if k in names), key=lambda x: x[2])
        m_by_app: dict[str, int] = {}
        c_by_app: dict[str, int] = {}
        lo = hi = None
        for k in keys:
            for app, n in msgs.get(k, {}).items():
                m_by_app[app] = m_by_app.get(app, 0) + n
            for app, n in calls.get(k, {}).items():
                c_by_app[app] = c_by_app.get(app, 0) + n
            a = span.get(k) or [None, None]
            lo = a[0] if lo is None or (a[0] is not None and a[0] < lo) else lo
            hi = a[1] if hi is None or (a[1] is not None and a[1] > hi) else hi
        cids = sorted(set().union(*(contacts.get(k, set()) for k in keys)))
        wa_rec = [wa[k] for k in keys if k in wa]
        people.append({
            "id": root, "name": best[0][0] if best else (keys[0] if kind_of(keys[0]) == "phone" else sorted(raw[keys[0]])[0]),
            "name_source": best[0][1] if best else "identifier",
            "identifiers": [{"key": k, "kind": kind_of(k), "as_stored": sorted(raw[k]), "seen_in": sorted(sources[k])}
                            for k in keys],
            "contact_ids": cids, "in_contacts": bool(cids),
            "messages": m_by_app, "calls": c_by_app,
            "message_total": sum(m_by_app.values()), "call_total": sum(c_by_app.values()),
            "whatsapp": [{"jid": w["jid"], "chat": w.get("chat"), "groups": w.get("groups") or [],
                          "blocked": bool(w.get("blocked")), "push_name": w.get("push_name"),
                          "sent": w.get("sent"), "received": w.get("received"),
                          "group_messages": w.get("group_messages")} for w in wa_rec],
            "first_ts": lo, "last_ts": hi,
        })
    people.sort(key=lambda p: (-(p["message_total"] + p["call_total"]), p["name"].lower()))
    return {"people": people, "whatsapp_note": wa_note}


def listing(con, store=None, q: str | None = None) -> dict:
    res = build(con, store)
    items = res["people"]
    if q:
        ql = q.strip().lower()
        qk = norm(q)
        items = [p for p in items if ql in p["name"].lower() or any(
            ql in i["key"] or (qk and qk in i["key"]) or any(ql in s.lower() for s in i["as_stored"])
            for i in p["identifiers"])]
    apps = sorted({a for p in res["people"] for a in p["messages"]})
    call_apps = sorted({a for p in res["people"] for a in p["calls"]})
    return {"items": items, "total": len(res["people"]), "apps": apps, "call_apps": call_apps,
            "whatsapp_note": res["whatsapp_note"]}


def detail(con, store, pid: str) -> dict | None:
    """Everything about one person: identifiers, contact cards, chats, WhatsApp, calls and recent messages."""
    res = build(con, store)
    p = next((x for x in res["people"] if x["id"] == pid), None)
    if not p:
        return None
    keys = {i["key"] for i in p["identifiers"]}
    stored = sorted({s for i in p["identifiers"] for s in i["as_stored"]})
    marks = ",".join("?" * len(stored))
    cards = []
    for c in con.execute(f"SELECT * FROM contacts WHERE id IN ({','.join('?' * len(p['contact_ids'])) or 'NULL'})",
                         p["contact_ids"]):
        d = dict(c)
        d["phones"] = json.loads(d["phones"] or "[]")
        d["emails"] = json.loads(d["emails"] or "[]")
        cards.append(d)
    convs, conv_ids = [], []
    for c in con.execute("SELECT id, app, title, ident, is_group, participants, msg_count, first_ts, last_ts "
                         "FROM conversations ORDER BY last_ts DESC"):
        if c["is_group"]:
            members = {norm(x) for x in json.loads(c["participants"] or "[]")}
            if not members & keys:
                continue
        elif norm(c["ident"]) not in keys:
            continue
        d = dict(c)
        d.pop("participants")
        convs.append(d)
        conv_ids.append(c["id"])
    call_rows = [dict(r) for r in con.execute(f"SELECT * FROM calls WHERE address IN ({marks or 'NULL'}) "
                                              f"ORDER BY ts DESC", stored)]
    # messages with them: everything in one-to-one chats, and what they wrote in groups
    one2one = [c["id"] for c in convs if not c["is_group"]]
    groups = [c["id"] for c in convs if c["is_group"]]
    where, args = [], []
    if one2one:
        where.append(f"m.conv_id IN ({','.join('?' * len(one2one))})")
        args += one2one
    if groups and stored:
        where.append(f"(m.conv_id IN ({','.join('?' * len(groups))}) AND m.sender IN ({marks}))")
        args += groups + stored
    recent = []
    if where:
        recent = [dict(r) for r in con.execute(
            "SELECT m.id, m.conv_id, m.app, m.ts, m.direction, m.sender_name, m.body, m.kind, m.flags, "
            "c.title AS conv_title FROM messages m JOIN conversations c ON c.id = m.conv_id "
            f"WHERE {' OR '.join(where)} ORDER BY m.ts DESC, m.id DESC LIMIT 200", args)]
    return {**p, "contacts": cards, "conversations": convs, "call_list": call_rows, "recent": recent,
            "whatsapp_note": res["whatsapp_note"]}
