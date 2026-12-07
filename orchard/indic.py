"""Search fallback for Indian scripts (and any text with combining vowel signs).

SQLite's unicode61 tokenizer treats combining marks (Unicode Mn and Mc: Devanagari, Telugu, Tamil, Bengali,
Kannada, Malayalam, Gujarati and Gurmukhi vowel signs and viramas) as separators. A word such as पैसे is indexed
as the fragments प and स, so "पैसे" (money) and "पास" (near) find each other. Orchard's query sanitiser also
turned those marks into spaces. For such queries Orchard therefore searches substrings instead: an FTS5 trigram
index when the SQLite library has it (3.34 or later), else LIKE. Latin text, including Hinglish, keeps the
normal word index.
"""
from __future__ import annotations

import sqlite3
import unicodedata

TRI_TABLES = {
    "messages_tri": "CREATE VIRTUAL TABLE messages_tri USING fts5(body, sender_name, content='messages', "
                    "content_rowid='id', tokenize='trigram')",
    "items_tri": "CREATE VIRTUAL TABLE items_tri USING fts5(title, body, url, content='items', content_rowid='id', "
                 "tokenize='trigram')",
}


def needs_fallback(q: str) -> bool:
    """True when the query holds combining marks, which the word index splits words at."""
    return any(unicodedata.category(c) in ("Mn", "Mc") for c in (q or ""))


def has_trigram() -> bool:
    try:
        con = sqlite3.connect(":memory:")
        try:
            con.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
            return True
        finally:
            con.close()
    except sqlite3.Error:
        return False


_TRIGRAM = None


def trigram_available() -> bool:
    global _TRIGRAM
    if _TRIGRAM is None:
        _TRIGRAM = has_trigram()
    return _TRIGRAM


def _table_exists(con, name) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def ensure_trigram(con) -> bool:
    """Create or refresh the trigram indexes (case.db is Orchard's own index, not evidence)."""
    if not trigram_available():
        return False
    stamp_row = con.execute("SELECT value FROM meta WHERE key='ingested_at'").fetchone()
    stamp = stamp_row[0] if stamp_row else ""
    built = con.execute("SELECT value FROM meta WHERE key='trigram_built_for'").fetchone()
    if built and built[0] == stamp and all(_table_exists(con, t) for t in TRI_TABLES):
        return True
    with con:
        for name, sql in TRI_TABLES.items():
            base = "messages" if name.startswith("messages") else "items"
            if not _table_exists(con, base):
                continue
            if not _table_exists(con, name):
                con.execute(sql)
            con.execute(f"INSERT INTO {name}({name}) VALUES('rebuild')")
        con.execute("INSERT OR REPLACE INTO meta VALUES ('trigram_built_for', ?)", (stamp,))
    return True


def _terms(q: str) -> list[str]:
    return [t for t in (q or "").replace('"', " ").split() if t]


def search_text(con, q: str, limit: int = 200) -> tuple[list[dict], list[dict]]:
    """(messages, items) whose text contains every word of `q` as written, for scripts the word index splits."""
    terms = _terms(q)
    if not terms:
        return [], []
    tri = ensure_trigram(con)
    long_terms = [t for t in terms if len(t) >= 3] if tri else []
    short = [t for t in terms if t not in long_terms]
    msgs = _search(con, "messages", "messages_tri", "m", long_terms, short, limit,
                   "SELECT m.id, m.conv_id, m.app, m.ts, m.direction, m.sender_name, m.kind, {snip} AS snippet, "
                   "c.title AS conv_title FROM {src} JOIN conversations c ON c.id = m.conv_id",
                   ["m.body", "m.sender_name"], "m.ts DESC")
    items = []
    if _table_exists(con, "items"):
        items = _search(con, "items", "items_tri", "i", long_terms, short, 50,
                        "SELECT i.id, i.kind, i.ts, i.title, i.url, {snip} AS snippet FROM {src}",
                        ["i.title", "i.body", "i.url"], "i.ts DESC")
    return msgs, items


def _search(con, base, tri, alias, long_terms, short, limit, select, like_cols, order):
    args = []
    if long_terms:
        src = f"{tri} JOIN {base} {alias} ON {alias}.id = {tri}.rowid"
        snip = f"snippet({tri}, -1, '\u0002', '\u0003', '…', 14)"
        where = [f"{tri} MATCH ?"]
        args.append(" AND ".join('"' + t + '"' for t in long_terms))
    else:
        src = f"{base} {alias}"
        snip = f"substr({like_cols[0]}, 1, 160)"
        where = []
    for t in short:
        where.append("(" + " OR ".join(f"{c} LIKE ?" for c in like_cols) + ")")
        args += [f"%{t}%"] * len(like_cols)
    sql = select.format(snip=snip, src=src) + " WHERE " + " AND ".join(where) + f" ORDER BY {order} LIMIT ?"
    return [dict(r) for r in con.execute(sql, args + [limit])]
