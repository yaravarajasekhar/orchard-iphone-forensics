"""Case-report sections for the spyware checks, recovered records, backup comparison and sysdiagnose.
Each section appears only when that analysis was run for the case."""
from __future__ import annotations

from . import carve, compare, ioc, sysdiag

SEV = {"critical": ("Indicator match", "bad"), "high": ("Signs of tampering", "bad"), "medium": ("Lead to review", "warn"),
       "info": ("For the record", "ok")}


def _when(iso_text, t, e):
    from datetime import datetime
    try:
        return t(datetime.fromisoformat(str(iso_text).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return e(iso_text)


def report_html(case, con, e, t) -> str:
    out = []
    w = out.append
    run = ioc.last_run(con)
    if run:
        fs = ioc.findings(con)
        c = run.get("counts", {})
        w("<h2>Spyware checks</h2>")
        w(f"<p>Run {_when(run.get('finished'), t, e)} against {run.get('indicators', 0):,} indicators. "
          f"{c.get('critical', 0)} indicator match(es), {c.get('high', 0)} sign(s) of tampering, {c.get('medium', 0)} lead(s) to review. "
          f"SHA-256 over the indicator files used: <code>{e(run.get('snapshot_sha256') or 'none')}</code>.</p>")
        w("<p class='muted'>A match is a lead for an expert, not proof of infection; no match does not show the phone is clean. "
          "Indicator sources and licences: orchard/iocs/README.md.</p>")
        if fs:
            w("<table><tr><th>Severity</th><th>Finding</th><th>Indicator</th><th>Where</th><th>Value</th></tr>")
            for f in fs:
                lab, cls = SEV.get(f["severity"], (f["severity"], ""))
                where = " · ".join(x for x in (f["artifact"], f"{f['domain']}/{f['path']}" if f["domain"] else f["path"],
                                               f"{f['src_table']} row {f['src_rowid']}" if f["src_table"] else None) if x)
                w(f"<tr><td><span class='tag {cls}'>{e(lab)}</span></td><td>{e(f['title'])}"
                  f"{'<div class=prov>' + e(f['detail']) + '</div>' if f['detail'] else ''}</td>"
                  f"<td><code>{e(f['ioc_value'] or '—')}</code><div class='prov'>{e(f['ioc_name'] or '')} {e(f['ioc_file'] or '')}</div></td>"
                  f"<td style='max-width:230px;word-break:break-all'>{e(where)}</td>"
                  f"<td style='min-width:190px'><code>{e((f['value'] or '')[:300])}</code></td></tr>")
            w("</table>")
        w("<table><tr><th>Check</th><th>Result</th><th class='num'>Examined</th></tr>")
        for ch in run.get("checks", []):
            w(f"<tr><td>{e(ch['label'])}</td><td>{e(ch['status'])}{' — ' + e(ch['note']) if ch.get('note') else ''}</td>"
              f"<td class='num'>{e(ch.get('examined') if ch.get('examined') is not None else '—')}</td></tr>")
        w("</table>")
    rec = carve.overview(con)
    if rec:
        w("<h2>Recovered database records</h2>")
        w("<p class='muted'>Rows found in WAL frames, replaced pages, free blocks, unallocated space and freelist pages of the "
          "working copies, and absent from or different in the live database. Values as stored; the full list is on the "
          "Recovered records page.</p>")
        w("<table><tr><th>Database</th><th class='num'>Recovered</th><th>By table</th><th>Working copy SHA-256</th></tr>")
        for f in rec:
            tabs = ", ".join(f"{x['tbl']}: {x['n']}" for x in f["tables"])
            w(f"<tr><td>{e(f['label'])}<div class='prov'>{e(f['domain'])}/{e(f['path'])}</div></td><td class='num'>{f['records']}</td>"
              f"<td>{e(tabs or '—')}</td><td class='hash'>{e(f['working_sha256'])}</td></tr>")
        w("</table>")
    cmp = compare.latest(case)
    if cmp:
        w("<h2>Comparison with another backup of this phone</h2>")
        w(f"<p>Compared with {e(cmp['other']['label'])} (this case is the {e(cmp['this']['role'])} backup). "
          f"Files added {cmp['files']['added']:,}, removed {cmp['files']['removed']:,}, changed {cmp['files']['changed']:,}. "
          f"Saved as <code>compare/{e(cmp['file'])}</code>, SHA-256 <code>{e(cmp['sha256'])}</code>.</p>")
        w("<table><tr><th>Database</th><th class='num'>Rows gone from the newer backup</th><th class='num'>Changed</th><th class='num'>New</th></tr>")
        for d in cmp["databases"]:
            w(f"<tr><td>{e(d['label'])}</td><td class='num'>{e(d.get('missing', d.get('error')))}</td>"
              f"<td class='num'>{e(d.get('changed', '—'))}</td><td class='num'>{e(d.get('added', '—'))}</td></tr>")
        w("</table>")
    sd = sysdiag.overview(con)
    if sd["summary"]:
        w("<h2>Sysdiagnose</h2>")
        removed = [a for a in sd["apps"] if a["last_kind"] == "uninstall"]
        w(f"<p>{len(sd['events']):,} install-log events, {len(sd['reboots'])} shutdown(s) in the shutdown log. "
          f"Apps whose last recorded event is a removal: {e(', '.join(a['bundle'] for a in removed) or 'none')}. "
          "Install-log times are as written by the phone (no time zone).</p>")
    return "".join(out)
