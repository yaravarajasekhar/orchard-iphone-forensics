"""Time every GET API route a user can reach, on a (big) case, through a real server.

    python tools/bench_all.py [--case CASE_FOLDER] [--port 8880] [--reps 7] [--out FILE.md] [--json FILE.json]
                              [--compare BEFORE.json]

Starts `python -m orchard` on the port with the case open, waits for it, then requests each route once in
a realistic navigation order ("cold": the first request in a fresh server) and then --reps more times
("warm"), over one keep-alive connection with Accept-Encoding: gzip, as a browser would. Reports cold time
and warm p50/p95/max per route, response size, server start time and the time to (re)open the case.
Default case: the one tools/make_big_case.py built under ~/.cache/orchard-dev/perf/big.
With --compare, the markdown also shows the earlier run side by side.
"""
from __future__ import annotations

import argparse
import http.client
import json
import statistics
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PERF = Path.home() / ".cache/orchard-dev/perf"

# routes that are explicit, long-running actions by design (searching every file, building an export):
# timed, but listed separately from the interactive ones
HEAVY = ("/api/case/wa/deepsearch", "/api/case/wa/table/")


class Client:
    def __init__(self, port):
        self.port = port
        self.c = http.client.HTTPConnection("127.0.0.1", port, timeout=600)

    def req(self, method, path, body=None):
        hdrs = {"X-Orchard": "1", "Accept-Encoding": "gzip", "Content-Type": "application/json"}
        data = None if body is None else json.dumps(body).encode()
        for attempt in (0, 1):
            try:
                t = time.perf_counter()
                self.c.request(method, path, body=data, headers=hdrs)
                r = self.c.getresponse()
                raw = r.read()
                dt = time.perf_counter() - t
                break
            except (http.client.HTTPException, ConnectionError, OSError):
                if attempt:
                    raise
                self.c.close()
                self.c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=600)
        enc = r.getheader("Content-Encoding")
        return r.status, raw, enc, dt

    def json(self, path):
        st, raw, enc, _ = self.req("GET", path)
        if enc == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        if st != 200:
            raise RuntimeError(f"{path}: HTTP {st}: {raw[:300]!r}")
        return json.loads(raw)


def start_server(case: Path, port: int, root: Path = ROOT):
    cmd = [sys.executable, "-m", "orchard", "--cases", str(case.parent), "--case", str(case), "--no-browser",
           "--port", str(port)]
    t = time.perf_counter()
    srv = subprocess.Popen(cmd, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    while True:
        if srv.poll() is not None:
            sys.exit(f"server exited ({srv.returncode}): {srv.stdout.read()}")
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/api/status", headers={"X-Orchard": "1"})
            r = c.getresponse()
            r.read()
            c.close()
            if r.status == 200:
                return srv, time.perf_counter() - t
        except OSError:
            pass
        if time.perf_counter() - t > 300:
            srv.kill()
            sys.exit("server did not start in 5 minutes")
        time.sleep(0.02)


def stop_server(srv):
    srv.terminate()
    try:
        srv.wait(10)
    except subprocess.TimeoutExpired:
        srv.kill()


def plan_routes(cl: Client) -> list:
    """(label, path) in the order an examiner would click, with real ids from the case."""
    q = urllib.parse.quote
    out = [("status", "/api/status"), ("static /", "/"), ("static app.js", "/app.js"), ("static wa.js", "/wa.js"),
           ("static app.css", "/app.css"), ("devices", "/api/devices"), ("cases", "/api/cases"),
           ("case overview", "/api/case")]
    wa = cl.json("/api/case/wa")
    chats = cl.json("/api/case/wa/chats")["items"]
    big = max(chats, key=lambda c: c["count"])
    groups = [c for c in chats if c["kind"] == "group"]
    biggroup = max(groups, key=lambda c: c["count"]) if groups else big
    small = min((c for c in chats if c["count"] > 20), key=lambda c: c["count"], default=big)
    page = cl.json(f"/api/case/wa/messages?chat={big['id']}")
    pk = page["items"][len(page["items"]) // 2]["pk"]
    first = cl.json(f"/api/case/wa/messages?chat={big['id']}&after={q('-1e12:0')}")
    media = cl.json("/api/case/wa/media?kind=image")["items"]
    mpk = media[0]["pk"] if media else 1
    raw_fid = next((m["file_id"] for m in media if m.get("file_id")), None)
    contacts = cl.json("/api/case/wa/contacts")["items"]
    jids = [c["jid"] for c in contacts[:2]]
    convs = cl.json("/api/case/conversations")["items"]
    conv = max(convs, key=lambda c: c["msg_count"] or 0)
    cm = cl.json(f"/api/case/messages?conv={conv['id']}")["items"]
    mid = cm[len(cm) // 2]["id"]
    hist = cl.json("/api/case/items?kind=safari_history&limit=1")["items"]
    iid = hist[0]["id"] if hist else 1
    ppl = cl.json("/api/case/people")
    pid = (ppl.get("items") or [{}])[0].get("id") if isinstance(ppl, dict) else None
    src = (wa.get("source") or {}).get("file_id")
    sender = big.get("jid")
    out += [
        # WhatsApp workspace
        ("wa summary", "/api/case/wa"),
        ("wa chats", "/api/case/wa/chats"),
        ("wa chats filter=groups", "/api/case/wa/chats?filter=groups"),
        ("wa chats q=name", "/api/case/wa/chats?q=" + q(big["name"][:4])),
        ("wa open biggest chat (last page)", f"/api/case/wa/messages?chat={big['id']}"),
        ("wa open biggest group", f"/api/case/wa/messages?chat={biggroup['id']}"),
        ("wa open small chat", f"/api/case/wa/messages?chat={small['id']}"),
        ("wa scroll up (before cursor)", f"/api/case/wa/messages?chat={big['id']}&before={q(page['before'])}"),
        ("wa first page (after -inf)", f"/api/case/wa/messages?chat={big['id']}&after={q('-1e12:0')}"),
        ("wa scroll down (after cursor)", f"/api/case/wa/messages?chat={big['id']}&after={q(first['after'])}"),
        ("wa jump around pk", f"/api/case/wa/messages?chat={big['id']}&around={pk}"),
        ("wa message detail", f"/api/case/wa/message/{pk}"),
        ("wa replies", f"/api/case/wa/replies/{pk}"),
        ("wa in-chat find", f"/api/case/wa/find?chat={big['id']}&q=payment"),
        ("wa in-chat find by date", f"/api/case/wa/find?chat={big['id']}&since={int(big['last_ts']) - 86400 * 60}&limit=1"),
        ("wa chathits (msg search in list)", "/api/case/wa/chathits?q=tender"),
        ("wa search one word", "/api/case/wa/search?q=payment"),
        ("wa search two words", "/api/case/wa/search?q=" + q("cash tomorrow")),
        ("wa search rare word", "/api/case/wa/search?q=koramangala"),
        ("wa search filtered chat+kind", f"/api/case/wa/search?q=&chat={big['id']}&kind=image"),
        ("wa search filtered sender", f"/api/case/wa/search?q=bank&sender={q(sender or '')}"),
        ("wa search filtered dates", f"/api/case/wa/search?q=&since={int(big['last_ts']) - 86400 * 30}&until={int(big['last_ts'])}"),
        ("wa media (all)", "/api/case/wa/media"),
        ("wa media images", "/api/case/wa/media?kind=image"),
        ("wa media missing, large first", "/api/case/wa/media?state=missing&sort=large"),
        ("wa media one chat", f"/api/case/wa/media?chat={big['id']}"),
        ("wa media page 50", "/api/case/wa/media?offset=6000"),
        ("wa propagation", f"/api/case/wa/propagation/{mpk}"),
        ("wa contacts", "/api/case/wa/contacts"),
        ("wa groups", "/api/case/wa/groups"),
        ("wa events", "/api/case/wa/events"),
        ("wa deleted", "/api/case/wa/list/deleted"),
        ("wa starred", "/api/case/wa/list/starred"),
        ("wa dashboard", "/api/case/wa/dashboard?tz=330"),
        ("wa links", "/api/case/wa/links"),
        ("wa links risky", "/api/case/wa/links?risky=1"),
        ("wa locations", "/api/case/wa/locations"),
        ("wa documents", "/api/case/wa/documents"),
        ("wa calendar", "/api/case/wa/calendar?tz=330"),
        ("wa calendar one chat", f"/api/case/wa/calendar?chat={big['id']}&tz=330"),
        ("wa day", f"/api/case/wa/day?date={time.strftime('%Y-%m-%d', time.gmtime(big['last_ts']))}&tz=330"),
        ("wa compare", "/api/case/wa/compare?j=" + ",".join(q(j) for j in jids)),
        ("wa files", "/api/case/wa/files"),
        ("wa files unreferenced", "/api/case/wa/files?unreferenced=1"),
        ("wa account", "/api/case/wa/account"),
        ("wa calls", "/api/case/wa/calls"),
        ("wa recover list", "/api/case/wa/recover"),
        ("hash index status", "/api/case/hashes"),
        ("hash search (text)", "/api/case/hashsearch?q=invoice"),
        ("visual status", "/api/case/visual"),
        # case-wide pages
        ("conversations", "/api/case/conversations"),
        ("conversations q", "/api/case/conversations?q=sharma"),
        ("messages (conv first page)", f"/api/case/messages?conv={conv['id']}"),
        ("messages around", f"/api/case/messages?conv={conv['id']}&around={mid}"),
        ("message detail", f"/api/case/message/{mid}"),
        ("global search", "/api/case/search?q=payment"),
        ("global search phone digits", "/api/case/search?q=98450"),
        ("calls", "/api/case/calls"),
        ("calls q", "/api/case/calls?q=9845"),
        ("contacts", "/api/case/contacts"),
        ("contacts q", "/api/case/contacts?q=sharma"),
        ("apps", "/api/case/apps"),
        ("items safari_history", "/api/case/items?kind=safari_history"),
        ("items safari_history q", "/api/case/items?kind=safari_history&q=bank"),
        ("items safari_history offset 20000", "/api/case/items?kind=safari_history&offset=20000"),
        ("items photo", "/api/case/items?kind=photo"),
        ("items photo flag", "/api/case/items?kind=photo&flag=hidden"),
        ("item detail", f"/api/case/item/{iid}"),
        ("domains", "/api/case/domains"),
        ("files dir (WA group root)", "/api/case/files?domain=" + q("AppDomainGroup-group.net.whatsapp.WhatsApp.shared") + "&parent="),
        ("files dir (WA Message/Media)", "/api/case/files?domain=" + q("AppDomainGroup-group.net.whatsapp.WhatsApp.shared") + "&parent=Message/Media"),
        ("files find", "/api/case/files?find=ChatStorage"),
        ("timeline", "/api/case/timeline"),
        ("timeline all kinds offset", "/api/case/timeline?kinds=message,call,item&offset=100000"),
        ("audit", "/api/case/audit"),
        ("bookmarks", "/api/case/bookmarks"),
        ("keywords", "/api/case/keywords"),
        ("people", "/api/case/people"),
        ("people q", "/api/case/people?q=sharma"),
        ("map", "/api/case/map"),
        ("ioc", "/api/case/ioc"),
        ("keychain", "/api/case/keychain"),
        ("recovered", "/api/case/recovered"),
        ("recovered records", "/api/case/recovered/records"),
        ("compare backups", "/api/case/compare"),
        ("sysdiag", "/api/case/sysdiag"),
        ("plan", "/api/plan?ios=18.1"),
    ]
    if pid:
        out.append(("person", "/api/case/person?id=" + q(str(pid))))
    if src:
        out += [("file preview ChatStorage", f"/api/case/file/{src}"),
                ("file sqlite ZWAMESSAGE page", f"/api/case/file/{src}/sqlite?table=ZWAMESSAGE&offset=200000"),
                ("file sqlite focus row", f"/api/case/file/{src}/sqlite?table=ZWAMESSAGE&row=250000")]
    if raw_fid:
        out.append(("raw media file", f"/api/raw/{raw_fid}"))
    out += [("wa deep search (all files)", "/api/case/wa/deepsearch?q=koramangala"),
            ("wa table csv chats", "/api/case/wa/table/chats")]
    return out


def pct(xs, p):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def run(a) -> dict:
    case = Path(a.case)
    res = {"root": a.root or str(ROOT), "case": str(case), "when": time.strftime("%Y-%m-%d %H:%M:%S"), "reps": a.reps, "routes": []}
    info = case.parent.parent / "case_info.json"
    if info.exists():
        res["case_info"] = json.loads(info.read_text())
    # the routes are planned (real ids looked up) on a first server, which is then stopped, so that the
    # timed server starts with nothing in memory: "cold" is the first request after Orchard starts
    root = Path(a.root) if a.root else ROOT
    srv, _ = start_server(case, a.port, root)
    try:
        routes = plan_routes(Client(a.port))
    finally:
        stop_server(srv)
    srv, start = start_server(case, a.port, root)
    res["server_start_s"] = round(start, 3)
    print(f"server up in {start:.2f}s", flush=True)
    try:
        cl = Client(a.port)
        t = time.perf_counter()
        st, raw, _, _ = cl.req("GET", "/api/case")
        res["first_overview_s"] = round(time.perf_counter() - t, 3)
        for label, path in routes:
            st, raw, enc, dt = cl.req("GET", path)
            res["routes"].append({"label": label, "path": path, "status": st, "cold": dt, "bytes": len(raw),
                                  "gzip": enc == "gzip", "warm": []})
            print(f"  cold {dt * 1000:8.1f} ms  {st}  {label}", flush=True)
        for r in res["routes"]:
            reps = 1 if r["path"].startswith(HEAVY) else a.reps
            for _ in range(reps):
                st, raw, enc, dt = cl.req("GET", r["path"])
                r["warm"].append(dt)
        # re-opening the case in the running server (what "Open" in Recent cases does)
        t = time.perf_counter()
        st, raw, _, _ = cl.req("POST", "/api/cases/open", {"folder": str(case)})
        res["case_open_s"] = round(time.perf_counter() - t, 3)
        t = time.perf_counter()
        cl.req("GET", "/api/case")
        cl.req("GET", "/api/case/wa")
        cl.req("GET", "/api/case/wa/chats")
        res["case_open_to_chats_s"] = round(time.perf_counter() - t + res["case_open_s"], 3)
    finally:
        stop_server(srv)
    for r in res["routes"]:
        w = r["warm"]
        r.update({"p50": pct(w, 0.5), "p95": pct(w, 0.95), "max": max(w) if w else None,
                  "heavy": r["path"].startswith(HEAVY)})
    return res


def ms(v):
    return "—" if v is None else f"{v * 1000:.0f}"


def markdown(res, before=None) -> str:
    b = {r["label"]: r for r in (before or {}).get("routes", [])}
    L = [f"# Orchard API benchmark — {res['when']}", "",
         f"Case: `{res['case']}`  ", f"Warm repetitions per route: {res['reps']}  "]
    ci = res.get("case_info") or {}
    if ci:
        L.append(f"Case contents: {json.dumps(ci.get('counts'))}; items: {sum((ci.get('items') or {}).values()):,}  ")
        L.append(f"Build timings: {json.dumps(ci.get('timings'))}  ")
    L += ["", "| measure | seconds |" + (" before |" if before else ""), "|---|---:|" + ("---:|" if before else "")]
    for k, label in (("server_start_s", "server start (process start → /api/status answers; case opened)"),
                     ("first_overview_s", "first case overview"), ("case_open_s", "re-open case (POST /api/cases/open)"),
                     ("case_open_to_chats_s", "re-open case → WhatsApp chat list loaded")):
        L.append(f"| {label} | {res.get(k)} |" + (f" {before.get(k)} |" if before else ""))
    L += ["", "Times in ms, measured by the client over a keep-alive connection (request sent → whole body read).", ""]
    hdr = "| route | status | cold | warm p50 | warm p95 | warm max | KB |"
    sep = "|---|---:|---:|---:|---:|---:|---:|"
    if before:
        hdr += " before cold | before p95 |"
        sep += "---:|---:|"
    for heavy in (False, True):
        rows = sorted((r for r in res["routes"] if r["heavy"] == heavy), key=lambda r: -(r["p95"] or 0))
        L += ["", "## " + ("Explicit long actions (deep search, CSV export)" if heavy else "Interactive routes (slowest first)"),
              "", hdr, sep]
        for r in rows:
            line = (f"| {r['label']} | {r['status']} | {ms(r['cold'])} | {ms(r['p50'])} | {ms(r['p95'])} | {ms(r['max'])} | "
                    f"{r['bytes'] / 1024:.0f}{' gz' if r['gzip'] else ''} |")
            if before:
                o = b.get(r["label"]) or {}
                line += f" {ms(o.get('cold'))} | {ms(o.get('p95'))} |"
            L.append(line)
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    default_case = None
    ci = PERF / "big" / "case_info.json"
    if ci.exists():
        default_case = json.loads(ci.read_text())["case"]
    ap.add_argument("--case", default=default_case)
    ap.add_argument("--port", type=int, default=8880)
    ap.add_argument("--reps", type=int, default=7)
    ap.add_argument("--out")
    ap.add_argument("--json")
    ap.add_argument("--compare")
    ap.add_argument("--root", help="run the server from another Orchard source folder (e.g. an older version)")
    a = ap.parse_args()
    if not a.case:
        sys.exit("No case: build one with tools/make_big_case.py or pass --case")
    res = run(a)
    before = json.loads(Path(a.compare).read_text()) if a.compare else None
    md = markdown(res, before)
    if a.json:
        Path(a.json).write_text(json.dumps(res, indent=1))
    if a.out:
        Path(a.out).write_text(md)
    print(md)


if __name__ == "__main__":
    main()
