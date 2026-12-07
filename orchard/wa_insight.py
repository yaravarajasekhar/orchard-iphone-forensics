"""WhatsApp analysis pages modelled on WAInsight by Akhil Dara (github.com/akhil-dara/WAInsight, MIT):
dashboard, links, locations, documents, in-chat find, group event codes and table exports.

Everything reads the read-only working copy through `wa.Store`. Values are shown as stored; where a meaning is
derived (a risky link, a risky file type) the rule is returned with the row so the examiner can see why.
"""
from __future__ import annotations

import csv
import datetime
import io
import re
import urllib.parse

from .util import mac_to_unix
from .wa import MAC_EPOCH, MEDIA_TYPES, ORPHAN, TYPES, TYPE_LABEL, chat_kind

URL_RE = re.compile(r"(?i)\b((?:https?://|www\.)[^\s<>\"'()\[\]{}]+[^\s<>\"'()\[\]{}.,;:!?])")
SHORTENERS = {"bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "buff.ly", "cutt.ly", "rb.gy", "shorturl.at",
              "tiny.cc", "rebrand.ly", "t.ly", "s.id", "v.gd", "lnkd.in", "bitly.com", "short.io", "wa.link", "surl.li"}
RISKY_TLDS = {"zip", "mov", "xyz", "top", "click", "country", "kim", "gq", "ml", "cf", "tk", "ga", "work", "rest", "fit",
              "loan", "men", "date", "racing", "win", "review", "stream", "download", "bid", "cam", "icu", "buzz", "monster"}
RISKY_EXT = {"apk", "exe", "msi", "bat", "cmd", "ps1", "sh", "jar", "vbs", "scr", "dll", "js", "hta", "lnk", "iso",
             "img", "dmg", "pkg", "ipa", "mobileconfig", "xapk", "apks", "com", "pif", "reg"}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _chat_map(st, con) -> dict:
    return {c["id"]: c for c in st._chat_names(con)}


def _chat(chats, sid) -> dict:
    return chats.get(sid) or {"id": ORPHAN, "name": "Messages without a chat", "kind": "orphan"}


def _sender_name(st, r, names, members) -> dict:
    s = st._sender(r, names, members)
    return {"name": s["name"], "jid": s.get("jid")}


# ---------------------------------------------------------------- dashboard
def dashboard(st, tz_minutes: int = 0) -> dict:
    con = st.db()
    try:
        names, members = st._names(con), st._members(con)
        owner = st.owner(con)
        off = MAC_EPOCH + int(tz_minutes) * 60
        mc = st.cols(con, "ZWAMESSAGE")
        # one pass over the messages for the totals, the kinds and every per-kind card
        star = "SUM(ZSTARRED = 1)" if "ZSTARRED" in mc else "0"
        tot = [0, 0, None, None]
        by_type, per_code, starred, links = {}, {}, 0, 0
        for code, n, nd, out, lo, hi, ns, nl in con.execute(
                f"SELECT ZMESSAGETYPE, COUNT(*), SUM(ZMESSAGEDATE > 0), SUM(ZMESSAGEDATE > 0 AND ZISFROMME = 1), "
                f"MIN(CASE WHEN ZMESSAGEDATE > 0 THEN ZMESSAGEDATE END), MAX(CASE WHEN ZMESSAGEDATE > 0 THEN ZMESSAGEDATE END), "
                f"{star}, SUM(ZMESSAGETYPE = 7 OR ZTEXT LIKE '%http%') FROM ZWAMESSAGE GROUP BY ZMESSAGETYPE"):
            k = TYPES.get(code, "other")
            e = by_type.setdefault(k, {"kind": k, "label": TYPE_LABEL.get(k, f"Other ({code})"), "n": 0, "codes": []})
            e["n"] += n
            e["codes"].append(code)
            per_code[code] = per_code.get(code, 0) + n
            tot[0] += nd or 0
            tot[1] += out or 0
            if lo is not None and (tot[2] is None or lo < tot[2]):
                tot[2] = lo
            if hi is not None and (tot[3] is None or hi > tot[3]):
                tot[3] = hi
            starred += ns or 0
            links += nl or 0
        # one GROUP BY local hour (an integer, cheaper than date strings) gives the busiest days and the weekday x hour grid
        hours = [[0] * 24 for _ in range(7)]
        per_day: dict = {}
        epoch = datetime.datetime(1970, 1, 1)
        for hb, n in con.execute("SELECT CAST((ZMESSAGEDATE + ?) / 3600 AS INTEGER), COUNT(*) FROM ZWAMESSAGE "
                                 "WHERE ZMESSAGEDATE > 0 GROUP BY 1", (off,)):
            try:
                t = epoch + datetime.timedelta(hours=hb)
            except (OverflowError, TypeError):  # outside the calendar: counted, like SQLite's NULL date
                per_day[None] = per_day.get(None, 0) + n
                continue
            d = t.date().isoformat()
            per_day[d] = per_day.get(d, 0) + n
            hours[t.weekday()][t.hour] += n  # rows here start on Monday
        days = sorted(per_day.items(), key=lambda x: -x[1])
        chats = _chat_map(st, con)
        top_chats = []
        for sid, n, out in con.execute("SELECT ZCHATSESSION, COUNT(*), SUM(ZISFROMME = 1) FROM ZWAMESSAGE "
                                       "GROUP BY ZCHATSESSION ORDER BY COUNT(*) DESC LIMIT 15"):
            c = _chat(chats, sid)
            top_chats.append({"chat": c["id"], "name": c["name"], "kind": c.get("kind"), "n": n, "sent": out or 0})
        senders: dict = {}
        for sid, fm, fj, gm, push, n in con.execute(
                "SELECT ZCHATSESSION, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZPUSHNAME, COUNT(*) FROM ZWAMESSAGE "
                "WHERE ZMESSAGETYPE NOT IN (6, 10) GROUP BY ZISFROMME, ZFROMJID, ZGROUPMEMBER"):
            r = {"ZISFROMME": fm, "ZFROMJID": fj, "ZGROUPMEMBER": gm, "ZPUSHNAME": push}
            s = _sender_name(st, r, names, members)
            key = owner if fm else s["jid"]
            e = senders.setdefault(key, {"jid": key, "name": "You" if fm else s["name"], "n": 0, "me": bool(fm)})
            e["n"] += n
        top_senders = sorted(senders.values(), key=lambda x: -x["n"])[:15]
        q = lambda sql: con.execute(sql).fetchone()[0] or 0  # noqa: E731
        c = lambda *codes: sum(per_code.get(x, 0) for x in codes)  # noqa: E731
        quoted = sum(len(v) for v in st.quote_index(con).values())
        n_days = len(days)
        busiest_hour = max(range(24), key=lambda h: sum(hours[d][h] for d in range(7))) if tot[0] else None
        cards = {
            "messages": tot[0] or 0, "sent": tot[1] or 0, "received": (tot[0] or 0) - (tot[1] or 0),
            "chats": q("SELECT COUNT(*) FROM ZWACHATSESSION"),
            "groups": q("SELECT COUNT(*) FROM ZWACHATSESSION WHERE ZCONTACTJID LIKE '%@g.us'"),
            "channels": q("SELECT COUNT(*) FROM ZWACHATSESSION WHERE ZCONTACTJID LIKE '%@newsletter'"),
            "media": c(*MEDIA_TYPES),
            "deleted": c(14),
            "starred": starred,
            "locations": c(5),
            "links": links,
            "documents": c(8),
            "polls": c(46),
            "calls_in_chat": c(59),
            "view_once": c(38, 39, 53),
            "replies": quoted,
            "contacts": len([j for j in names if chat_kind(j) == "individual"]),
        }
        return {
            "cards": cards, "first_ts": mac_to_unix(tot[2]), "last_ts": mac_to_unix(tot[3]),
            "active_days": n_days, "avg_per_day": round((tot[0] or 0) / n_days, 1) if n_days else 0,
            "peak_day": {"d": days[0][0], "n": days[0][1]} if days else None, "busiest_hour": busiest_hour,
            "by_type": sorted(by_type.values(), key=lambda e: -e["n"]), "hours": hours, "weekdays": WEEKDAYS,
            "top_chats": top_chats, "top_senders": top_senders, "tz": int(tz_minutes),
        }
    finally:
        con.close()


# ---------------------------------------------------------------- links
def _domain(url: str) -> str:
    u = url if "://" in url else "http://" + url
    try:
        host = (urllib.parse.urlsplit(u).hostname or "").lower()
    except ValueError:
        host = ""
    return host[4:] if host.startswith("www.") else host


def link_risk(url: str) -> str | None:
    """Why a link deserves a second look, or None. Rules only; nothing is fetched."""
    d = _domain(url)
    if not d:
        return None
    if d in SHORTENERS:
        return "link shortener (hides the real address)"
    if re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", d):
        return "address is a bare IP number"
    if "xn--" in d:
        return "internationalised domain (punycode), can imitate another name"
    tld = d.rsplit(".", 1)[-1]
    if tld in RISKY_TLDS:
        return f"top-level domain .{tld} is common in spam and phishing"
    if re.search(r"(?i)\.(apk|exe|ipa|mobileconfig|scr|bat)(\?|$)", url):
        return "link points straight to an installable file"
    return None


def links(st, q: str = "", domain: str = "", chat: int | None = None, risky: bool = False) -> dict:
    con = st.db()
    try:
        names, members = st._names(con), st._members(con)
        st.owner(con)
        chats = _chat_map(st, con)
        data = {}
        if st.has(con, "ZWAMESSAGEDATAITEM"):
            dc = st.cols(con, "ZWAMESSAGEDATAITEM")
            g = lambda c: c if c in dc else f"NULL AS {c}"  # noqa: E731
            for r in con.execute(f"SELECT ZMESSAGE, {g('ZCONTENT1')}, {g('ZMATCHEDTEXT')}, {g('ZTITLE')}, {g('ZSUMMARY')} "
                                 "FROM ZWAMESSAGEDATAITEM"):
                data.setdefault(r[0], []).append({"url": r[1] or r[2], "title": r[3], "summary": r[4]})
        cond, args = "(ZMESSAGETYPE = 7 OR ZTEXT LIKE '%http%' OR ZTEXT LIKE '%www.%')", []
        if data:
            cond = f"({cond} OR Z_PK IN (SELECT ZMESSAGE FROM ZWAMESSAGEDATAITEM))"
        if chat is not None:
            c, w = st._chat_where(chat)
            cond += f" AND {c}"
            args += list(w)
        rows = con.execute(f"SELECT Z_PK, ZCHATSESSION, ZMESSAGEDATE, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZPUSHNAME, ZTEXT "
                           f"FROM ZWAMESSAGE WHERE {cond} ORDER BY ZMESSAGEDATE DESC", args).fetchall()
        items, by_domain = [], {}
        ql = (q or "").lower()
        for r in rows:
            r = dict(r)
            found = {}
            for d in data.get(r["Z_PK"], []):
                if d["url"]:
                    found[d["url"]] = d
            for u in URL_RE.findall(r["ZTEXT"] or ""):
                found.setdefault(u, {"url": u, "title": None, "summary": None})
            if not found:
                continue
            snd = _sender_name(st, r, names, members)
            c = _chat(chats, r["ZCHATSESSION"])
            for url, d in found.items():
                dom = _domain(url)
                why = link_risk(url)
                by_domain[dom] = by_domain.get(dom, 0) + 1
                it = {"pk": r["Z_PK"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(r["ZMESSAGEDATE"]),
                      "from_me": bool(r["ZISFROMME"]), "sender": snd["name"], "sender_jid": snd["jid"], "url": url,
                      "domain": dom, "title": d.get("title"), "summary": d.get("summary"), "risk": why,
                      "source": "ZWAMESSAGEDATAITEM" if d.get("title") or d.get("summary") or url in
                      {x["url"] for x in data.get(r["Z_PK"], [])} else "ZWAMESSAGE.ZTEXT"}
                if domain and dom != domain:
                    continue
                if risky and not why:
                    continue
                if ql and ql not in url.lower() and ql not in (d.get("title") or "").lower() and ql not in snd["name"].lower():
                    continue
                items.append(it)
        doms = sorted(({"domain": k, "n": v, "risk": link_risk("http://" + k)} for k, v in by_domain.items()),
                      key=lambda x: (-x["n"], x["domain"]))
        return {"items": items, "domains": doms, "total": sum(by_domain.values()),
                "risky": sum(1 for x in items if x["risk"])}
    finally:
        con.close()


# ---------------------------------------------------------------- locations
def locations(st, chat: int | None = None) -> dict:
    con = st.db()
    try:
        if not st.has(con, "ZWAMEDIAITEM"):
            return {"items": []}
        names, members = st._names(con), st._members(con)
        st.owner(con)
        chats = _chat_map(st, con)
        mc = st.cols(con, "ZWAMEDIAITEM")
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        g = lambda c: f"mi.{c}" if c in mc else "NULL"  # noqa: E731
        cond, args = "m.ZMESSAGETYPE = 5", []
        if chat is not None:
            c, w = st._chat_where(chat)
            cond += " AND " + c.replace("ZCHATSESSION", "m.ZCHATSESSION")
            args += list(w)
        rows = con.execute(
            f"SELECT m.Z_PK, m.ZCHATSESSION, m.ZMESSAGEDATE, m.ZISFROMME, m.ZFROMJID, m.ZGROUPMEMBER, m.ZPUSHNAME, m.ZTEXT, "
            f"{g('ZLATITUDE')} lat, {g('ZLONGITUDE')} lon, {g('ZTITLE')} title, {g('ZHACCURACY')} acc, "
            f"{g('ZMOVIEDURATION')} dur FROM ZWAMESSAGE m LEFT JOIN ZWAMEDIAITEM mi ON {on} WHERE {cond} "
            f"ORDER BY m.ZMESSAGEDATE DESC", args).fetchall()
        out = []
        for r in rows:
            r = dict(r)
            snd = _sender_name(st, r, names, members)
            c = _chat(chats, r["ZCHATSESSION"])
            out.append({"pk": r["Z_PK"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(r["ZMESSAGEDATE"]),
                        "from_me": bool(r["ZISFROMME"]), "sender": snd["name"], "lat": r["lat"], "lon": r["lon"],
                        "title": r["title"] or r["ZTEXT"], "accuracy": r["acc"], "duration": r["dur"]})
        return {"items": out}
    finally:
        con.close()


def kml(items: list, title: str) -> str:
    from html import escape
    pts = []
    for it in items:
        if it.get("lat") is None or it.get("lon") is None:
            continue
        name = escape(it.get("title") or f"Message {it['pk']}")
        desc = escape(f"{it['sender']} in {it['chat_name']}, ZWAMESSAGE row {it['pk']}")
        pts.append(f"<Placemark><name>{name}</name><description>{desc}</description>"
                   f"<Point><coordinates>{it['lon']},{it['lat']},0</coordinates></Point></Placemark>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<kml xmlns="http://www.opengis.net/kml/2.2"><Document>'
            f"<name>{escape(title)}</name>" + "".join(pts) + "</Document></kml>\n")


# ---------------------------------------------------------------- documents
def documents(st, ext: str = "", risky: bool = False, q: str = "") -> dict:
    con = st.db()
    try:
        if not st.has(con, "ZWAMEDIAITEM"):
            return {"items": [], "exts": []}
        names, members = st._names(con), st._members(con)
        st.owner(con)
        chats = _chat_map(st, con)
        mc = st.cols(con, "ZWAMEDIAITEM")
        on = "mi.ZMESSAGE = m.Z_PK" if "ZMESSAGE" in mc else "m.ZMEDIAITEM = mi.Z_PK"
        from .wa import MEDIA_COLS
        rows = con.execute(f"SELECT {st.sel(con, 'ZWAMEDIAITEM', MEDIA_COLS, 'mi')}, m.Z_PK AS msg, m.ZCHATSESSION AS chat, "
                           f"m.ZMESSAGEDATE AS date, m.ZISFROMME, m.ZFROMJID, m.ZGROUPMEMBER, m.ZPUSHNAME "
                           f"FROM ZWAMEDIAITEM mi JOIN ZWAMESSAGE m ON {on} WHERE m.ZMESSAGETYPE = 8 "
                           f"ORDER BY m.ZMESSAGEDATE DESC").fetchall()
        items, exts = [], {}
        ql = (q or "").lower()
        for r in rows:
            r = dict(r)
            info = st._media_info(r, "document")
            name = r.get("ZTITLE") or info.get("name") or ""
            stored = info.get("name") or ""
            e = (stored.rsplit(".", 1)[-1] if "." in stored else name.rsplit(".", 1)[-1] if "." in name else "").lower()
            exts[e] = exts.get(e, 0) + 1
            danger = e in RISKY_EXT or bool(re.search(r"(?i)\.(" + "|".join(RISKY_EXT) + r")$", name))
            if ext and e != ext:
                continue
            if risky and not danger:
                continue
            if ql and ql not in name.lower() and ql not in stored.lower():
                continue
            snd = _sender_name(st, r, names, members)
            c = _chat(chats, r["chat"])
            items.append({**info, "msg": r["msg"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(r["date"]),
                          "from_me": bool(r["ZISFROMME"]), "sender": snd["name"], "title": name, "ext": e,
                          "risky": danger})
        return {"items": items, "exts": sorted(({"ext": k, "n": v, "risky": k in RISKY_EXT} for k, v in exts.items()),
                                               key=lambda x: (-x["n"], x["ext"]))}
    finally:
        con.close()


# ---------------------------------------------------------------- find in one chat
def chat_find(st, chat: int, q: str = "", sender: str | None = None, since: float | None = None,
              until: float | None = None, kind: str | None = None, case_sensitive: bool = False,
              tz_minutes: int = 0, limit: int = 5000) -> dict:
    """Every message in one chat matching words and/or filters, oldest first, with counts per sender and per day
    (so the panel can show them as chips). Words are matched as a substring of the text and media title."""
    con = st.db()
    try:
        names, members = st._names(con), st._members(con)
        st.owner(con)
        cond, args = st._chat_where(chat)
        conds, args = [cond], list(args)
        if sender:
            c, w = st._sender_cond(con, sender)
            conds.append(c)
            args += list(w)
        if since is not None:
            conds.append("ZMESSAGEDATE >= ?")
            args.append(float(since) - MAC_EPOCH)
        if until is not None:
            conds.append("ZMESSAGEDATE < ?")
            args.append(float(until) - MAC_EPOCH)
        if kind:
            codes = [k for k, v in TYPES.items() if v == kind]
            conds.append(f"ZMESSAGETYPE IN ({','.join('?' * len(codes)) or 'NULL'})")
            args += codes
        q = (q or "").strip()
        mc = st.cols(con, "ZWAMEDIAITEM")
        title = "(SELECT mi.ZTITLE FROM ZWAMEDIAITEM mi WHERE mi.Z_PK = ZWAMESSAGE.ZMEDIAITEM)" if "ZTITLE" in mc else "NULL"
        if q:
            if case_sensitive:
                conds.append(f"(instr(ZTEXT, ?) > 0 OR instr({title}, ?) > 0)")
            else:
                conds.append(f"(instr(lower(ZTEXT), lower(?)) > 0 OR instr(lower({title}), lower(?)) > 0)")
            args += [q, q]
        rows = con.execute(f"SELECT Z_PK, ZMESSAGEDATE, ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZPUSHNAME, ZTEXT, ZMESSAGETYPE, "
                           f"{title} AS title FROM ZWAMESSAGE WHERE {' AND '.join(conds)} "
                           f"ORDER BY ZMESSAGEDATE, Z_PK LIMIT ?", (*args, int(limit) + 1)).fetchall()
        more = len(rows) > int(limit)
        rows = rows[:int(limit)]
        items, by_sender, by_day = [], {}, {}
        off = int(tz_minutes) * 60
        import datetime as _dt
        for r in rows:
            r = dict(r)
            s = _sender_name(st, r, names, members)
            key = "me" if r["ZISFROMME"] else (s["jid"] or s["name"])
            e = by_sender.setdefault(key, {"jid": s["jid"], "name": "You" if r["ZISFROMME"] else s["name"], "n": 0})
            e["n"] += 1
            ts = mac_to_unix(r["ZMESSAGEDATE"])
            day = _dt.datetime.fromtimestamp((ts or 0) + off, _dt.timezone.utc).strftime("%Y-%m-%d") if ts else ""
            by_day[day] = by_day.get(day, 0) + 1
            text = r["ZTEXT"] or r["title"] or TYPE_LABEL.get(TYPES.get(r["ZMESSAGETYPE"], ""), "")
            snip = text
            if q and text:
                i = (text if case_sensitive else text.lower()).find(q if case_sensitive else q.lower())
                if i >= 0:
                    a = max(0, i - 50)
                    snip = ("…" if a else "") + text[a:i] + "⁣[" + text[i:i + len(q)] + "]⁣" + text[i + len(q):i + len(q) + 70] \
                        + ("…" if i + len(q) + 70 < len(text) else "")
            elif len(snip or "") > 140:
                snip = snip[:140] + "…"
            items.append({"pk": r["Z_PK"], "ts": ts, "from_me": bool(r["ZISFROMME"]), "sender": e["name"], "snip": snip,
                          "kind": TYPES.get(r["ZMESSAGETYPE"], "other"), "day": day})
        return {"items": items, "more": more, "senders": sorted(by_sender.values(), key=lambda x: -x["n"]),
                "days": sorted(({"d": k, "n": v} for k, v in by_day.items()), key=lambda x: x["d"])}
    finally:
        con.close()


# ---------------------------------------------------------------- group event codes
def event_codes(st) -> dict:
    """Each ZGROUPEVENTTYPE value in this database with a count and an example, so its meaning can be read from the
    examples. iOS keeps no lookup table for these codes (iLEAPP whatsAppExtended.py), so no label is guessed."""
    con = st.db()
    try:
        if "ZGROUPEVENTTYPE" not in st.cols(con, "ZWAMESSAGE"):
            return {"items": [], "member_changes": []}
        chats = _chat_map(st, con)
        out = []
        for code, n, pk in con.execute("SELECT ZGROUPEVENTTYPE, COUNT(*), MIN(Z_PK) FROM ZWAMESSAGE WHERE ZMESSAGETYPE = 6 "
                                       "GROUP BY ZGROUPEVENTTYPE ORDER BY COUNT(*) DESC"):
            ex = con.execute("SELECT ZCHATSESSION, ZMESSAGEDATE, ZTEXT FROM ZWAMESSAGE WHERE Z_PK = ?", (pk,)).fetchone()
            c = _chat(chats, ex[0])
            out.append({"code": code, "n": n, "example_pk": pk, "chat": c["id"], "chat_name": c["name"],
                        "ts": mac_to_unix(ex[1]), "text": ex[2]})
        changes = []
        if st.has(con, "ZWAGROUPMEMBERSCHANGE"):
            cc = st.cols(con, "ZWAGROUPMEMBERSCHANGE")
            g = lambda c: c if c in cc else f"NULL AS {c}"  # noqa: E731
            names = st._names(con)
            for r in con.execute(f"SELECT Z_PK, {g('ZCHANGEDATE')}, {g('ZCHANGETYPE')}, {g('ZGROUPJID')}, {g('ZMEMBERJIDS')} "
                                 "FROM ZWAGROUPMEMBERSCHANGE ORDER BY ZCHANGEDATE"):
                jids = [j for j in re.split(r"[,\s]+", str(r[4] or "")) if j]
                changes.append({"pk": r[0], "ts": mac_to_unix(r[1]), "type": r[2], "group": r[3],
                                "group_name": st.name_for(r[3], names)["name"] if r[3] else None,
                                "members": [{"jid": j, "name": st.name_for(j, names)["name"]} for j in jids]})
        return {"items": out, "member_changes": changes}
    finally:
        con.close()


# ---------------------------------------------------------------- table exports
def to_csv(header: list, rows: list) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return "﻿" + buf.getvalue()  # BOM so Excel opens Indian-language text correctly


# ---------------------------------------------------------------- WAInsight parity (chat stats, person, events, …)
def _num(v):
    return None if v in (None, "") else float(v)


def _int(v):
    return None if v in (None, "") else int(v)


def chat_stats(st, qs: dict, ctx=None) -> dict:
    """The strip above a chat (WAInsight: "Top: … · You: N · Media: N · Active: N days"): top senders, messages from
    this phone, media count, days with messages, first and last message, and media the server could still give."""
    chat = int(qs["chat"])
    tz = int(qs.get("tz") or 0) * 60
    con = st.db()
    try:
        names, members = st._names(con), st._members(con)
        owner = st.owner(con)
        cond, args = st._chat_where(chat)
        rows = con.execute(f"SELECT ZISFROMME, ZFROMJID, ZGROUPMEMBER, ZPUSHNAME, COUNT(*) FROM ZWAMESSAGE WHERE {cond} "
                           f"AND ZMESSAGETYPE NOT IN (6, 10) GROUP BY ZISFROMME, ZFROMJID, ZGROUPMEMBER", args).fetchall()
        by, mine = {}, 0
        for r in rows:
            r = dict(zip(("ZISFROMME", "ZFROMJID", "ZGROUPMEMBER", "ZPUSHNAME", "n"), r))
            if r["ZISFROMME"]:
                mine += r["n"]
                continue
            s = st._sender(r, names, members)
            e = by.setdefault(s.get("jid") or s["name"], {"jid": s.get("jid"), "name": s["name"], "n": 0})
            e["n"] += r["n"]
        top = sorted(by.values(), key=lambda x: -x["n"])
        media = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {cond} AND ZMESSAGETYPE IN {MEDIA_TYPES}", args).fetchone()[0]
        days = con.execute(f"SELECT COUNT(DISTINCT CAST((ZMESSAGEDATE + {MAC_EPOCH} + ?) / 86400 AS INTEGER)) FROM ZWAMESSAGE "
                           f"WHERE {cond} AND ZMESSAGEDATE IS NOT NULL", (tz, *args)).fetchone()[0]
        total = con.execute(f"SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE {cond}", args).fetchone()
    finally:
        con.close()
    from .wa_recover import _media_rows
    states = {}
    for x in _media_rows(st, chat):
        states[x["state"]] = states.get(x["state"], 0) + 1
    return {"chat": chat, "messages": total[0], "first_ts": mac_to_unix(total[1]), "last_ts": mac_to_unix(total[2]),
            "mine": mine, "owner": owner, "top": top[:5], "senders": len(top), "sender_list": top[:500], "media": media, "active_days": days, "media_states": states}


def active_chats(st, qs: dict, ctx=None) -> dict:
    """Chats with messages in a time range (WAInsight's calendar filter on the conversation list): chat id -> count."""
    since, until = _num(qs.get("since")), _num(qs.get("until"))
    conds, args = ["1=1"], []
    if since is not None:
        conds.append("ZMESSAGEDATE >= ?"); args.append(since - MAC_EPOCH)
    if until is not None:
        conds.append("ZMESSAGEDATE < ?"); args.append(until - MAC_EPOCH)
    con = st.db()
    try:
        rows = con.execute(f"SELECT COALESCE(ZCHATSESSION, {ORPHAN}), COUNT(*) FROM ZWAMESSAGE WHERE {' AND '.join(conds)} "
                           f"GROUP BY ZCHATSESSION", args).fetchall()
    finally:
        con.close()
    return {"chats": {str(r[0]): r[1] for r in rows}}


SYS_KINDS = ("event", "system", "disappearing", "channel_event", "privacy_event", "ai_feedback", "call", "poll",
             "scheduled_event", "album", "status_mention")


def system_events(st, qs: dict, ctx=None) -> dict:
    """Every group event, system message and other non-chat row (calls, polls, events…) with who and where, filterable
    by chat, kind, event code and words, newest first and paged (WAInsight's System Events page). Codes whose meaning
    is not published are returned raw."""
    chat, kind, code, q = _int(qs.get("chat")), qs.get("kind") or None, _int(qs.get("code")), (qs.get("q") or "").strip()
    offset, limit = int(qs.get("offset") or 0), min(1000, int(qs.get("limit") or 300))
    kinds = [kind] if kind in SYS_KINDS else list(SYS_KINDS)
    codes = [c for c, v in TYPES.items() if v in kinds]
    con = st.db()
    try:
        mc = st.cols(con, "ZWAMESSAGE")
        ev = "ZGROUPEVENTTYPE" if "ZGROUPEVENTTYPE" in mc else "NULL"
        conds, args = [f"ZMESSAGETYPE IN ({','.join(str(c) for c in codes)})"], []
        if chat is not None:
            c, w = st._chat_where(chat)
            conds.append(c); args += list(w)
        if code is not None:
            conds.append(f"{ev} = ?"); args.append(code)
        if q:
            conds.append("instr(lower(COALESCE(ZTEXT, '')), lower(?)) > 0"); args.append(q)
        where = " AND ".join(conds)
        facets = {"kinds": {}, "codes": {}}
        for t, e, n in con.execute(f"SELECT ZMESSAGETYPE, {ev}, COUNT(*) FROM ZWAMESSAGE WHERE "
                                   f"ZMESSAGETYPE IN ({','.join(str(c) for c in [c for c, v in TYPES.items() if v in SYS_KINDS])}) "
                                   f"GROUP BY ZMESSAGETYPE, {ev}"):
            k = TYPES.get(t, "other")
            facets["kinds"][k] = facets["kinds"].get(k, 0) + n
            if t == 6 and e is not None:
                facets["codes"][str(e)] = facets["codes"].get(str(e), 0) + n
        total = con.execute(f"SELECT COUNT(*) FROM ZWAMESSAGE WHERE {where}", args).fetchone()[0]
        rows = con.execute(f"SELECT {st.sel(con, 'ZWAMESSAGE', ['Z_PK', 'ZCHATSESSION', 'ZMESSAGEDATE', 'ZISFROMME', 'ZFROMJID', 'ZGROUPMEMBER', 'ZPUSHNAME', 'ZTEXT', 'ZMESSAGETYPE', 'ZGROUPEVENTTYPE'])} "
                           f"FROM ZWAMESSAGE WHERE {where} ORDER BY ZMESSAGEDATE DESC, Z_PK DESC LIMIT ? OFFSET ?",
                           (*args, limit, offset)).fetchall()
        chats, names, members = _chat_map(st, con), st._names(con), st._members(con)
        st.owner(con)
        items = []
        for r in rows:
            r = dict(r)
            c = _chat(chats, r["ZCHATSESSION"])
            k = TYPES.get(r["ZMESSAGETYPE"], "other")
            text = r["ZTEXT"]
            desc = None
            # WhatsApp-Chat-Exporter ios_handler.py: a type 6 row whose ZTEXT is not a number is a subject change
            if k == "event" and text and not str(text).strip().lstrip("-").isdigit():
                desc = f"Group subject changed to “{text}”"
            s = _sender_name(st, r, names, members)
            items.append({"pk": r["Z_PK"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(r["ZMESSAGEDATE"]),
                          "kind": k, "label": TYPE_LABEL.get(k, k), "type": r["ZMESSAGETYPE"], "code": r["ZGROUPEVENTTYPE"],
                          "actor": "You" if r["ZISFROMME"] else s["name"], "actor_jid": s["jid"], "text": text,
                          "desc": desc})
        return {"items": items, "total": total, "offset": offset, "facets": facets}
    finally:
        con.close()


def tagged(st, qs: dict, ctx=None) -> dict:
    """WhatsApp messages bookmarked in this case (WAInsight's Tagged Messages): note, tag, when, and the message."""
    case = st.case
    cc = case.connect()
    try:
        if not cc.execute("SELECT 1 FROM sqlite_master WHERE name = 'bookmarks'").fetchone():
            return {"items": []}
        tag = "b.tag" if "tag" in {r[1] for r in cc.execute("PRAGMA table_info(bookmarks)")} else "NULL AS tag"
        rows = [dict(r) for r in cc.execute(
            f"SELECT b.ref, b.note, {tag}, b.created, m.src_rowid FROM bookmarks b JOIN messages m ON m.id = b.ref "
            "WHERE b.kind = 'message' AND m.src_table = 'ZWAMESSAGE' AND m.app = ? ORDER BY b.created", (st.app,))]
    finally:
        cc.close()
    if not rows:
        return {"items": []}
    con = st.db()
    try:
        pks = [r["src_rowid"] for r in rows]
        msgs = {r["Z_PK"]: dict(r) for r in con.execute(
            f"SELECT {st.sel(con, 'ZWAMESSAGE', ['Z_PK', 'ZCHATSESSION', 'ZMESSAGEDATE', 'ZISFROMME', 'ZFROMJID', 'ZGROUPMEMBER', 'ZPUSHNAME', 'ZTEXT', 'ZMESSAGETYPE'])} "
            f"FROM ZWAMESSAGE WHERE Z_PK IN ({','.join('?' * len(pks))})", pks)}
        chats, names, members = _chat_map(st, con), st._names(con), st._members(con)
        st.owner(con)
        items = []
        for b in rows:
            m = msgs.get(b["src_rowid"])
            if not m:
                continue
            c = _chat(chats, m["ZCHATSESSION"])
            s = _sender_name(st, m, names, members)
            k = TYPES.get(m["ZMESSAGETYPE"], "other")
            items.append({"ref": b["ref"], "note": b["note"] or "", "tag": b["tag"], "created": b["created"],
                          "pk": m["Z_PK"], "chat": c["id"], "chat_name": c["name"], "ts": mac_to_unix(m["ZMESSAGEDATE"]),
                          "from_me": bool(m["ZISFROMME"]), "sender": "You" if m["ZISFROMME"] else s["name"],
                          "sender_jid": s["jid"], "kind": k, "text": m["ZTEXT"] or TYPE_LABEL.get(k, "")})
        return {"items": items}
    finally:
        con.close()


def person(st, qs: dict, ctx=None) -> dict:
    """One person in this WhatsApp database (WAInsight's contact detail page): every name the evidence gives them,
    their direct chat, groups in common with how much they wrote there, calls, what they sent, and the likely kind of
    client their messages came from (message-ID pattern, see wa.platform_of)."""
    from .wa import platform_of, fmt_number, color_for
    jid = (qs.get("j") or "").strip()
    if not jid:
        raise ValueError("Which person? Open this page from a contact, a sender or a mention.")
    contacts = {c["jid"]: c for c in st.contacts()}
    con = st.db()
    try:
        names, members = st._names(con), st._members(con)
        owner = st.owner(con)
        me = jid == owner
        nm = st.name_for(jid, names)
        cond, args = st._sender_cond(con, jid)
        n = con.execute(f"SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE {cond}", args).fetchone()
        kinds = {TYPES.get(t, "other"): c for t, c in con.execute(
            f"SELECT ZMESSAGETYPE, COUNT(*) FROM ZWAMESSAGE WHERE {cond} GROUP BY ZMESSAGETYPE", args)}
        plat = {}
        for (sid,) in con.execute(f"SELECT ZSTANZAID FROM ZWAMESSAGE WHERE {cond} AND ZMESSAGETYPE NOT IN (6, 10) "
                                  f"ORDER BY ZMESSAGEDATE DESC LIMIT 20000", args) if "ZSTANZAID" in st.cols(con, "ZWAMESSAGE") else []:
            p = platform_of(sid)
            k = p["label"] if p else "not recognised"
            plat[k] = plat.get(k, 0) + 1
        chats = _chat_map(st, con)
        groups = []
        for mpk, m in members.items():
            if m["jid"] != jid:
                continue
            c = chats.get(m["session"])
            if not c:
                continue
            gc, ga = st._chat_where(c["id"])
            g = con.execute(f"SELECT COUNT(*), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) FROM ZWAMESSAGE WHERE {gc} AND {cond}",
                            (*ga, *args)).fetchone()
            groups.append({"chat": c["id"], "name": c["name"], "admin": m["admin"], "active": m["active"],
                           "messages": g[0], "first": mac_to_unix(g[1]), "last": mac_to_unix(g[2])})
        direct = next((c for c in chats.values() if c["jid"] == jid), None)
        dstats = None
        if direct:
            dc, da = st._chat_where(direct["id"])
            d = con.execute(f"SELECT SUM(ZISFROMME = 1), SUM(ZISFROMME = 0), MIN(ZMESSAGEDATE), MAX(ZMESSAGEDATE) "
                            f"FROM ZWAMESSAGE WHERE {dc}", da).fetchone()
            dstats = {"chat": direct["id"], "sent": d[0] or 0, "received": d[1] or 0,
                      "first": mac_to_unix(d[2]), "last": mac_to_unix(d[3])}
        av = st.avatars(con).get(jid)
    finally:
        con.close()
    calls = []
    if ctx and ctx.get("backup") is not None:
        try:
            from . import wa_files
            digits = re.sub(r"\D", "", jid.split("@")[0])
            for c in wa_files.calls(st.case, ctx["backup"], st.namer())["items"]:
                who = re.sub(r"\D", "", str(c.get("who") or ""))
                if (digits and who.endswith(digits[-10:])) or any(p.get("jid") == jid for p in c.get("participants") or []):
                    calls.append(c)
        except Exception as e:  # calls are an extra; the page works without them
            calls = [{"error": f"{type(e).__name__}: {e}"}]
    c = contacts.get(jid) or {}
    return {"jid": jid, "me": me, "name": "You (this phone)" if me else nm["name"], "name_source": nm["source"],
            "number": fmt_number(jid), "color": color_for(jid), "avatar": av, "kind": chat_kind(jid),
            "address_book": c.get("address_book"), "wa_name": c.get("wa_name"), "push_name": c.get("push_name"),
            "blocked": bool(c.get("blocked")), "messages": n[0], "first": mac_to_unix(n[1]), "last": mac_to_unix(n[2]),
            "kinds": kinds, "platforms": plat, "groups": sorted(groups, key=lambda g: -g["messages"]),
            "direct": dstats, "calls": calls[:500], "platform_source": "message-ID pattern rules of WAInsight (keyid_classifier.py); empirical"}


API = {"chatstats": chat_stats, "active": active_chats, "events": system_events, "tagged": tagged, "person": person}
