"""Keyword lists: import a list of terms, run it over the message index of the whole case, keep the hits.

A term matches whole words in message text (all apps in case.db), ignoring case and accents, the same way the
search box does. Several words must appear together in that order. A term ending in * also matches longer
words that start with it (brib* finds bribe and bribery). The SHA-256 of the list file as imported is kept with
the list and written to the audit log, so the list can be produced and verified later.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import sqlite3
from datetime import datetime

from . import review
from .util import now_iso

MAX_TERMS = 5000
MAX_TERM_LEN = 200


class ListError(ValueError):
    pass


def decode(data: bytes) -> tuple[str, str]:
    """Text of a list file and the encoding used: UTF-8 (with or without BOM), UTF-16 with BOM, else Windows-1252."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    try:
        return data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace"), "windows-1252"


def parse_terms(data: bytes, file_name: str = "") -> tuple[list[str], str]:
    """Terms of a .txt (one per line) or .csv (first column of each line) list, without blanks or repeats."""
    text, encoding = decode(data)
    if file_name.lower().endswith(".csv"):
        lines = [(row[0] if row else "") for row in csv.reader(io.StringIO(text))]
    else:
        lines = text.splitlines()
    out, seen = [], set()
    for line in lines:
        t = " ".join(line.split())
        if not t:
            continue
        if len(t) > MAX_TERM_LEN:
            raise ListError(f"A line is longer than {MAX_TERM_LEN} characters. Put one term per line.")
        k = t.casefold()
        if k not in seen:
            seen.add(k)
            out.append(t)
    if not out:
        raise ListError("The file has no terms. Put one word or phrase per line.")
    if len(out) > MAX_TERMS:
        raise ListError(f"The list has {len(out):,} terms; Orchard runs at most {MAX_TERMS:,} at a time. Split the list.")
    return out, encoding


def match_expr(term: str) -> str:
    """FTS5 query for one term: a phrase in the message text column, optionally a prefix."""
    prefix = term.endswith("*")
    t = term.rstrip("*").strip()
    return 'body : "' + t.replace('"', '""') + '"' + (" *" if prefix else "")


# ------------------------------------------------------------------- lists
def import_list(case, con, name: str, file_name: str, data: bytes) -> dict:
    review.ensure(con)
    terms, encoding = parse_terms(data, file_name)
    digest = hashlib.sha256(data).hexdigest()
    name = (name or "").strip() or (file_name.rsplit(".", 1)[0] if file_name else "Keyword list")
    with con:
        lid = con.execute("INSERT INTO keyword_lists (name, file_name, sha256, encoding, created) VALUES (?,?,?,?,?)",
                          (name, file_name, digest, encoding, now_iso())).lastrowid
        con.executemany("INSERT INTO keyword_terms (list_id, pos, term) VALUES (?,?,?)",
                        [(lid, i, t) for i, t in enumerate(terms)])
    case.audit.append("keywords.imported", {"list": lid, "name": name, "file": file_name, "sha256": digest,
                                            "bytes": len(data), "encoding": encoding, "terms": len(terms)})
    return {"id": lid, "name": name, "sha256": digest, "terms": len(terms)}


def run(case, con, list_id: int) -> dict:
    """Search every term of the list in the message index; replace the list's stored hits."""
    review.ensure(con)
    lst = con.execute("SELECT * FROM keyword_lists WHERE id=?", (list_id,)).fetchone()
    if not lst:
        raise KeyError(list_id)
    terms = con.execute("SELECT id, term FROM keyword_terms WHERE list_id=? ORDER BY pos", (list_id,)).fetchall()
    indexed = (con.execute("SELECT value FROM meta WHERE key='ingested_at'").fetchone() or [None])[0]
    total, matched, errors = 0, set(), 0
    with con:
        con.execute("DELETE FROM keyword_hits WHERE term_id IN (SELECT id FROM keyword_terms WHERE list_id=?)",
                    (list_id,))
        for t in terms:
            ids, err = [], None
            try:
                if re.search(r"\w", t["term"]):
                    ids = [r[0] for r in con.execute("SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?",
                                                     (match_expr(t["term"]),))]
                else:
                    err = "This term has no letters or digits to search for."
            except sqlite3.OperationalError as e:
                err = f"This term could not be searched ({e})."
            errors += bool(err)
            con.executemany("INSERT OR IGNORE INTO keyword_hits VALUES (?,?)", [(t["id"], i) for i in ids])
            con.execute("UPDATE keyword_terms SET hits=?, error=? WHERE id=?", (len(ids), err, t["id"]))
            total += len(ids)
            matched.update(ids)
        con.execute("UPDATE keyword_lists SET run_at=?, indexed_at=? WHERE id=?", (now_iso(), indexed, list_id))
    res = {"list": list_id, "name": lst["name"], "sha256": lst["sha256"], "terms": len(terms),
           "terms_with_hits": con.execute("SELECT COUNT(*) FROM keyword_terms WHERE list_id=? AND hits > 0",
                                          (list_id,)).fetchone()[0],
           "hits": total, "messages": len(matched), "terms_not_searchable": errors}
    case.audit.append("keywords.run", res)
    return res


def lists(con) -> list[dict]:
    review.ensure(con)
    indexed = (con.execute("SELECT value FROM meta WHERE key='ingested_at'").fetchone() or [None])[0]
    out = []
    for r in con.execute("""SELECT l.*, COUNT(t.id) AS terms, COALESCE(SUM(t.hits > 0), 0) AS terms_with_hits,
            COALESCE(SUM(t.hits), 0) AS hits FROM keyword_lists l LEFT JOIN keyword_terms t ON t.list_id = l.id
            GROUP BY l.id ORDER BY l.id DESC"""):
        d = dict(r)
        d["messages"] = con.execute("SELECT COUNT(DISTINCT h.message_id) FROM keyword_hits h JOIN keyword_terms t "
                                    "ON t.id = h.term_id WHERE t.list_id=?", (d["id"],)).fetchone()[0]
        # the case index was rebuilt after this run: message numbers changed, so the hits must be found again
        d["stale"] = bool(d["run_at"]) and d["indexed_at"] != indexed
        out.append(d)
    return out


def terms(con, list_id: int) -> list[dict]:
    review.ensure(con)
    return [dict(r) for r in con.execute("SELECT id, pos, term, hits, error FROM keyword_terms WHERE list_id=? "
                                         "ORDER BY pos", (list_id,))]


HIT_COLS = """m.id, m.conv_id, m.app, m.ts, m.direction, m.sender, m.sender_name, m.kind, m.src_table, m.src_rowid,
    m.source_id, c.title AS conv_title"""


def hits(con, term_id: int, offset: int = 0, limit: int = 200) -> dict:
    """One page of the messages a term matched, newest first, with the matching words marked."""
    review.ensure(con)
    t = con.execute("SELECT * FROM keyword_terms WHERE id=?", (term_id,)).fetchone()
    if not t:
        raise KeyError(term_id)
    limit = max(1, min(int(limit), 1000))
    rows = []
    if not t["error"]:
        rows = [dict(r) for r in con.execute(f"""
            SELECT {HIT_COLS}, snippet(messages_fts, 0, '\u0002', '\u0003', '…', 16) AS snippet
            FROM messages_fts JOIN messages m ON m.id = messages_fts.rowid LEFT JOIN conversations c ON c.id = m.conv_id
            WHERE messages_fts MATCH ? AND m.id IN (SELECT message_id FROM keyword_hits WHERE term_id = ?)
            ORDER BY m.ts DESC, m.id DESC LIMIT ? OFFSET ?""", (match_expr(t["term"]), term_id, limit, int(offset)))]
    total = con.execute("SELECT COUNT(*) FROM keyword_hits WHERE term_id=?", (term_id,)).fetchone()[0]
    return {"term": dict(t), "items": rows, "total": total, "offset": int(offset), "limit": limit}


def _all_hits(con, list_id: int):
    return con.execute(f"""
        SELECT t.term, {HIT_COLS}, m.body, s.domain AS src_domain, s.path AS src_path
        FROM keyword_terms t JOIN keyword_hits h ON h.term_id = t.id JOIN messages m ON m.id = h.message_id
        LEFT JOIN conversations c ON c.id = m.conv_id LEFT JOIN sources s ON s.id = m.source_id
        WHERE t.list_id = ? ORDER BY t.pos, m.ts, m.id""", (list_id,))


CSV_HEADER = ["term", "message_id", "time_utc", "time_ist", "app", "chat", "direction", "sender", "sender_identifier",
              "text", "source_domain", "source_file", "source_table", "source_row"]


def export_csv(case, con, list_id: int) -> dict:
    review.ensure(con)
    lst = con.execute("SELECT * FROM keyword_lists WHERE id=?", (list_id,)).fetchone()
    if not lst:
        raise KeyError(list_id)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(CSV_HEADER)
    n = 0
    for r in _all_hits(con, list_id):
        w.writerow([r["term"], r["id"], review.utc(r["ts"]) or "", review.ist(r["ts"]) or "", r["app"],
                    r["conv_title"] or "", r["direction"], r["sender_name"] or "", r["sender"] or "", r["body"] or "",
                    r["src_domain"] or "", r["src_path"] or "", r["src_table"] or "", r["src_rowid"]])
        n += 1
    # BOM so Excel opens Indian-language text correctly
    data = ("﻿" + buf.getvalue()).encode("utf-8")
    return review.write_export(case, f"keywords-{lst['name']}", "csv", data, "keywords.exported",
                               {"list": list_id, "list_sha256": lst["sha256"], "rows": n})


def delete(case, con, list_id: int) -> None:
    review.ensure(con)
    lst = con.execute("SELECT name, sha256 FROM keyword_lists WHERE id=?", (list_id,)).fetchone()
    if not lst:
        raise KeyError(list_id)
    with con:
        con.execute("DELETE FROM keyword_hits WHERE term_id IN (SELECT id FROM keyword_terms WHERE list_id=?)",
                    (list_id,))
        con.execute("DELETE FROM keyword_terms WHERE list_id=?", (list_id,))
        con.execute("DELETE FROM keyword_lists WHERE id=?", (list_id,))
    case.audit.append("keywords.deleted", {"list": list_id, "name": lst["name"], "sha256": lst["sha256"]})


# ------------------------------------------------------------------ report
REPORT_HITS_PER_TERM = 25


def _iso_ts(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def report_html(con, esc, fmt_time) -> str:
    """The keyword section of the case report ('' when no list was run)."""
    review.ensure(con)
    ls = [l for l in lists(con) if l["run_at"]]
    if not ls:
        return ""
    out = [f"<h2>Keyword searches ({len(ls)})</h2>",
           "<p class='muted'>Each list was run over the text of every message in the case index (all apps). "
           "Terms match whole words, ignoring case and accents; a term ending in * also matches longer words. "
           f"Up to {REPORT_HITS_PER_TERM} messages are shown per term; the CSV export from Orchard has every hit.</p>"]
    for l in ls:
        out.append(f"<h3>{esc(l['name'])}</h3><div class='kv'>"
                   f"<div>List file</div><div><code>{esc(l['file_name'] or '—')}</code> ({esc(l['terms'])} terms)</div>"
                   f"<div>SHA-256 of list file</div><div class='hash'>{esc(l['sha256'])}</div>"
                   f"<div>Run at</div><div>{fmt_time(_iso_ts(l['run_at']))}</div>"
                   f"<div>Result</div><div>{esc(l['terms_with_hits'])} of {esc(l['terms'])} terms found, "
                   f"{esc(l['hits'])} hits in {esc(l['messages'])} messages</div></div>")
        if l["stale"]:
            out.append("<p class='tag warn'>The case was indexed again after this list was run. "
                       "Run the list again before relying on these hits.</p>")
        out.append("<table><tr><th>Term</th><th class='num'>Messages</th></tr>")
        for t in terms(con, l["id"]):
            hits_txt = esc(t["error"]) if t["error"] else f"{t['hits'] or 0:,}"
            out.append(f"<tr><td>{esc(t['term'])}</td><td class='num'>{hits_txt}</td></tr>")
        out.append("</table>")
        for t in terms(con, l["id"]):
            if not t["hits"]:
                continue
            out.append(f"<h3>“{esc(t['term'])}” — {t['hits']:,} message{'s' if t['hits'] != 1 else ''}</h3>")
            for r in con.execute(f"""SELECT {HIT_COLS}, m.body FROM keyword_hits h JOIN messages m ON m.id = h.message_id
                    LEFT JOIN conversations c ON c.id = m.conv_id WHERE h.term_id = ? ORDER BY m.ts, m.id LIMIT ?""",
                                 (t["id"], REPORT_HITS_PER_TERM)):
                out.append(f"<div class='msg {'out' if r['direction'] == 'out' else ''}'><div class='meta'>"
                           f"{esc(r['app'])} · {esc(r['conv_title'])} · {fmt_time(r['ts'])} · {esc(r['sender_name'])}</div>"
                           f"<div>{esc(r['body'] or '[' + str(r['kind']) + ']')}</div>"
                           f"<div class='prov'>Table {esc(r['src_table'])} row {esc(r['src_rowid'])}</div></div>")
    return "".join(out)
