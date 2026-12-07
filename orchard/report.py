"""Self-contained HTML case report (prints cleanly to PDF from any browser)."""
from __future__ import annotations

import html
import json
import time
from datetime import datetime
from pathlib import Path

from . import __version__, keywords, queries, review
from .util import hash_file, human_size, iso, now_iso


def _e(v) -> str:
    return html.escape("" if v is None else str(v))


def _t(ts) -> str:
    """UTC with Indian Standard Time (fixed UTC+05:30) beside it."""
    u = iso(ts)
    return _e(u.replace("T", " ").replace("Z", " UTC") + f" ({review.ist(ts)})") if u else "—"


def _t_iso(s) -> str:
    """An ISO 8601 UTC string from the audit log, with IST beside it."""
    try:
        return _t(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return _e(s)


CSS = """
:root{--ink:#1d2330;--muted:#5d6678;--line:#d9dde5;--soft:#f3f5f8;--ok:#1f7a52;--warn:#9a5b00;--bad:#a3322a}
*{box-sizing:border-box}body{font:14px/1.55 "Segoe UI",system-ui,-apple-system,sans-serif;color:var(--ink);margin:0;background:#fff}
main{max-width:980px;margin:0 auto;padding:40px 36px 80px}
h1{font-size:26px;margin:0 0 4px;font-weight:650}h2{font-size:18px;margin:36px 0 10px;padding-bottom:6px;border-bottom:2px solid var(--ink)}
h3{font-size:15px;margin:22px 0 8px}p{margin:6px 0}.muted{color:var(--muted)}
table{border-collapse:collapse;width:100%;margin:8px 0 4px;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:var(--soft);font-weight:600}td.num{text-align:right;font-variant-numeric:tabular-nums}
.kv{display:grid;grid-template-columns:200px 1fr;gap:4px 16px}.kv div:nth-child(odd){color:var(--muted)}
code,.hash{font-family:ui-monospace,"Cascadia Mono",Consolas,monospace;font-size:12px;word-break:break-all}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;font-weight:600}
.ok{background:#e3f3ea;color:var(--ok)}.warn{background:#fbefdc;color:var(--warn)}.bad{background:#f8e3e1;color:var(--bad)}
.msg{border-left:3px solid var(--line);padding:6px 10px;margin:6px 0;background:var(--soft)}.msg.out{border-color:#3d63b8}
.msg .meta{font-size:12px;color:var(--muted)}.prov{font-size:11.5px;color:var(--muted)}
.cover{border:2px solid var(--ink);padding:18px 20px;margin:18px 0}
@media print{main{padding:0}h2{break-after:avoid}.msg,tr{break-inside:avoid}}
"""

VERDICT = {"present": ("Data present", "ok"), "excluded": ("Not in backup by design", "bad"),
           "settings_only": ("Settings only", "warn"), "none": ("Nothing backed up", "warn")}
FLAG_LABEL = {"recoverable": "recently deleted"}
SYS = {"present": ("Present", "ok"), "needs_encrypted": ("Needs encrypted backup", "warn"), "missing": ("Not present", "bad")}


def build(case, con, include_all: bool = False) -> Path:
    ov = queries.overview(con)
    meta = case.load_meta()
    dev = ov["meta"].get("device", {}) or {}
    ev = meta.get("evidence") or {}
    audit = case.audit.verify()
    entries = case.audit.entries()
    out = []
    w = out.append
    w(f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Case {_e(meta.get('case_number'))} — "
      f"Orchard report</title><style>{CSS}</style></head><body><main>")
    w(f"<h1>Examination report — case {_e(meta.get('case_number'))}</h1>")
    w(f"<p class='muted'>Exhibit {_e(meta.get('exhibit') or '—')} · examiner {_e(meta.get('examiner'))} · "
      f"generated {_t_iso(now_iso())} by Orchard {__version__}</p>")
    if ev.get("demo"):
        w("<p class='tag bad'>Demo data — produced by Orchard's simulated device, not real evidence.</p>")

    w("<div class='cover'><div class='kv'>")
    for k, v in [("Device", f"{dev.get('device_name') or ''} ({dev.get('product_type') or ''})"),
                 ("iOS", f"{dev.get('ios_version') or '—'} ({dev.get('build') or '—'})"),
                 ("Serial number", dev.get("serial")), ("IMEI", dev.get("imei")),
                 ("Phone number", dev.get("phone_number")), ("UDID", dev.get("udid")),
                 ("Backup date", _t(dev.get("last_backup"))), ("Backup encrypted", "Yes" if dev.get("encrypted") else "No"),
                 ("Evidence source", "Acquired with Orchard" if ev.get("type") == "acquisition" else "Existing backup"),
                 ("Evidence location", ev.get("backup_root") or str(case.folder / "acquisition"))]:
        w(f"<div>{_e(k)}</div><div>{_e(v) if not str(v).startswith('<') else v}</div>")
    w("</div></div>")

    # integrity
    m = ov["meta"]
    w("<h2>Integrity</h2>")
    w("<div class='kv'>")
    w(f"<div>Evidence files hashed</div><div>{_e(m.get('evidence_files') or '—')} files, "
      f"{_e(human_size(int(m['evidence_bytes'])) if m.get('evidence_bytes') else '—')}</div>")
    w(f"<div>Hash list</div><div><code>evidence_hashes.csv</code> (MD5 and SHA-256 of every file)</div>")
    w(f"<div>SHA-256 of hash list</div><div class='hash'>{_e(m.get('evidence_digest') or 'not computed yet')}</div>")
    w(f"<div>Hashed at</div><div>{_e(m.get('evidence_hashed_at') or '—')}</div>")
    if audit["ok"]:
        chain = '<span class="tag ok">chain verified</span>'
    else:
        chain = '<span class="tag bad">chain broken at entry ' + _e(audit.get("broken_at")) + "</span>"
    w(f"<div>Audit log</div><div>{chain} {audit['entries']} entries</div>")
    if audit.get("head"):
        w(f"<div>Audit head hash</div><div class='hash'>{_e(audit['head'])}</div>")
    w("</div>")
    key = con.execute("SELECT * FROM evidence_hashes WHERE path IN ('Manifest.db','Manifest.plist','Info.plist','Status.plist') "
                      "OR path LIKE '%/Manifest.db' OR path LIKE '%/Manifest.plist' OR path LIKE '%/Info.plist' "
                      "OR path LIKE '%/Status.plist' OR path IN ('device_info.json','installed_apps.json') ORDER BY path").fetchall()
    if key:
        w("<h3>Key files (for the Section 63(4) certificate, Part A)</h3><table><tr><th>File</th><th class='num'>Size</th><th>SHA-256</th><th>MD5</th></tr>")
        for r in key:
            w(f"<tr><td><code>{_e(r['path'])}</code></td><td class='num'>{r['size']:,}</td><td class='hash'>{_e(r['sha256'])}</td><td class='hash'>{_e(r['md5'])}</td></tr>")
        w("</table>")

    # coverage
    w("<h2>What this extraction contains</h2>")
    w("<table><tr><th>Artifact</th><th>Status</th><th class='num'>Files</th><th>Note</th></tr>")
    for s in ov["system"]:
        lab, cls = SYS.get(s["status"], (s["status"], "warn"))
        w(f"<tr><td>{_e(s['label'])}</td><td><span class='tag {cls}'>{lab}</span></td><td class='num'>{s['files']}</td><td>{_e(s['note'])}</td></tr>")
    w("</table>")
    w("<h3>Third-party apps</h3><table><tr><th>App</th><th>Version</th><th>In this backup</th><th class='num'>Files</th><th>Note / other sources</th></tr>")
    for a in ov["apps"]:
        lab, cls = VERDICT.get(a["verdict"], (a["verdict"], "warn"))
        note = " ".join(x for x in (a.get("note"), a.get("alt")) if x)
        w(f"<tr><td>{_e(a['name'])}<br><span class='prov'>{_e(a['bundle_id'])}</span></td><td>{_e(a['version'])}</td>"
          f"<td><span class='tag {cls}'>{lab}</span></td><td class='num'>{a['files']}</td><td>{_e(note)}</td></tr>")
    w("</table>")
    w("<h3>Parsed records</h3><table><tr><th>Artifact</th><th>Status</th><th class='num'>Records</th><th>Note</th></tr>")
    for a in ov["artifacts"]:
        w(f"<tr><td>{_e(a['label'])}</td><td>{_e(a['status'])}</td><td class='num'>{a['records']}</td><td>{_e(a['note'])}</td></tr>")
    w("</table>")

    # bookmarks
    bms = queries.bookmarks(con)
    order = {t: i for i, t in enumerate(review.TAGS)}
    bms.sort(key=lambda b: order.get(b.get("tag"), len(order)))  # Key evidence first, untagged last
    tagged = any(b.get("tag") for b in bms)
    w(f"<h2>Bookmarked items ({len(bms)})</h2>")
    if not bms:
        w("<p class='muted'>No items were bookmarked.</p>")
    group = 0
    for b in bms:
        if tagged and b.get("tag") != group:
            group = b.get("tag")
            n = sum(1 for x in bms if x.get("tag") == group)
            w(f"<h3>{_e(group or 'Other bookmarks')} ({n})</h3>")
        it = b.get("item") or {}
        if b["kind"] == "message":
            d = queries.message_detail(con, b["ref"]) or {}
            src = d.get("source") or {}
            w(f"<div class='msg {'out' if it.get('direction') == 'out' else ''}'><div class='meta'>{_e(it.get('app'))} · "
              f"{_e(it.get('conv_title'))} · {_t(it.get('ts'))} · {_e(it.get('sender_name'))}</div>"
              f"<div>{_e(it.get('body') or '[' + str(it.get('kind')) + ']')}</div>"
              + (f"<div><span class='tag warn'>Recently deleted</span> deleted {_t((d.get('extra') or {}).get('deleted_ts'))}</div>"
                 if "recoverable" in (d.get("flags") or []) else "")
              + (f"<div><em>Examiner note:</em> {_e(b['note'])}</div>" if b.get("note") else "")
              + f"<div class='prov'>Source: {_e(src.get('domain'))}/{_e(src.get('path'))} · table {_e(d.get('src_table'))} "
                f"row {_e(d.get('src_rowid'))} · working copy SHA-256 {_e(src.get('working_sha256'))}</div></div>")
        elif b["kind"] == "call":
            w(f"<div class='msg'><div class='meta'>Call · {_t(it.get('ts'))}</div><div>{_e(it.get('app'))} "
              f"{_e(it.get('direction'))} {_e(it.get('name') or it.get('address'))} — {int(it.get('duration') or 0)} s</div></div>")
        elif b["kind"] == "item" and it:
            src = it.get("source") or {}
            body = it.get("url") or it.get("body")
            w(f"<div class='msg'><div class='meta'>{_e(queries.ITEM_KINDS.get(it.get('kind'), it.get('kind')))} · "
              f"{_e(it.get('ts_label') or 'Time')} {_t(it.get('ts'))}</div><div>{_e(it.get('title'))}</div>"
              + (f"<div>{_e(body)}</div>" if body else "")
              + (f"<div><em>Examiner note:</em> {_e(b['note'])}</div>" if b.get("note") else "")
              + f"<div class='prov'>Source: {_e(src.get('domain'))}/{_e(src.get('path'))} · table {_e(it.get('src_table'))} "
                f"row {_e(it.get('src_rowid'))} · working copy SHA-256 {_e(src.get('working_sha256'))}</div></div>")

    w(keywords.report_html(con, _e, _t))
    from . import forensics_report  # spyware checks, recovered records, comparison, sysdiagnose
    w(forensics_report.report_html(case, con, _e, _t))

    if include_all:
        w("<h2>All conversations</h2>")
        for c in queries.conversations(con):
            w(f"<h3>{_e(c['app'])} — {_e(c['title'])} ({c['msg_count']} messages)</h3>")
            res = queries.messages(con, c["id"], limit=2000)
            for msg in res["items"]:
                w(f"<div class='msg {'out' if msg['direction'] == 'out' else ''}'><div class='meta'>{_t(msg['ts'])} · "
                  f"{_e(msg['sender_name'])}{' · ' + ', '.join(FLAG_LABEL.get(f, f) for f in msg['flags']) if msg['flags'] else ''}</div>"
                  f"<div>{_e(msg['body'] or '[' + msg['kind'] + ']')}</div></div>")

    w("<h2>Audit log</h2><table><tr><th>#</th><th>Time (UTC and IST)</th><th>By</th><th>Action</th><th>Details</th></tr>")
    for e in entries:
        det = json.dumps(e.get("details"), ensure_ascii=False)
        if len(det) > 400:
            det = det[:400] + "…"
        w(f"<tr><td class='num'>{e['seq']}</td><td>{_t_iso(e['ts'])}</td><td>{_e(e['actor'])}</td><td>{_e(e['action'])}</td>"
          f"<td><code>{_e(det)}</code></td></tr>")
    w("</table>")
    w("<p class='muted'>Times are UTC with Indian Standard Time (IST, UTC+05:30) beside them. Every record in Orchard keeps the source file, table and row it came from. "
      "Re-hash <code>evidence_hashes.csv</code> and the evidence files to verify this report.</p>")
    w("</main></body></html>")
    name = f"report_{time.strftime('%Y%m%d-%H%M%S')}.html"
    p = case.folder / "reports" / name
    p.parent.mkdir(exist_ok=True)
    p.write_text("".join(out), encoding="utf-8")
    case.audit.append("report.generated", {"file": name, "sha256": hash_file(p, ("sha256",))["sha256"],
                                           "bookmarks": len(bms), "all_conversations": include_all})
    return p
